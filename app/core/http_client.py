"""
Thread-Safe Pooled Outbound HTTP Client (httpx) with Deadline Clamping.
"""

import atexit
import threading
from typing import Any, Dict, Optional

import httpx

from opentelemetry.trace import SpanKind

from app.core.deadlines import ensure_budget, has_active_deadline
from app.core.exceptions import UpstreamProviderError
from app.core.otel import get_tracer, inject_trace_headers, sanitize_url_for_span, set_span_error

MAX_UPSTREAM_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB cap on upstream provider JSON responses

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: Optional[httpx.Client] = None


def get_http_client() -> httpx.Client:
    """Return the process-wide pooled httpx.Client singleton (safe across Gunicorn gthread workers)."""
    global _SHARED_CLIENT
    if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
        return _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = httpx.Client(
                limits=httpx.Limits(
                    max_keepalive_connections=20,
                    max_connections=64,
                    keepalive_expiry=30.0,
                ),
                timeout=httpx.Timeout(30.0, connect=5.0),
                follow_redirects=False,
            )
        return _SHARED_CLIENT


def close_http_client() -> None:
    """Close the shared connection pool on process shutdown."""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT.close()
        _SHARED_CLIENT = None


atexit.register(close_http_client)


def post_json(
    url: str,
    payload: Dict[str, Any],
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
    client: Optional[httpx.Client] = None,
    max_bytes: int = MAX_UPSTREAM_RESPONSE_BYTES,
) -> httpx.Response:
    """POST JSON via the pooled httpx client while respecting active deadlines and response size caps."""
    effective_timeout = float(timeout)
    if has_active_deadline():
        rem = ensure_budget(min_seconds=0.05, default=effective_timeout)
        effective_timeout = min(effective_timeout, rem)
    http = client or get_http_client()
    outbound_headers = inject_trace_headers(headers)
    safe_url = sanitize_url_for_span(url)
    tracer = get_tracer("assay.http")
    with tracer.start_as_current_span(
        "HTTP POST",
        kind=SpanKind.CLIENT,
        attributes={
            "http.request.method": "POST",
            "url.full": safe_url,
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            resp = http.post(
                url,
                json=payload,
                headers=outbound_headers,
                timeout=httpx.Timeout(effective_timeout, connect=min(5.0, effective_timeout)),
            )
            span.set_attribute("http.response.status_code", int(resp.status_code))
        except Exception as exc:
            set_span_error(span, exc)
            raise
    if max_bytes and len(resp.content) > max_bytes:
        resp.close()
        raise UpstreamProviderError("Upstream response exceeded maximum allowed size", status_code=502)
    return resp
