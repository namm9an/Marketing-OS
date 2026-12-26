"""
Multi-Cloud Pluggable LLMProvider Adapters (Vertex AI, AWS Bedrock, Azure AI Foundry).

Optional cloud SDKs (`google-genai`, `google-auth`, `boto3`, `azure-identity`) are imported
lazily inside adapter methods so base deployments without those packages import cleanly.
All adapters enforce shared quota reservation/consumption, wall-clock deadlines, OTel
`gen_ai.*` spans, Prometheus metrics, LangFuse recording, credential redaction, and strict
fail-closed error semantics (zero silent mock fallback).
"""

from __future__ import annotations

import importlib
import ipaddress
import json
import logging
import math
import re
import socket
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

import httpx

from app.core.config import Settings, settings
from app.core.deadlines import ensure_budget, has_active_deadline, remaining_budget
from app.core.exceptions import (
    GlobalQuotaExhaustedError,
    RequestTimeoutError,
    UpstreamProviderError,
    UpstreamRateLimitError,
)
from app.core.http_client import MAX_UPSTREAM_RESPONSE_BYTES, post_json
from app.core.metrics import metrics_registry
from app.core.otel import current_trace_id, set_span_error, start_llm_span
from app.core.rate_limiter import rate_limiter
from app.core.telemetry import estimate_cost_usd
from app.services.langfuse_service import record_llm_generation
from app.services.llm_service import (
    _resolve_json_schema,
    current_quota_reservation,
    llm_api_key_scope,
    redact_credentials,
)

log = logging.getLogger(__name__)

_MAX_RETRY_INFO_BYTES = 16 * 1024
_SAFE_GCP_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SAFE_REGION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_SAFE_MODEL_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_API_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_METADATA_HOSTS = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
})
_VERTEX_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

_FACTORY_LOCK = threading.RLock()
_CUSTOM_FACTORIES: Dict[str, Callable[[], "LLMProvider"]] = {}


@dataclass(frozen=True)
class _ParsedCompletion:
    text: str
    model_reported: Optional[str]
    finish_reason: str
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]
    thoughts_tokens: Optional[int]
    total_tokens: Optional[int]


class _RetryableProviderError(RuntimeError):
    """Internal signal for 503/ModelNotReady/transient connection failures."""

    def __init__(self, message: str, *, status_code: int = 503, allow_fallback: bool = True):
        super().__init__(message)
        self.status_code = status_code
        self.allow_fallback = allow_fallback


class _TimeoutProviderError(RuntimeError):
    """Internal signal for upstream request timeouts."""


def _is_prod_env() -> bool:
    env = (settings.ENVIRONMENT or "development").strip().lower()
    return env not in ("development", "dev", "test", "testing")


def _safe_nonneg_int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _parse_retry_after(headers: Any, raw_body: bytes = b"", default: int = 60) -> int:
    header = headers.get("Retry-After") if headers and hasattr(headers, "get") else None
    if not header and headers and hasattr(headers, "get"):
        header = headers.get("retry-after")
    if header is not None:
        try:
            return max(1, math.ceil(float(header)))
        except (ValueError, OverflowError):
            try:
                parsed = parsedate_to_datetime(str(header))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return max(1, math.ceil((parsed - datetime.now(timezone.utc)).total_seconds()))
            except (ValueError, TypeError, OverflowError):
                pass
    if raw_body:
        try:
            data = json.loads(raw_body[:_MAX_RETRY_INFO_BYTES])
            for detail in data.get("error", {}).get("details", []):
                if str(detail.get("@type", "")).endswith("RetryInfo"):
                    delay = str(detail["retryDelay"]).removesuffix("s")
                    return max(1, math.ceil(float(delay)))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            pass
    return default


def _validate_azure_endpoint(endpoint: str) -> str:
    cleaned = (endpoint or "").strip().rstrip("/")
    if not cleaned:
        raise UpstreamProviderError("Azure AI Foundry endpoint is not configured.", status_code=502)
    is_prod = _is_prod_env()
    try:
        Settings._validate_external_https_url(
            cleaned,
            field_name="AZURE_FOUNDRY_ENDPOINT",
            strict_prod=is_prod,
        )
    except ValueError as exc:
        raise UpstreamProviderError(redact_credentials(str(exc)), status_code=502) from None
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host in _METADATA_HOSTS:
        raise UpstreamProviderError("Azure AI Foundry endpoint cannot target a cloud metadata host.", status_code=502)
    addr = Settings._parse_literal_or_alt_ip(host)
    if addr is not None:
        if addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
            raise UpstreamProviderError("Azure AI Foundry endpoint cannot target a link-local or reserved address.", status_code=502)
        if is_prod and (addr.is_private or addr.is_loopback):
            raise UpstreamProviderError("Azure AI Foundry endpoint cannot target a private or loopback address.", status_code=502)
    elif is_prod:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError:
            infos = []
        for info in infos:
            try:
                res_ip = ipaddress.ip_address(info[4][0])
                if res_ip.version == 6 and res_ip.ipv4_mapped is not None:
                    res_ip = res_ip.ipv4_mapped
                if res_ip.is_private or res_ip.is_loopback or res_ip.is_link_local or res_ip.is_reserved or res_ip.is_multicast:
                    raise UpstreamProviderError("Azure AI Foundry endpoint resolved to a restricted internal IP.", status_code=502)
            except ValueError:
                pass
    return cleaned


def _consume_quota_unit(active_res_id: Optional[str], attempt: int) -> None:
    use_reservation = attempt == 0 and bool(active_res_id)
    if use_reservation and rate_limiter.consume_reservation(active_res_id):
        return
    capacity = rate_limiter.acquire_global_gemini(units=1)
    if not capacity.allowed:
        metrics_registry.record_quota_exhausted("global_gemini")
        raise GlobalQuotaExhaustedError(
            f"Global daily LLM API quota reached ({rate_limiter.host_daily_limit} requests/day). "
            f"Retry after {capacity.retry_after}s.",
            retry_after=capacity.retry_after,
        )


def _sleep_backoff_with_deadline(attempt: int) -> None:
    backoff = 2 ** (attempt + 1)
    if has_active_deadline() and remaining_budget(default=30.0) <= backoff:
        raise RequestTimeoutError("Request deadline exceeded during upstream retry backoff.")
    time.sleep(backoff)


def _record_and_build_result(
    *,
    provider_name: str,
    llm_span: Any,
    parsed: _ParsedCompletion,
    active_model: str,
    requested_model: str,
    fallback_used: bool,
    attempts: int,
    t_req_start: float,
    t_wall_start: float,
    request_id: Optional[str],
) -> Dict[str, Any]:
    eff_model = parsed.model_reported or active_model or "unknown"
    cost_usd = estimate_cost_usd(
        eff_model,
        parsed.prompt_tokens,
        parsed.completion_tokens,
        thoughts_tokens=parsed.thoughts_tokens,
        source="live",
    )
    lat_ms = round((time.perf_counter() - t_req_start) * 1000, 2)
    wall_ms = round((time.perf_counter() - t_wall_start) * 1000, 2)
    tr_id = current_trace_id()

    llm_span.set_attribute("gen_ai.response.model", eff_model)
    if parsed.finish_reason:
        llm_span.set_attribute("gen_ai.response.finish_reasons", [parsed.finish_reason])
    if parsed.prompt_tokens is not None:
        llm_span.set_attribute("gen_ai.usage.input_tokens", parsed.prompt_tokens)
    if parsed.completion_tokens is not None:
        llm_span.set_attribute("gen_ai.usage.output_tokens", parsed.completion_tokens)
    llm_span.set_attribute("assay.llm.source", "live")
    llm_span.set_attribute("assay.llm.attempts", attempts)
    llm_span.set_attribute("assay.llm.fallback_used", fallback_used)
    if cost_usd is not None:
        llm_span.set_attribute("assay.llm.cost_usd", cost_usd)

    metrics_registry.record_llm(
        eff_model,
        "live",
        prompt_tokens=parsed.prompt_tokens or 0,
        completion_tokens=parsed.completion_tokens or 0,
        thoughts_tokens=parsed.thoughts_tokens or 0,
        cost_usd=cost_usd or 0.0,
    )
    record_llm_generation(
        name="llm.generate",
        model=eff_model,
        request_id=request_id,
        trace_id=tr_id,
        prompt_tokens=parsed.prompt_tokens,
        completion_tokens=parsed.completion_tokens,
        thoughts_tokens=parsed.thoughts_tokens,
        total_tokens=parsed.total_tokens,
        cost_usd=cost_usd,
        latency_ms=lat_ms,
        source="live",
        fallback_used=fallback_used,
    )
    return {
        "text": parsed.text,
        "model_used": eff_model,
        "model": eff_model,
        "requested_model": requested_model,
        "served_model_verified": bool(parsed.model_reported),
        "fallback_used": fallback_used,
        "provider": provider_name,
        "tokens": parsed.total_tokens,
        "total_tokens": parsed.total_tokens,
        "prompt_tokens": parsed.prompt_tokens,
        "completion_tokens": parsed.completion_tokens,
        "thoughts_tokens": parsed.thoughts_tokens,
        "cost_usd": cost_usd,
        "latency_ms": lat_ms,
        "total_wall_ms": wall_ms,
        "attempts": attempts,
        "source": "live",
        "finish_reason": parsed.finish_reason,
        "request_id": request_id,
        "trace_id": tr_id,
    }


def _run_cloud_call(
    *,
    provider_name: str,
    label: str,
    primary_model: str,
    request_id: Optional[str],
    reservation_id: Optional[str],
    invoke_fn: Callable[[str, float], _ParsedCompletion],
    extra_secret: Optional[str] = None,
) -> Dict[str, Any]:
    t_wall_start = time.perf_counter()
    active_res_id = reservation_id or current_quota_reservation()
    requested_model = primary_model
    model_name = primary_model
    backup_model = (settings.FALLBACK_MODEL or "").strip()
    if provider_name in ("aws_bedrock", "azure_foundry") and backup_model.lower().startswith("gemini"):
        backup_model = ""
    fallback_used = False

    def switch_to_backup(reason: str) -> bool:
        nonlocal model_name, fallback_used
        if fallback_used or not backup_model or backup_model == model_name:
            return False
        log.warning(
            "%s model %s failed (%s); switching to backup model %s",
            label, model_name, reason, backup_model,
        )
        model_name = backup_model
        fallback_used = True
        return True

    span_cm, _ = start_llm_span(model_name, provider=provider_name)
    with llm_api_key_scope(extra_secret), span_cm as llm_span:
        try:
            for attempt in range(3):
                attempt_timeout = min(30.0, ensure_budget(min_seconds=0.05, default=30.0))
                _consume_quota_unit(active_res_id, attempt)
                t_req_start = time.perf_counter()
                try:
                    parsed = invoke_fn(model_name, attempt_timeout)
                    return _record_and_build_result(
                        provider_name=provider_name,
                        llm_span=llm_span,
                        parsed=parsed,
                        active_model=model_name,
                        requested_model=requested_model,
                        fallback_used=fallback_used,
                        attempts=attempt + 1,
                        t_req_start=t_req_start,
                        t_wall_start=t_wall_start,
                        request_id=request_id,
                    )
                except _RetryableProviderError as err:
                    safe_err = redact_credentials(str(err), key=extra_secret)
                    if attempt < 2 and err.allow_fallback and switch_to_backup(safe_err):
                        continue
                    if attempt == 2:
                        log.warning(
                            "%s model %s failed after %s attempts: %s",
                            label, model_name, attempt + 1, safe_err,
                        )
                        raise UpstreamProviderError(safe_err or f"Upstream {label} error", status_code=err.status_code) from None
                    log.warning(
                        "%s model %s transient failure on attempt %s: %s",
                        label, model_name, attempt + 1, safe_err,
                    )
                except _TimeoutProviderError as err:
                    safe_err = redact_credentials(str(err), key=extra_secret)
                    if has_active_deadline() and remaining_budget(default=30.0) <= 0.05:
                        log.warning("%s model %s exceeded request deadline: %s", label, model_name, safe_err)
                        raise RequestTimeoutError(f"Upstream {label} request timed out.") from None
                    if attempt < 2 and switch_to_backup("timeout"):
                        log.warning("%s model %s timed out: %s", label, model_name, safe_err)
                        continue
                    if attempt == 2:
                        log.warning("%s model %s timed out after %s attempts: %s", label, model_name, attempt + 1, safe_err)
                        raise RequestTimeoutError(f"Upstream {label} request timed out.") from None
                    log.warning("%s model %s transient timeout on attempt %s: %s", label, model_name, attempt + 1, safe_err)
                _sleep_backoff_with_deadline(attempt)
            raise UpstreamProviderError(f"Upstream {label} unavailable", status_code=503)
        except Exception as exc:
            safe_exc = redact_credentials(str(exc), key=extra_secret)
            set_span_error(llm_span, exc)
            record_llm_generation(
                name="llm.generate",
                model=model_name,
                request_id=request_id,
                trace_id=current_trace_id(),
                source="live",
                fallback_used=fallback_used,
                error=safe_exc,
            )
            raise


def _parse_gemini_json_payload(data: Dict[str, Any], label: str) -> _ParsedCompletion:
    candidate = data["candidates"][0]
    finish_reason = candidate.get("finishReason")
    if finish_reason != "STOP":
        raise UpstreamProviderError("Provider returned an incomplete or blocked response", status_code=502)
    text = "".join(
        part.get("text", "")
        for part in candidate.get("content", {}).get("parts", [])
        if not part.get("thought", False)
    ).strip()
    if not text:
        raise UpstreamProviderError("Provider returned no public answer", status_code=502)
    usage = data.get("usageMetadata") or {}
    model_reported = data.get("modelVersion") or data.get("model")
    return _ParsedCompletion(
        text=text,
        model_reported=str(model_reported) if model_reported else None,
        finish_reason="STOP",
        prompt_tokens=_safe_nonneg_int(usage.get("promptTokenCount")),
        completion_tokens=_safe_nonneg_int(usage.get("candidatesTokenCount")),
        thoughts_tokens=_safe_nonneg_int(usage.get("thoughtsTokenCount")),
        total_tokens=_safe_nonneg_int(usage.get("totalTokenCount")),
    )


def _normalize_finish_reason(raw: Any) -> str:
    if raw is None:
        return ""
    name = getattr(raw, "name", None)
    if isinstance(name, str) and name:
        return name.upper()
    return str(raw).split(".")[-1].strip().upper()


def _parse_genai_sdk_response(response: Any) -> _ParsedCompletion:
    if isinstance(response, dict):
        return _parse_gemini_json_payload(response, "Vertex AI")
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        raise UpstreamProviderError("Vertex AI returned no candidates", status_code=502)
    candidate = candidates[0]
    finish_reason = _normalize_finish_reason(getattr(candidate, "finish_reason", None))
    if finish_reason != "STOP":
        raise UpstreamProviderError("Provider returned an incomplete or blocked response", status_code=502)
    content = getattr(candidate, "content", None)
    parts = getattr(content, "parts", None) or []
    if parts:
        text = "".join(
            str(getattr(part, "text", "") or "")
            for part in parts
            if not getattr(part, "thought", False)
        ).strip()
    else:
        text = str(getattr(response, "text", "") or "").strip()
    if not text:
        raise UpstreamProviderError("Provider returned no public answer", status_code=502)
    usage = getattr(response, "usage_metadata", None)
    model_reported = getattr(response, "model_version", None) or getattr(response, "model", None)
    return _ParsedCompletion(
        text=text,
        model_reported=str(model_reported) if model_reported else None,
        finish_reason="STOP",
        prompt_tokens=_safe_nonneg_int(getattr(usage, "prompt_token_count", None)) if usage else None,
        completion_tokens=_safe_nonneg_int(getattr(usage, "candidates_token_count", None)) if usage else None,
        thoughts_tokens=_safe_nonneg_int(getattr(usage, "thoughts_token_count", None)) if usage else None,
        total_tokens=_safe_nonneg_int(getattr(usage, "total_token_count", None)) if usage else None,
    )


def _handle_http_status_error(resp: httpx.Response, label: str, extra_secret: Optional[str] = None) -> None:
    if resp.status_code == 429:
        retry_after = _parse_retry_after(resp.headers, raw_body=resp.content or b"")
        metrics_registry.record_quota_exhausted("upstream_429")
        log.warning("%s returned HTTP 429 (retry_after=%ss)", label, retry_after)
        raise UpstreamRateLimitError(
            f"Upstream {label} rate limit exceeded (429). Retry after {retry_after}s.",
            retry_after=retry_after,
        ) from None
    if resp.status_code == 503:
        raise _RetryableProviderError(f"Upstream {label} error (503)", status_code=503, allow_fallback=True)
    if resp.status_code >= 400:
        log.warning(
            "%s returned HTTP %s: %s",
            label, resp.status_code, redact_credentials((resp.text or "")[:300], key=extra_secret),
        )
        raise UpstreamProviderError(f"Upstream {label} error ({resp.status_code})", status_code=502) from None


def _raise_for_vertex_sdk_error(err: Exception, label: str, extra_secret: Optional[str] = None) -> None:
    code = getattr(err, "code", None) or getattr(err, "status_code", None)
    status_str = str(getattr(err, "status", "") or "").upper()
    err_type = type(err).__name__
    safe_msg = redact_credentials(str(err), key=extra_secret)
    if code == 429 or "RESOURCE_EXHAUSTED" in status_str or "RESOURCE_EXHAUSTED" in safe_msg.upper():
        retry_after = _parse_retry_after(getattr(err, "headers", None))
        metrics_registry.record_quota_exhausted("upstream_429")
        log.warning("%s rate limited (retry_after=%ss): %s", label, retry_after, safe_msg)
        raise UpstreamRateLimitError(
            f"Upstream {label} rate limit exceeded (429). Retry after {retry_after}s.",
            retry_after=retry_after,
        ) from None
    if code == 504 or "DEADLINE_EXCEEDED" in status_str or "DEADLINE_EXCEEDED" in safe_msg.upper() or isinstance(err, (httpx.TimeoutException, TimeoutError)):
        raise _TimeoutProviderError(safe_msg or f"{label} timeout")
    if code == 503 or "UNAVAILABLE" in status_str:
        raise _RetryableProviderError(f"Upstream {label} error (503)", status_code=503, allow_fallback=True)
    if isinstance(err, (httpx.HTTPError, OSError)):
        raise _RetryableProviderError(f"Upstream {label} connection failure", status_code=503, allow_fallback=True)
    if code in (400, 401, 403, 404) or err_type in ("DefaultCredentialsError", "RefreshError", "GoogleAuthError"):
        log.warning("%s error (%s): %s", label, err_type, safe_msg)
        raise UpstreamProviderError(f"Upstream {label} error ({code or err_type})", status_code=502) from None
    if isinstance(err, (ValueError, KeyError, IndexError, TypeError, AttributeError)):
        log.warning("%s returned invalid response (%s): %s", label, err_type, safe_msg)
        raise UpstreamProviderError(f"{label} returned an invalid response", status_code=502) from None
    log.warning("%s unexpected error (%s): %s", label, err_type, safe_msg)
    raise UpstreamProviderError(f"Upstream {label} error ({err_type})", status_code=502) from None


def _raise_for_bedrock_error(err: Exception) -> None:
    err_type = type(err).__name__
    response = getattr(err, "response", None)
    safe_msg = redact_credentials(str(err))
    if isinstance(response, dict):
        code = str((response.get("Error") or {}).get("Code") or "")
        meta = response.get("ResponseMetadata") or {}
        http_status = meta.get("HTTPStatusCode")
        headers = meta.get("HTTPHeaders") or {}
        if code in ("ThrottlingException", "TooManyRequestsException") or http_status == 429:
            retry_after = _parse_retry_after(headers)
            metrics_registry.record_quota_exhausted("upstream_429")
            log.warning("AWS Bedrock throttled (%s, retry_after=%ss)", code or 429, retry_after)
            raise UpstreamRateLimitError(
                f"Upstream AWS Bedrock rate limit exceeded (429). Retry after {retry_after}s.",
                retry_after=retry_after,
            ) from None
        if http_status == 504 or code in ("ModelTimeoutException", "RequestTimeoutException"):
            raise _TimeoutProviderError(safe_msg or "AWS Bedrock timeout")
        if code in ("ServiceUnavailableException", "ModelNotReadyException") or http_status == 503:
            raise _RetryableProviderError(
                f"Upstream AWS Bedrock error ({code or 503})",
                status_code=503,
                allow_fallback=True,
            )
        if code == "InternalServerException" or (isinstance(http_status, int) and http_status >= 500):
            raise _RetryableProviderError(
                f"Upstream AWS Bedrock error ({code or http_status})",
                status_code=503,
                allow_fallback=False,
            )
        log.warning("AWS Bedrock client error (%s): %s", code or http_status, safe_msg)
        raise UpstreamProviderError(f"Upstream AWS Bedrock error ({code or http_status})", status_code=502) from None

    if err_type in ("ReadTimeoutError", "ConnectTimeoutError") or isinstance(err, TimeoutError):
        raise _TimeoutProviderError(safe_msg or "AWS Bedrock timeout")
    if err_type in ("EndpointConnectionError", "ConnectionClosedError") or isinstance(err, OSError):
        raise _RetryableProviderError("Upstream AWS Bedrock connection failure", status_code=503, allow_fallback=True)
    if err_type in ("NoCredentialsError", "PartialCredentialsError", "CredentialRetrievalError"):
        log.warning("AWS Bedrock credential error (%s): %s", err_type, safe_msg)
        raise UpstreamProviderError("AWS Bedrock credentials unavailable.", status_code=502) from None
    log.warning("AWS Bedrock error (%s): %s", err_type, safe_msg)
    raise UpstreamProviderError(f"Upstream AWS Bedrock error ({err_type})", status_code=502) from None


def _build_bedrock_converse_request(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    schema_dict: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    req: Dict[str, Any] = {
        "modelId": model,
        "messages": [{"role": "user", "content": [{"text": user_prompt}]}],
        "inferenceConfig": {
            "maxTokens": max_tokens,
            "temperature": float(temperature),
        },
    }
    if system_prompt:
        req["system"] = [{"text": system_prompt}]
    if schema_dict is not None:
        req["toolConfig"] = {
            "tools": [
                {
                    "toolSpec": {
                        "name": "structured_response",
                        "description": "Return the final response matching the required JSON schema.",
                        "inputSchema": {"json": schema_dict},
                    }
                }
            ],
            "toolChoice": {"tool": {"name": "structured_response"}},
        }
    return req


def _parse_bedrock_response(resp: Dict[str, Any], schema_dict: Optional[Dict[str, Any]]) -> _ParsedCompletion:
    stop_raw = str(resp.get("stopReason") or "").strip().lower()
    if stop_raw not in ("end_turn", "tool_use"):
        raise UpstreamProviderError("Provider returned an incomplete or blocked response", status_code=502)
    blocks = resp["output"]["message"]["content"]
    text = ""
    if schema_dict is not None:
        for block in blocks:
            if isinstance(block, dict) and isinstance(block.get("toolUse"), dict):
                tool_input = block["toolUse"].get("input")
                if tool_input is not None:
                    text = json.dumps(tool_input)
                    break
    if not text:
        text = "".join(
            str(block.get("text") or "")
            for block in blocks
            if isinstance(block, dict) and block.get("text") is not None
        ).strip()
    if not text:
        raise UpstreamProviderError("Provider returned no public answer", status_code=502)
    usage = resp.get("usage") or {}
    model_reported = resp.get("modelId") or resp.get("model")
    return _ParsedCompletion(
        text=text,
        model_reported=str(model_reported) if model_reported else None,
        finish_reason="STOP",
        prompt_tokens=_safe_nonneg_int(usage.get("inputTokens")),
        completion_tokens=_safe_nonneg_int(usage.get("outputTokens")),
        thoughts_tokens=None,
        total_tokens=_safe_nonneg_int(usage.get("totalTokens")),
    )


def _parse_azure_response(data: Dict[str, Any]) -> _ParsedCompletion:
    choice = data["choices"][0]
    finish_raw = str(choice.get("finish_reason") or "").strip().lower()
    if finish_raw != "stop":
        raise UpstreamProviderError("Provider returned an incomplete or blocked response", status_code=502)
    content = choice["message"].get("content")
    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        text = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("text") is not None
        ).strip()
    else:
        text = ""
    if not text:
        raise UpstreamProviderError("Provider returned no public answer", status_code=502)
    usage = data.get("usage") or {}
    comp_details = usage.get("completion_tokens_details")
    thoughts = _safe_nonneg_int(comp_details.get("reasoning_tokens")) if isinstance(comp_details, dict) else None
    model_reported = data.get("model")
    return _ParsedCompletion(
        text=text,
        model_reported=str(model_reported) if model_reported else None,
        finish_reason="STOP",
        prompt_tokens=_safe_nonneg_int(usage.get("prompt_tokens")),
        completion_tokens=_safe_nonneg_int(usage.get("completion_tokens")),
        thoughts_tokens=thoughts,
        total_tokens=_safe_nonneg_int(usage.get("total_tokens")),
    )


class LLMProvider(ABC):
    """Abstract base interface for pluggable multi-cloud LLM providers."""

    provider_name: str = ""

    @abstractmethod
    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request_id: Optional[str] = None,
        reservation_id: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        response_schema: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Execute a live LLM completion and return the unified LLMService contract dict."""


class VertexAIProvider(LLMProvider):
    """GCP Vertex AI adapter via `google-genai` SDK or ADC Bearer REST (zero static API keys)."""

    provider_name = "vertex_ai"

    def __init__(
        self,
        *,
        project_id: Optional[str] = None,
        location: Optional[str] = None,
        model: Optional[str] = None,
        client_factory: Optional[Callable[[str, str], Any]] = None,
        token_provider: Optional[Callable[[], str]] = None,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self._project_id = project_id
        self._location = location
        self._model = model
        self._client_factory = client_factory
        self._token_provider = token_provider
        self._http_client = http_client

    def _resolve_config(self) -> Tuple[str, str, str]:
        project = (self._project_id if self._project_id is not None else settings.VERTEX_PROJECT_ID).strip()
        location = (self._location if self._location is not None else settings.VERTEX_LOCATION).strip()
        model = (self._model if self._model is not None else (settings.DEFAULT_MODEL or "gemini-2.5-flash")).strip()
        if not project or not _SAFE_GCP_PROJECT_RE.fullmatch(project):
            raise UpstreamProviderError("VERTEX_PROJECT_ID is missing or invalid.", status_code=502)
        if not location or not _SAFE_REGION_RE.fullmatch(location):
            raise UpstreamProviderError("VERTEX_LOCATION is missing or invalid.", status_code=502)
        if not model or not _SAFE_MODEL_SEGMENT_RE.fullmatch(model):
            raise UpstreamProviderError("Vertex AI model identifier is invalid.", status_code=502)
        return project, location, model

    def _acquire_adc_token(self) -> str:
        ensure_budget("Vertex AI ADC token acquisition")
        if self._token_provider is not None:
            try:
                token = str(self._token_provider() or "").strip()
            except Exception as err:
                log.warning("Vertex AI token provider failed: %s", redact_credentials(str(err)))
                raise UpstreamProviderError("Vertex AI ADC token acquisition failed.", status_code=502) from None
            ensure_budget("Vertex AI ADC token acquisition")
            if not token:
                raise UpstreamProviderError("Vertex AI ADC token provider returned an empty token.", status_code=502)
            return token
        try:
            import google.auth
            from google.auth.transport.requests import Request as GoogleAuthRequest
        except ImportError:
            raise UpstreamProviderError(
                "Vertex AI requires google-genai or google-auth to be installed.",
                status_code=502,
            ) from None
        try:
            creds, _ = google.auth.default(scopes=[_VERTEX_SCOPE])
            if not getattr(creds, "token", None) or getattr(creds, "expired", False):
                creds.refresh(GoogleAuthRequest())
            token = str(getattr(creds, "token", "") or "").strip()
        except Exception as err:
            log.warning("Vertex AI ADC credential failure: %s", redact_credentials(str(err)))
            raise UpstreamProviderError("Vertex AI ADC credentials unavailable.", status_code=502) from None
        ensure_budget("Vertex AI ADC token acquisition")
        if not token:
            raise UpstreamProviderError("Vertex AI ADC returned an empty access token.", status_code=502)
        return token

    def _call_rest(
        self,
        *,
        project: str,
        location: str,
        model: str,
        token: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        schema_dict: Optional[Dict[str, Any]],
        timeout: float,
    ) -> _ParsedCompletion:
        if not _SAFE_MODEL_SEGMENT_RE.fullmatch(model):
            raise UpstreamProviderError("Vertex AI model identifier is invalid.", status_code=502)
        host = "aiplatform.googleapis.com" if location == "global" else f"{location}-aiplatform.googleapis.com"
        url = (
            f"https://{host}/v1/projects/{quote(project, safe='')}/locations/{quote(location, safe='')}"
            f"/publishers/google/models/{quote(model, safe='')}:generateContent"
        )
        gen_config: Dict[str, Any] = {
            "temperature": float(temperature),
            "maxOutputTokens": max_tokens,
        }
        if not model.startswith("gemini-3"):
            gen_config["thinkingConfig"] = {"thinkingBudget": 0}
        if schema_dict is not None:
            gen_config["responseMimeType"] = "application/json"
            gen_config["responseJsonSchema"] = schema_dict
        payload: Dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_config,
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        resp = None
        try:
            resp = post_json(
                url,
                payload,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                timeout=timeout,
                client=self._http_client,
                max_bytes=MAX_UPSTREAM_RESPONSE_BYTES,
            )
            _handle_http_status_error(resp, "Vertex AI", extra_secret=token)
            return _parse_gemini_json_payload(resp.json(), "Vertex AI")
        except (UpstreamRateLimitError, UpstreamProviderError, RequestTimeoutError, _RetryableProviderError):
            raise
        except (httpx.TimeoutException, TimeoutError) as err:
            raise _TimeoutProviderError(redact_credentials(str(err), key=token))
        except (httpx.HTTPError, OSError) as err:
            raise _RetryableProviderError(
                redact_credentials(str(err), key=token) or "Upstream Vertex AI connection failure",
                status_code=503,
                allow_fallback=True,
            )
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
            log.warning("Vertex AI returned malformed payload: %s", redact_credentials(str(err), key=token))
            raise UpstreamProviderError("Provider returned an invalid response", status_code=502) from None
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

    def _call_sdk(
        self,
        *,
        client: Any,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        schema_dict: Optional[Dict[str, Any]],
        timeout: float = 30.0,
    ) -> _ParsedCompletion:
        cfg: Dict[str, Any] = {
            "temperature": float(temperature),
            "max_output_tokens": max_tokens,
            "http_options": {"timeout": max(50, int(float(timeout) * 1000))},
        }
        if not model.startswith("gemini-3"):
            cfg["thinking_config"] = {"thinking_budget": 0}
        if system_prompt:
            cfg["system_instruction"] = system_prompt
        if schema_dict is not None:
            cfg["response_mime_type"] = "application/json"
            cfg["response_json_schema"] = schema_dict
        try:
            response = client.models.generate_content(model=model, contents=user_prompt, config=cfg)
            return _parse_genai_sdk_response(response)
        except (UpstreamRateLimitError, UpstreamProviderError, RequestTimeoutError, _RetryableProviderError, _TimeoutProviderError):
            raise
        except Exception as err:
            _raise_for_vertex_sdk_error(err, "Vertex AI")

    def _prepare_backend(self, project: str, location: str) -> Tuple[str, Any]:
        if self._client_factory is not None:
            try:
                return "sdk", self._client_factory(project, location)
            except Exception as err:
                log.warning("Vertex AI client_factory failed: %s", redact_credentials(str(err)))
                raise UpstreamProviderError("Vertex AI client initialization failed.", status_code=502) from None
        if self._token_provider is not None:
            return "rest", self._acquire_adc_token()
        try:
            from google import genai
        except ImportError:
            return "rest", self._acquire_adc_token()
        try:
            return "sdk", genai.Client(vertexai=True, project=project, location=location)
        except Exception as err:
            log.warning("Vertex AI google-genai Client init failed: %s", redact_credentials(str(err)))
            raise UpstreamProviderError("Vertex AI client initialization failed.", status_code=502) from None

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request_id: Optional[str] = None,
        reservation_id: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        response_schema: Optional[Any] = None,
    ) -> Dict[str, Any]:
        project, location, model = self._resolve_config()
        schema_dict = _resolve_json_schema(response_schema)
        safe_max_tokens = max(1, int(max_tokens))
        mode, backend = self._prepare_backend(project, location)
        extra_secret = backend if mode == "rest" else None

        def invoke(active_model: str, timeout: float) -> _ParsedCompletion:
            if mode == "sdk":
                return self._call_sdk(
                    client=backend,
                    model=active_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    max_tokens=safe_max_tokens,
                    schema_dict=schema_dict,
                    timeout=timeout,
                )
            return self._call_rest(
                project=project,
                location=location,
                model=active_model,
                token=backend,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=safe_max_tokens,
                schema_dict=schema_dict,
                timeout=timeout,
            )

        return _run_cloud_call(
            provider_name=self.provider_name,
            label="Vertex AI",
            primary_model=model,
            request_id=request_id,
            reservation_id=reservation_id,
            invoke_fn=invoke,
            extra_secret=extra_secret,
        )


class AWSBedrockProvider(LLMProvider):
    """AWS Bedrock Runtime `converse` adapter using IAM/IRSA default credential chain."""

    provider_name = "aws_bedrock"

    def __init__(
        self,
        *,
        region_name: Optional[str] = None,
        model_id: Optional[str] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self._region_name = region_name
        self._model_id = model_id
        self._client_factory = client_factory

    def _resolve_config(self) -> Tuple[str, str]:
        region = (self._region_name if self._region_name is not None else settings.AWS_REGION).strip()
        model = (self._model_id if self._model_id is not None else settings.BEDROCK_MODEL_ID).strip()
        if not region or not _SAFE_REGION_RE.fullmatch(region):
            raise UpstreamProviderError("AWS_REGION is missing or invalid.", status_code=502)
        if not model:
            raise UpstreamProviderError("BEDROCK_MODEL_ID is not configured.", status_code=502)
        return region, model

    def _build_client(self, region: str, timeout: float) -> Any:
        if self._client_factory is not None:
            try:
                return self._client_factory(region)
            except Exception as err:
                log.warning("AWS Bedrock client_factory failed: %s", redact_credentials(str(err)))
                raise UpstreamProviderError("AWS Bedrock client initialization failed.", status_code=502) from None
        try:
            import boto3
            from botocore.config import Config
        except ImportError:
            raise UpstreamProviderError("AWS Bedrock SDK (boto3) is not installed.", status_code=502) from None
        try:
            cfg = Config(
                region_name=region,
                connect_timeout=min(5.0, timeout),
                read_timeout=timeout,
                retries={"max_attempts": 1, "mode": "standard"},
            )
            return boto3.client("bedrock-runtime", region_name=region, config=cfg)
        except Exception as err:
            log.warning("AWS Bedrock boto3 client init failed: %s", redact_credentials(str(err)))
            raise UpstreamProviderError("AWS Bedrock client initialization failed.", status_code=502) from None

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request_id: Optional[str] = None,
        reservation_id: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        response_schema: Optional[Any] = None,
    ) -> Dict[str, Any]:
        region, model = self._resolve_config()
        schema_dict = _resolve_json_schema(response_schema)
        safe_max_tokens = max(1, int(max_tokens))

        # Fail fast if boto3 is absent before consuming quota, and build injected clients once per call.
        injected_client: Optional[Any] = None
        if self._client_factory is not None:
            injected_client = self._build_client(region, 30.0)
        else:
            try:
                importlib.import_module("boto3")
            except ImportError:
                raise UpstreamProviderError("AWS Bedrock SDK (boto3) is not installed.", status_code=502) from None

        def invoke(active_model: str, timeout: float) -> _ParsedCompletion:
            client = injected_client if injected_client is not None else self._build_client(region, timeout)
            req = _build_bedrock_converse_request(
                model=active_model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=safe_max_tokens,
                schema_dict=schema_dict,
            )
            try:
                resp = client.converse(**req)
            except (UpstreamRateLimitError, UpstreamProviderError, RequestTimeoutError):
                raise
            except Exception as err:
                _raise_for_bedrock_error(err)
            try:
                return _parse_bedrock_response(resp, schema_dict)
            except (UpstreamProviderError, UpstreamRateLimitError, RequestTimeoutError):
                raise
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
                log.warning("AWS Bedrock returned malformed payload: %s", redact_credentials(str(err)))
                raise UpstreamProviderError("Provider returned an invalid response", status_code=502) from None

        return _run_cloud_call(
            provider_name=self.provider_name,
            label="AWS Bedrock",
            primary_model=model,
            request_id=request_id,
            reservation_id=reservation_id,
            invoke_fn=invoke,
        )


class AzureFoundryProvider(LLMProvider):
    """Azure AI Foundry adapter using Entra ID Managed Identity + pooled httpx."""

    provider_name = "azure_foundry"

    def __init__(
        self,
        *,
        endpoint: Optional[str] = None,
        deployment: Optional[str] = None,
        api_version: Optional[str] = None,
        token_scope: Optional[str] = None,
        credential_factory: Optional[Callable[[], Any]] = None,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self._endpoint = endpoint
        self._deployment = deployment
        self._api_version = api_version
        self._token_scope = token_scope
        self._credential_factory = credential_factory
        self._http_client = http_client

    def _resolve_config(self) -> Tuple[str, str, str, str]:
        raw_endpoint = self._endpoint if self._endpoint is not None else settings.AZURE_FOUNDRY_ENDPOINT
        endpoint = _validate_azure_endpoint(raw_endpoint)
        deployment = (
            self._deployment if self._deployment is not None else settings.AZURE_FOUNDRY_DEPLOYMENT
        ).strip()
        if not deployment:
            raise UpstreamProviderError("AZURE_FOUNDRY_DEPLOYMENT is not configured.", status_code=502)
        api_version = (
            self._api_version if self._api_version is not None else settings.AZURE_FOUNDRY_API_VERSION
        ).strip() or "2024-05-01-preview"
        if not _SAFE_API_VERSION_RE.fullmatch(api_version):
            raise UpstreamProviderError("AZURE_FOUNDRY_API_VERSION is invalid.", status_code=502)
        token_scope = (
            self._token_scope if self._token_scope is not None else settings.AZURE_FOUNDRY_TOKEN_SCOPE
        ).strip() or "https://cognitiveservices.azure.com/.default"
        return endpoint, deployment, api_version, token_scope

    def _acquire_entra_token(self, token_scope: str) -> str:
        ensure_budget("Azure Managed Identity token acquisition")
        if self._credential_factory is not None:
            try:
                cred = self._credential_factory()
            except Exception as err:
                log.warning("Azure credential_factory failed: %s", redact_credentials(str(err)))
                raise UpstreamProviderError("Azure Managed Identity initialization failed.", status_code=502) from None
        else:
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError:
                raise UpstreamProviderError(
                    "Azure Identity SDK (azure-identity) is not installed.",
                    status_code=502,
                ) from None
            try:
                cred = DefaultAzureCredential()
            except Exception as err:
                log.warning("Azure DefaultAzureCredential init failed: %s", redact_credentials(str(err)))
                raise UpstreamProviderError("Azure Managed Identity initialization failed.", status_code=502) from None
        try:
            token_obj = cred.get_token(token_scope)
            token = str(getattr(token_obj, "token", "") or "").strip()
        except Exception as err:
            log.warning("Azure Entra token acquisition failed: %s", redact_credentials(str(err)))
            raise UpstreamProviderError("Azure Managed Identity token acquisition failed.", status_code=502) from None
        ensure_budget("Azure Managed Identity token acquisition")
        if not token:
            raise UpstreamProviderError("Azure Managed Identity returned an empty token.", status_code=502)
        return token

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request_id: Optional[str] = None,
        reservation_id: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        response_schema: Optional[Any] = None,
    ) -> Dict[str, Any]:
        endpoint, deployment, api_version, token_scope = self._resolve_config()
        schema_dict = _resolve_json_schema(response_schema)
        safe_max_tokens = max(1, int(max_tokens))
        token = self._acquire_entra_token(token_scope)
        url = f"{endpoint}/models/chat/completions?api-version={quote(api_version, safe='')}"

        def invoke(active_model: str, timeout: float) -> _ParsedCompletion:
            messages: List[Dict[str, str]] = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": user_prompt})
            payload: Dict[str, Any] = {
                "model": active_model,
                "messages": messages,
                "max_tokens": safe_max_tokens,
                "temperature": float(temperature),
            }
            if schema_dict is not None:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "response",
                        "strict": False,
                        "schema": schema_dict,
                    },
                }
            resp = None
            try:
                resp = post_json(
                    url,
                    payload,
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                    timeout=timeout,
                    client=self._http_client,
                    max_bytes=MAX_UPSTREAM_RESPONSE_BYTES,
                )
                _handle_http_status_error(resp, "Azure AI Foundry", extra_secret=token)
                return _parse_azure_response(resp.json())
            except (UpstreamRateLimitError, UpstreamProviderError, RequestTimeoutError, _RetryableProviderError):
                raise
            except (httpx.TimeoutException, TimeoutError) as err:
                raise _TimeoutProviderError(redact_credentials(str(err), key=token))
            except (httpx.HTTPError, OSError) as err:
                raise _RetryableProviderError(
                    redact_credentials(str(err), key=token) or "Upstream Azure AI Foundry connection failure",
                    status_code=503,
                    allow_fallback=True,
                )
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
                log.warning("Azure AI Foundry returned malformed payload: %s", redact_credentials(str(err), key=token))
                raise UpstreamProviderError("Provider returned an invalid response", status_code=502) from None
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass

        return _run_cloud_call(
            provider_name=self.provider_name,
            label="Azure AI Foundry",
            primary_model=deployment,
            request_id=request_id,
            reservation_id=reservation_id,
            invoke_fn=invoke,
            extra_secret=token,
        )


_DEFAULT_PROVIDER_CLASSES: Dict[str, type[LLMProvider]] = {
    "vertex_ai": VertexAIProvider,
    "aws_bedrock": AWSBedrockProvider,
    "azure_foundry": AzureFoundryProvider,
}


def register_provider_factory(provider_name: str, factory: Callable[[], LLMProvider]) -> None:
    """Register a custom factory for testing or alternate cloud provider wiring."""
    key = (provider_name or "").strip().lower()
    if not key:
        raise ValueError("provider_name must be a non-empty string")
    with _FACTORY_LOCK:
        _CUSTOM_FACTORIES[key] = factory


def reset_provider_factories() -> None:
    """Clear all registered custom provider factories."""
    with _FACTORY_LOCK:
        _CUSTOM_FACTORIES.clear()


def get_cloud_provider(provider_name: str) -> LLMProvider:
    key = (provider_name or "").strip().lower()
    with _FACTORY_LOCK:
        factory = _CUSTOM_FACTORIES.get(key)
    if factory is not None:
        return factory()
    cls = _DEFAULT_PROVIDER_CLASSES.get(key)
    if cls is None:
        raise ValueError(
            f"Unsupported cloud LLM provider {provider_name!r}; "
            f"expected one of: {', '.join(sorted(_DEFAULT_PROVIDER_CLASSES))}."
        )
    return cls()


def generate_with_cloud_provider(
    provider_name: str,
    *,
    system_prompt: str,
    user_prompt: str,
    request_id: Optional[str] = None,
    reservation_id: Optional[str] = None,
    temperature: float = 0.3,
    max_tokens: int = 1024,
    response_schema: Optional[Any] = None,
) -> Dict[str, Any]:
    """Dispatch a live completion call to the configured cloud LLMProvider adapter."""
    provider = get_cloud_provider(provider_name)
    return provider.generate(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        request_id=request_id,
        reservation_id=reservation_id,
        temperature=temperature,
        max_tokens=max_tokens,
        response_schema=response_schema,
    )


__all__ = [
    "AWSBedrockProvider",
    "AzureFoundryProvider",
    "LLMProvider",
    "VertexAIProvider",
    "generate_with_cloud_provider",
    "get_cloud_provider",
    "register_provider_factory",
    "reset_provider_factories",
]
