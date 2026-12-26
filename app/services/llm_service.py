"""
Unified LLM Provider Service Factory (Pooled httpx, Native Gemini systemInstruction & responseJsonSchema)
"""

import contextlib
import json
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Iterator, Optional, Tuple

import httpx

from app.core.config import settings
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

log = logging.getLogger(__name__)

_MOCK_NOTICE = "Running in local mock mode (GEMINI_API_KEY not configured)."
_MAX_RETRY_INFO_BYTES = 16 * 1024

_QUOTA_RESERVATION_ID: ContextVar[Optional[str]] = ContextVar("assay_quota_reservation_id", default=None)
_LLM_API_KEY: ContextVar[Optional[str]] = ContextVar("assay_llm_api_key", default=None)


@contextlib.contextmanager
def quota_reservation_scope(reservation_id: Optional[str]) -> Iterator[Optional[str]]:
    """Bind a quota reservation ID for background worker threads without a Flask request context."""
    tok = _QUOTA_RESERVATION_ID.set(reservation_id)
    try:
        yield reservation_id
    finally:
        _QUOTA_RESERVATION_ID.reset(tok)


@contextlib.contextmanager
def llm_api_key_scope(api_key: Optional[str]) -> Iterator[Optional[str]]:
    """Bind an explicit per-invocation API key outside LangGraph state/checkpoints."""
    tok = _LLM_API_KEY.set(api_key.strip() if isinstance(api_key, str) and api_key.strip() else None)
    try:
        yield api_key
    finally:
        _LLM_API_KEY.reset(tok)


def current_quota_reservation() -> Optional[str]:
    """Capture active quota reservation before LangGraph dispatches work to threads."""
    from flask import g, has_request_context
    if has_request_context():
        res_id = getattr(g, "quota_reservation_id", None)
        if res_id:
            return res_id
    return _QUOTA_RESERVATION_ID.get()


def runtime_from_config(config: Optional[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
    """Extract non-secret (request_id, reservation_id) from LangGraph RunnableConfig."""
    configurable = (config or {}).get("configurable") if isinstance(config, dict) else None
    if isinstance(configurable, dict):
        return configurable.get("request_id"), configurable.get("reservation_id") or current_quota_reservation()
    return None, current_quota_reservation()


_HIGH_SPEC_TOKEN_RE = re.compile(
    r"(?:"
    r"AIza[A-Za-z0-9_%-]{10,}"
    r"|AQ\.[A-Za-z0-9._%-]{12,}"
    r"|(?<![A-Za-z0-9])assay_k_[A-Za-z0-9_-]{12,}"
    r"|(?<![A-Za-z0-9])assay_rst_[A-Za-z0-9_-]{12,}"
    r"|(?<![A-Za-z0-9])(?i:assay_rc_)(?:[A-Za-z0-9]{4}(?:[ \t-]+[A-Za-z0-9]{4}){3}|[A-Za-z0-9_-]{12,})"
    r"|ya29\.[A-Za-z0-9._-]{16,}"
    r"|lsv2_(?:pt|sk)_[A-Za-z0-9_-]{10,}"
    r"|(?:pk|sk)-lf-[A-Za-z0-9_-]{10,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r")"
)
_BOUNDED_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])"
    r"|sk-[A-Za-z0-9_-]{10,}"
    r")"
)
_DSN_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:@/\s]*:)([^@/\s]+)(@)")
_QUERY_SECRET_RE = re.compile(
    r"(?i)((?:[?&]|%3[fF]|%26)(?:key|api[_-]?key|token|access_token|secret|password|x-goog-api-key)(?:=|%3[dD]))(?:(?!%26)[^&\s\"'<>])+"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b((?:Bearer|Basic|Token)(?:\s+|%20|\+))[A-Za-z0-9._~+/=%-]{10,}"
)
_SESSION_COOKIE_RE = re.compile(r"(?i)(\bauth_session=)[^\s;\"']+")
_QUOTED_DQ_SECRET_RE = re.compile(
    r"""(?i)((?<![A-Za-z0-9])["']?(?:[A-Za-z0-9_.-]*_)?(?:api[_-]?key|secret[_-]?access[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|recovery[_-]?code|secret|token|password|x-goog-api-key)["']?\s*[:=]\s*")([^"\r\n]{8,})(")"""
)
_QUOTED_SQ_SECRET_RE = re.compile(
    r"""(?i)((?<![A-Za-z0-9])["']?(?:[A-Za-z0-9_.-]*_)?(?:api[_-]?key|secret[_-]?access[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|recovery[_-]?code|secret|token|password|x-goog-api-key)["']?\s*[:=]\s*')([^'\r\n]{8,})(')"""
)
_UNQUOTED_SECRET_RE = re.compile(
    r"""(?i)((?<![A-Za-z0-9])["']?(?:[A-Za-z0-9_.-]*_)?(?:api[_-]?key|secret[_-]?access[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|recovery[_-]?code|secret|token|password|x-goog-api-key)["']?\s*[:=]\s*)([^\s"'&,;}{]{8,})"""
)


def redact_credentials(text: Any, key: Optional[str] = None) -> str:
    """Sanitize any API keys or secrets from exception messages, logs, and database records."""
    if text is None:
        return ""
    if isinstance(text, bytes):
        sanitized = text.decode("utf-8", errors="replace")
    elif isinstance(text, str):
        sanitized = text
    else:
        sanitized = str(text)
    if not sanitized:
        return ""

    otlp_header_secrets = [
        pair.split("=", 1)[1].strip()
        for pair in (settings.OTEL_EXPORTER_OTLP_HEADERS or "").split(",")
        if "=" in pair
    ]
    url_passwords = []
    for dsn in (settings.DATABASE_URL or "", settings.REDIS_URL or ""):
        m = _DSN_USERINFO_RE.search(dsn)
        if m:
            url_passwords.append(m.group(2))
    raw_secrets = (
        key,
        _LLM_API_KEY.get(),
        settings.GEMINI_API_KEY,
        settings.LANGFUSE_SECRET_KEY,
        settings.LANGSMITH_API_KEY,
        settings.METRICS_AUTH_TOKEN,
        settings.ADMIN_PASSWORD,
        os.environ.get("LANGSMITH_API_KEY", ""),
        os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
        os.environ.get("AWS_SESSION_TOKEN", ""),
        os.environ.get("AZURE_CLIENT_SECRET", ""),
        os.environ.get("GOOGLE_API_KEY", ""),
        *otlp_header_secrets,
        *url_passwords,
    )
    active_secrets = []
    for secret in raw_secrets:
        if isinstance(secret, str):
            trimmed = secret.strip()
            if len(trimmed) >= 8 or (secret is key and trimmed):
                active_secrets.append(trimmed)
    # Longest first prevents shorter prefix secrets from leaving unredacted suffixes.
    for trimmed in sorted(set(active_secrets), key=len, reverse=True):
        sanitized = sanitized.replace(trimmed, "REDACTED")

    sanitized = _DSN_USERINFO_RE.sub(r"\g<1>REDACTED\g<3>", sanitized)
    sanitized = _QUERY_SECRET_RE.sub(r"\g<1>REDACTED", sanitized)
    sanitized = _HIGH_SPEC_TOKEN_RE.sub("REDACTED", sanitized)
    sanitized = _BOUNDED_TOKEN_RE.sub("REDACTED", sanitized)
    sanitized = _AUTH_HEADER_RE.sub(r"\g<1>REDACTED", sanitized)
    sanitized = _SESSION_COOKIE_RE.sub(r"\g<1>REDACTED", sanitized)
    sanitized = _QUOTED_DQ_SECRET_RE.sub(r"\g<1>REDACTED\g<3>", sanitized)
    sanitized = _QUOTED_SQ_SECRET_RE.sub(r"\g<1>REDACTED\g<3>", sanitized)
    sanitized = _UNQUOTED_SECRET_RE.sub(r"\g<1>REDACTED", sanitized)
    return sanitized


def _resolve_json_schema(response_schema: Any) -> Optional[Dict[str, Any]]:
    if response_schema is None:
        return None
    if isinstance(response_schema, dict):
        return response_schema
    if hasattr(response_schema, "model_json_schema"):
        return response_schema.model_json_schema()
    raise TypeError("response_schema must be a Pydantic BaseModel subclass or JSON Schema dict")


class LLMService:
    @staticmethod
    def generate(
        system_prompt: str,
        user_prompt: str,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        client_ip: Optional[str] = None,
        request_id: Optional[str] = None,
        reservation_id: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        response_schema: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Gemini REST generation endpoint over pooled httpx with:
        1. Server-owned model enforcement (settings.DEFAULT_MODEL + optional settings.FALLBACK_MODEL).
        2. Native Gemini root-level systemInstruction and optional responseJsonSchema.
        3. Header-based auth (x-goog-api-key, never in URL) and zero credential leakage in logs.
        4. Honest local mock fallback (confidence="Low" + explicit notice) ONLY when no key is set.
        5. Atomic quota consumption before outbound HTTP calls + wall-clock deadline enforcement.
        """
        t_wall_start = time.perf_counter()

        def _return_mock_response() -> Dict[str, Any]:
            wall_ms = round((time.perf_counter() - t_wall_start) * 1000, 2)
            tr_id = current_trace_id()
            span_cm, _ = start_llm_span("mock-fallback", provider="mock")
            with span_cm as span:
                span.set_attribute("gen_ai.response.model", "mock-fallback")
                span.set_attribute("assay.llm.source", "mock")
                span.set_attribute("assay.llm.attempts", 0)
                span.set_attribute("assay.llm.fallback_used", False)
                span.set_attribute("assay.llm.cost_usd", 0.0)
            metrics_registry.record_llm("mock-fallback", "mock", cost_usd=0.0)
            record_llm_generation(
                name="llm.generate",
                model="mock-fallback",
                request_id=request_id,
                trace_id=tr_id,
                cost_usd=0.0,
                latency_ms=0.0,
                source="mock",
                fallback_used=False,
            )
            return {
                "text": LLMService._fallback_mock_response(user_prompt, notice=_MOCK_NOTICE),
                "model_used": "mock-fallback", "model": "mock-fallback",
                "requested_model": requested_model, "fallback_used": False,
                "served_model_verified": False, "source": "mock", "provider": "mock",
                "notice": _MOCK_NOTICE,
                "tokens": None, "total_tokens": None, "prompt_tokens": None,
                "completion_tokens": None, "thoughts_tokens": None,
                "cost_usd": 0.0,
                "latency_ms": None, "finish_reason": None,
                "total_wall_ms": wall_ms,
                "attempts": 0,
                "request_id": request_id,
                "trace_id": tr_id,
            }

        approved_model = settings.DEFAULT_MODEL or "gemini-3.8-flash"
        requested_model = approved_model
        model_name = approved_model

        active_backend = settings.normalized_llm_provider()
        if active_backend != "gemini_api":
            if not settings.is_live_llm_configured() and settings.ALLOW_MOCK_LLM:
                return _return_mock_response()
            from app.services.llm_providers import generate_with_cloud_provider

            return generate_with_cloud_provider(
                active_backend,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                request_id=request_id,
                reservation_id=reservation_id,
                temperature=temperature,
                max_tokens=max_tokens,
                response_schema=response_schema,
            )

        # Key resolution: explicit parameter -> ContextVar scope -> server settings.
        if api_key and isinstance(api_key, str) and api_key.strip():
            effective_key = api_key.strip()
        else:
            scoped_key = _LLM_API_KEY.get()
            effective_key = scoped_key or (settings.GEMINI_API_KEY.strip() if settings.GEMINI_API_KEY else "")

        if not effective_key:
            env = (settings.ENVIRONMENT or "development").strip().lower()
            if env not in ("development", "dev", "test", "testing") and not settings.ALLOW_MOCK_LLM:
                raise UpstreamProviderError(
                    "LLM provider credentials are not configured for production execution.",
                    status_code=502,
                )
            return _return_mock_response()

        active_res_id = reservation_id or current_quota_reservation()
        backup_model = (settings.FALLBACK_MODEL or "").strip()
        fallback_used = False
        schema_dict = _resolve_json_schema(response_schema)

        def build_request(model: str) -> Tuple[str, Dict[str, Any]]:
            gen_config: Dict[str, Any] = {
                "temperature": temperature,
                "maxOutputTokens": max(1, int(max_tokens)),
            }
            if schema_dict is not None:
                gen_config["responseMimeType"] = "application/json"
                gen_config["responseJsonSchema"] = schema_dict
            # A legacy thinkingBudget override is not portable to Gemini 3 models.
            if not model.startswith(("gemini-3-", "gemini-3.")):
                gen_config["thinkingConfig"] = {"thinkingBudget": 0}
            payload: Dict[str, Any] = {
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": gen_config,
            }
            if system_prompt:
                payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            return url, payload

        def switch_to_backup(reason: str) -> bool:
            """Move remaining attempts to the backup model once; never on 429 or auth/billing errors."""
            nonlocal model_name, url, payload, fallback_used
            if fallback_used or not backup_model or backup_model == model_name:
                return False
            log.warning("Gemini model %s failed (%s); switching to backup model %s", model_name, reason, backup_model)
            model_name = backup_model
            url, payload = build_request(model_name)
            fallback_used = True
            return True

        url, payload = build_request(model_name)
        span_cm, _ = start_llm_span(model_name, provider="google_gemini")
        with llm_api_key_scope(effective_key), span_cm as llm_span:
            try:
                for attempt in range(3):
                    attempt_timeout = min(30.0, ensure_budget(min_seconds=0.05, default=30.0))
                    use_reservation = attempt == 0 and bool(active_res_id)
                    if not (use_reservation and rate_limiter.consume_reservation(active_res_id)):
                        capacity = rate_limiter.acquire_global_gemini(units=1)
                        if not capacity.allowed:
                            metrics_registry.record_quota_exhausted("global_gemini")
                            raise GlobalQuotaExhaustedError(
                                f"Global daily Gemini API quota reached ({rate_limiter.host_daily_limit} requests/day). Retry after {capacity.retry_after}s.",
                                retry_after=capacity.retry_after,
                            )
                    t_req_start = time.perf_counter()
                    resp = None
                    try:
                        resp = post_json(
                            url,
                            payload,
                            headers={"Content-Type": "application/json", "x-goog-api-key": effective_key},
                            timeout=attempt_timeout,
                            max_bytes=MAX_UPSTREAM_RESPONSE_BYTES,
                        )
                        if resp.status_code == 429:
                            retry_after = LLMService._retry_after(resp)
                            metrics_registry.record_quota_exhausted("upstream_429")
                            log.warning("Gemini model %s returned HTTP 429 (retry_after=%ss)", model_name, retry_after)
                            raise UpstreamRateLimitError(
                                f"Upstream Gemini API rate limit exceeded (429). Retry after {retry_after}s.",
                                retry_after=retry_after,
                            ) from None
                        if resp.status_code in (503, 404) and attempt < 2 and switch_to_backup(f"HTTP {resp.status_code}"):
                            continue
                        if resp.status_code >= 400:
                            if resp.status_code != 503 or attempt == 2:
                                log.warning(
                                    "Gemini model %s failed with HTTP %s on attempt %s",
                                    model_name, resp.status_code, attempt + 1,
                                )
                                raise UpstreamProviderError(
                                    f"Upstream Gemini API error ({resp.status_code})",
                                    status_code=503 if resp.status_code == 503 else 502,
                                ) from None
                            log.warning(
                                "Gemini model %s returned transient HTTP 503 on attempt %s; backing off",
                                model_name, attempt + 1,
                            )
                        else:
                            data = resp.json()
                            candidate = data["candidates"][0]
                            finish_reason = candidate.get("finishReason")
                            if finish_reason != "STOP":
                                raise UpstreamProviderError("Provider returned an incomplete or blocked response")
                            text = "".join(
                                part.get("text", "") for part in candidate.get("content", {}).get("parts", [])
                                if not part.get("thought", False)
                            ).strip()
                            if not text:
                                raise UpstreamProviderError("Provider returned no public answer")
                            usage = data.get("usageMetadata") or {}

                            def count(field):
                                value = usage.get(field)
                                return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

                            model_reported = data.get("modelVersion") or data.get("model")
                            p_tok = count("promptTokenCount")
                            c_tok = count("candidatesTokenCount")
                            t_tok = count("thoughtsTokenCount")
                            tot_tok = count("totalTokenCount")
                            eff_model = model_reported or model_name or "unknown"
                            cost_usd = estimate_cost_usd(
                                eff_model, p_tok, c_tok, thoughts_tokens=t_tok, source="live",
                            )
                            lat_ms = round((time.perf_counter() - t_req_start) * 1000, 2)
                            wall_ms = round((time.perf_counter() - t_wall_start) * 1000, 2)
                            tr_id = current_trace_id()
                            llm_span.set_attribute("gen_ai.response.model", model_reported or "unknown")
                            if finish_reason:
                                llm_span.set_attribute("gen_ai.response.finish_reasons", [finish_reason])
                            if p_tok is not None:
                                llm_span.set_attribute("gen_ai.usage.input_tokens", p_tok)
                            if c_tok is not None:
                                llm_span.set_attribute("gen_ai.usage.output_tokens", c_tok)
                            llm_span.set_attribute("assay.llm.source", "live")
                            llm_span.set_attribute("assay.llm.attempts", attempt + 1)
                            llm_span.set_attribute("assay.llm.fallback_used", fallback_used)
                            if cost_usd is not None:
                                llm_span.set_attribute("assay.llm.cost_usd", cost_usd)
                            metrics_registry.record_llm(
                                model_reported or "unknown",
                                "live",
                                prompt_tokens=p_tok or 0,
                                completion_tokens=c_tok or 0,
                                thoughts_tokens=t_tok or 0,
                                cost_usd=cost_usd or 0.0,
                            )
                            record_llm_generation(
                                name="llm.generate",
                                model=model_reported or "unknown",
                                request_id=request_id,
                                trace_id=tr_id,
                                prompt_tokens=p_tok,
                                completion_tokens=c_tok,
                                thoughts_tokens=t_tok,
                                total_tokens=tot_tok,
                                cost_usd=cost_usd,
                                latency_ms=lat_ms,
                                source="live",
                                fallback_used=fallback_used,
                            )
                            return {
                                "text": text, "model_used": model_reported or "unknown",
                                "model": model_reported or "unknown", "requested_model": requested_model,
                                "served_model_verified": bool(model_reported), "fallback_used": fallback_used,
                                "provider": "gemini_api",
                                "tokens": tot_tok, "total_tokens": tot_tok,
                                "prompt_tokens": p_tok,
                                "completion_tokens": c_tok,
                                "thoughts_tokens": t_tok,
                                "cost_usd": cost_usd,
                                "latency_ms": lat_ms,
                                "total_wall_ms": wall_ms,
                                "attempts": attempt + 1, "source": "live", "finish_reason": finish_reason,
                                "request_id": request_id,
                                "trace_id": tr_id,
                            }
                    except (httpx.HTTPError, TimeoutError, OSError) as err:
                        safe_err = redact_credentials(str(err), key=effective_key)
                        if attempt < 2 and switch_to_backup("connection failure or timeout"):
                            log.warning("Gemini model %s transport error (%s): %s", model_name, type(err).__name__, safe_err)
                            continue
                        if attempt == 2:
                            log.warning(
                                "Gemini model %s connection failure after %s attempts (%s): %s",
                                model_name, attempt + 1, type(err).__name__, safe_err,
                            )
                            raise UpstreamProviderError("Upstream Gemini API connection failure", status_code=503) from None
                        log.warning("Gemini model %s transient transport error on attempt %s: %s", model_name, attempt + 1, safe_err)
                    except (UpstreamRateLimitError, UpstreamProviderError, RequestTimeoutError):
                        raise
                    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
                        log.warning(
                            "Gemini model %s returned malformed response payload: %s",
                            model_name, redact_credentials(str(err), key=effective_key),
                        )
                        raise UpstreamProviderError("Provider returned an invalid response") from None
                    finally:
                        if resp is not None:
                            try:
                                resp.close()
                            except Exception:
                                pass
                    backoff = 2 ** (attempt + 1)
                    if has_active_deadline() and remaining_budget(default=30.0) <= backoff:
                        raise RequestTimeoutError("Request deadline exceeded during upstream retry backoff.")
                    time.sleep(backoff)
                raise UpstreamProviderError("Upstream Gemini API unavailable", status_code=503)
            except Exception as exc:
                set_span_error(llm_span, exc)
                record_llm_generation(
                    name="llm.generate",
                    model=model_name,
                    request_id=request_id,
                    trace_id=current_trace_id(),
                    source="live",
                    fallback_used=fallback_used,
                    error=redact_credentials(str(exc), key=effective_key),
                )
                raise

    @staticmethod
    def _retry_after(error) -> int:
        """Honor Retry-After seconds/date or Google's RetryInfo (capped read); never retry 429 here."""
        headers = getattr(error, "headers", None)
        header = headers.get("Retry-After") if headers else None
        if header:
            try:
                return max(1, math.ceil(float(header)))
            except (ValueError, OverflowError):
                try:
                    return max(1, math.ceil((parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()))
                except (ValueError, TypeError, OverflowError):
                    pass
        try:
            if hasattr(error, "content"):
                raw = error.content[:_MAX_RETRY_INFO_BYTES]
            elif hasattr(error, "read"):
                raw = error.read(_MAX_RETRY_INFO_BYTES)
            else:
                raw = b""
            data = json.loads(raw) if raw else {}
            for detail in data.get("error", {}).get("details", []):
                if detail.get("@type", "").endswith("RetryInfo"):
                    return max(1, math.ceil(float(detail["retryDelay"].removesuffix("s"))))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            pass
        return 60

    @staticmethod
    def _fallback_mock_response(prompt: str, notice: Optional[str] = None) -> str:
        from app.core.auth import get_current_target_industry, get_current_target_org

        industry = (get_current_target_industry() or "Enterprise AI & GPU Cloud").strip()
        target_org = (get_current_target_org() or "Your organization").strip()
        strategy_title = industry if industry.lower().startswith("enterprise") else f"Enterprise {industry}"
        data = {
            "selected_option": f"{strategy_title} Strategy",
            "statement": f"For {target_org}, start with the intended audience and the outcome they need to see.",
            "rationale": "Use public competitor positioning to frame the comparison and collect proof for any claims about your own offering.",
            "risks": "Validate comparisons and claims with current sources before using them externally.",
            "confidence": "Low",
            "evidence_ids": [],
            "notice": notice or _MOCK_NOTICE,
        }
        return json.dumps(data, indent=2)
