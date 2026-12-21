"""Unified LangFuse v4 & LangSmith Observability / Tracing Service."""

from __future__ import annotations

import atexit
import logging
import re
import threading
from typing import Any, Dict, List, Optional

from app.core.config import settings

log = logging.getLogger(__name__)

_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_CLIENT_LOCK = threading.RLock()
_LANGFUSE_CLIENT: Optional[Any] = None
_LANGFUSE_CLIENT_KEY: Optional[tuple[str, str, str]] = None
_LANGSMITH_CLIENT: Optional[Any] = None
_LANGSMITH_CLIENT_KEY: Optional[tuple[str, str]] = None


def _is_valid_trace_id(trace_id: Optional[str]) -> bool:
    return isinstance(trace_id, str) and bool(_TRACE_ID_RE.fullmatch(trace_id))


def _shutdown_langfuse_obj(client: Any) -> None:
    if client is None:
        return
    try:
        if hasattr(client, "shutdown"):
            client.shutdown()
        elif hasattr(client, "flush"):
            client.flush()
    except Exception:
        pass


def _clear_langfuse_resource_manager(pub_key: Optional[str]) -> None:
    if not pub_key:
        return
    try:
        from langfuse._client.resource_manager import LangfuseResourceManager

        with LangfuseResourceManager._lock:
            inst = LangfuseResourceManager._instances.pop(pub_key, None)
            if inst is not None and hasattr(inst, "shutdown"):
                try:
                    inst.shutdown()
                except Exception:
                    pass
    except Exception:
        pass


def _redact(text: Any) -> str:
    from app.services.llm_service import redact_credentials

    return redact_credentials(text)


def _get_langfuse_client() -> Optional[Any]:
    """Initialize LangFuse v4 client strictly from settings (never silently reading wrong env vars)."""
    global _LANGFUSE_CLIENT, _LANGFUSE_CLIENT_KEY
    pub = (settings.LANGFUSE_PUBLIC_KEY or "").strip()
    sec = (settings.LANGFUSE_SECRET_KEY or "").strip()
    host = (settings.LANGFUSE_HOST or "https://cloud.langfuse.com").strip()
    if not (pub and sec):
        return None
    cache_key = (pub, sec, host)
    with _CLIENT_LOCK:
        if _LANGFUSE_CLIENT is not None and _LANGFUSE_CLIENT_KEY == cache_key:
            return _LANGFUSE_CLIENT
        if _LANGFUSE_CLIENT is not None:
            old_pub = _LANGFUSE_CLIENT_KEY[0] if _LANGFUSE_CLIENT_KEY else None
            _shutdown_langfuse_obj(_LANGFUSE_CLIENT)
            _clear_langfuse_resource_manager(old_pub)
        try:
            from langfuse import Langfuse

            _LANGFUSE_CLIENT = Langfuse(public_key=pub, secret_key=sec, host=host)
            _LANGFUSE_CLIENT_KEY = cache_key
            log.info("LangFuse v4 client initialized")
            return _LANGFUSE_CLIENT
        except Exception as exc:
            log.warning("LangFuse client init failed (%s): %s", type(exc).__name__, _redact(exc))
            return None


def reset_langfuse_client() -> None:
    global _LANGFUSE_CLIENT, _LANGFUSE_CLIENT_KEY
    with _CLIENT_LOCK:
        old_client = _LANGFUSE_CLIENT
        old_pub = _LANGFUSE_CLIENT_KEY[0] if _LANGFUSE_CLIENT_KEY else None
        _LANGFUSE_CLIENT = None
        _LANGFUSE_CLIENT_KEY = None
    _shutdown_langfuse_obj(old_client)
    _clear_langfuse_resource_manager(old_pub)


def reset_langsmith_client() -> None:
    global _LANGSMITH_CLIENT, _LANGSMITH_CLIENT_KEY
    with _CLIENT_LOCK:
        old_client = _LANGSMITH_CLIENT
        _LANGSMITH_CLIENT = None
        _LANGSMITH_CLIENT_KEY = None
    if old_client is not None and hasattr(old_client, "close"):
        try:
            old_client.close()
        except Exception:
            pass


def _shutdown_all_tracers() -> None:
    reset_langfuse_client()
    reset_langsmith_client()


atexit.register(_shutdown_all_tracers)


def get_langfuse_callback(*, trace_id: Optional[str] = None) -> Optional[Any]:
    """Return a LangFuse v4 CallbackHandler using settings-backed credentials, or None when disabled."""
    pub = (settings.LANGFUSE_PUBLIC_KEY or "").strip()
    sec = (settings.LANGFUSE_SECRET_KEY or "").strip()
    if not (pub and sec):
        return None
    client = _get_langfuse_client()
    if client is None:
        return None
    try:
        from langfuse.langchain import CallbackHandler

        trace_ctx = {"trace_id": trace_id} if _is_valid_trace_id(trace_id) else None
        if trace_ctx is not None:
            handler = CallbackHandler(public_key=pub, trace_context=trace_ctx)
        else:
            handler = CallbackHandler(public_key=pub)
        return handler
    except Exception as exc:
        log.warning("LangFuse CallbackHandler init failed (%s): %s", type(exc).__name__, _redact(exc))
        return None


def _get_langsmith_client() -> Optional[Any]:
    global _LANGSMITH_CLIENT, _LANGSMITH_CLIENT_KEY
    endpoint = (settings.LANGSMITH_ENDPOINT or "https://api.smith.langchain.com").strip()
    api_key = (settings.LANGSMITH_API_KEY or "").strip()
    if not api_key:
        return None
    cache_key = (endpoint, api_key)
    with _CLIENT_LOCK:
        if _LANGSMITH_CLIENT is not None and _LANGSMITH_CLIENT_KEY == cache_key:
            return _LANGSMITH_CLIENT
        if _LANGSMITH_CLIENT is not None and hasattr(_LANGSMITH_CLIENT, "close"):
            try:
                _LANGSMITH_CLIENT.close()
            except Exception:
                pass
        from langsmith import Client

        _LANGSMITH_CLIENT = Client(api_url=endpoint, api_key=api_key)
        _LANGSMITH_CLIENT_KEY = cache_key
        return _LANGSMITH_CLIENT


def get_langsmith_callback(*, graph_name: Optional[str] = None) -> Optional[Any]:
    """Return a LangSmith LangChainTracer sharing a cached Client when enabled via settings."""
    if not settings.LANGSMITH_TRACING:
        return None
    if not (settings.LANGSMITH_API_KEY or "").strip():
        return None
    try:
        from langchain_core.tracers.langchain import LangChainTracer

        client = _get_langsmith_client()
        if client is None:
            return None
        project = (settings.LANGSMITH_PROJECT or "marketing-os").strip()
        if graph_name:
            return LangChainTracer(project_name=project, client=client, tags=[graph_name])
        return LangChainTracer(project_name=project, client=client)
    except Exception as exc:
        log.warning("LangSmith tracer init failed (%s): %s", type(exc).__name__, _redact(exc))
        return None


def build_tracing_callbacks(
    *,
    request_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    graph_name: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> List[Any]:
    """Build unified LangGraph tracing callbacks (LangFuse v4 + LangSmith) without failing requests."""
    callbacks: List[Any] = []
    lf = get_langfuse_callback(trace_id=trace_id)
    if lf is not None:
        callbacks.append(lf)
    ls = get_langsmith_callback(graph_name=graph_name)
    if ls is not None:
        callbacks.append(ls)
    return callbacks


def record_llm_generation(
    *,
    name: str = "llm.generate",
    model: str = "unknown",
    request_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    thoughts_tokens: Optional[int] = None,
    total_tokens: Optional[int] = None,
    cost_usd: Optional[float] = None,
    latency_ms: Optional[float] = None,
    source: str = "unknown",
    fallback_used: bool = False,
    error: Optional[str] = None,
) -> bool:
    """Record an inner LLM generation event in LangFuse v4 when configured; never raises."""
    client = _get_langfuse_client()
    if client is None:
        return False
    try:
        usage_details: Dict[str, int] = {}
        if prompt_tokens is not None:
            usage_details["input"] = int(prompt_tokens)
        if completion_tokens is not None:
            usage_details["output"] = int(completion_tokens)
        if thoughts_tokens:
            usage_details["reasoning"] = int(thoughts_tokens)
        if total_tokens is not None:
            usage_details["total"] = int(total_tokens)

        metadata = {
            "request_id": request_id,
            "trace_id": trace_id,
            "source": source,
            "fallback_used": bool(fallback_used),
            "latency_ms": latency_ms,
            "cost_usd": cost_usd,
            "error": _redact(error)[:300] if error else None,
        }
        trace_ctx = {"trace_id": trace_id} if _is_valid_trace_id(trace_id) else None
        if hasattr(client, "start_as_current_observation"):
            kwargs: Dict[str, Any] = {
                "as_type": "generation",
                "name": name,
                "model": model,
                "metadata": metadata,
            }
            if trace_ctx is not None:
                kwargs["trace_context"] = trace_ctx
            with client.start_as_current_observation(**kwargs) as obs:
                if hasattr(obs, "update"):
                    obs.update(
                        usage_details=usage_details or None,
                        level="ERROR" if error else "DEFAULT",
                        status_message=_redact(error)[:300] if error else None,
                    )
            return True
        if hasattr(client, "create_event"):
            client.create_event(name=name, metadata={**metadata, "model": model, "usage": usage_details})
            return True
    except Exception as exc:
        log.warning("LangFuse generation record failed (%s): %s", type(exc).__name__, _redact(exc))
    return False
