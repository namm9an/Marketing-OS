"""OpenTelemetry tracing setup, safe redaction helpers, and cross-thread context propagation.

Layer rule: may only import stdlib, opentelemetry.*, and app.core.config.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import threading
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from opentelemetry import context as otel_context
from opentelemetry import propagate as otel_propagate
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from app.core.config import settings

log = logging.getLogger(__name__)

_INIT_LOCK = threading.RLock()
_INITIALIZED = False
_PROVIDER: Optional[TracerProvider] = None
_PROPAGATOR = TraceContextTextMapPropagator()
_SHUTDOWN_REGISTERED = False

_SQL_VERB_ALLOWLIST = frozenset({
    "SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "BEGIN", "COMMIT", "ROLLBACK",
    "SAVEPOINT", "RELEASE", "CREATE", "ALTER", "DROP", "TRUNCATE", "SET", "SHOW",
    "PRAGMA", "EXPLAIN", "VACUUM", "ANALYZE", "REINDEX", "GRANT", "REVOKE", "COPY",
})


def _redact(text: Any) -> str:
    from app.services.llm_service import redact_credentials

    return redact_credentials(text)


def sanitize_url_for_span(url: str) -> str:
    """Strip query strings, fragments, path params, and userinfo and redact secrets before attaching to spans."""
    if not url:
        return ""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parts.port:
            host = f"{host}:{parts.port}"
        clean_path = "/".join(seg.split(";", 1)[0] for seg in parts.path.split("/"))
        return _redact(urlunsplit((parts.scheme, host, clean_path, "", "")))
    except Exception:
        return ""


def _parse_otlp_headers(raw: str) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k = k.strip()
        if k:
            headers[k] = v.strip()
    return headers


def init_otel(
    *,
    force: bool = False,
    extra_span_processor: Optional[SpanProcessor] = None,
) -> Optional[TracerProvider]:
    """Initialize OpenTelemetry TracerProvider idempotently.

    Attaches an OTLP HTTP exporter ONLY when OTEL_EXPORTER_OTLP_ENDPOINT is explicitly configured.
    """
    global _INITIALIZED, _PROVIDER
    if not settings.OTEL_ENABLED and extra_span_processor is None:
        return None
    with _INIT_LOCK:
        if not _INITIALIZED or force or _PROVIDER is None:
            resource = Resource.create({
                "service.name": settings.OTEL_SERVICE_NAME or "assay-api",
                "deployment.environment": settings.ENVIRONMENT or "development",
            })
            provider = TracerProvider(resource=resource)
            endpoint = (settings.OTEL_EXPORTER_OTLP_ENDPOINT or "").strip()
            if endpoint:
                try:
                    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                    headers = _parse_otlp_headers(settings.OTEL_EXPORTER_OTLP_HEADERS)
                    exporter = OTLPSpanExporter(
                        endpoint=endpoint,
                        headers=headers or None,
                        timeout=3,
                    )
                    provider.add_span_processor(
                        BatchSpanProcessor(
                            exporter,
                            schedule_delay_millis=1000,
                            export_timeout_millis=3000,
                        )
                    )
                except Exception as exc:
                    log.warning("OTLP exporter init failed (%s): %s", type(exc).__name__, _redact(exc))
            otel_propagate.set_global_textmap(_PROPAGATOR)
            try:
                otel_trace.set_tracer_provider(provider)
            except Exception:
                # OTel disallows replacing the global provider once set in the same process.
                current = otel_trace.get_tracer_provider()
                if isinstance(current, TracerProvider):
                    provider = current
            _PROVIDER = provider
            _INITIALIZED = True
            global _SHUTDOWN_REGISTERED
            if not _SHUTDOWN_REGISTERED:
                atexit.register(_shutdown_otel)
                _SHUTDOWN_REGISTERED = True
        if extra_span_processor is not None and _PROVIDER is not None:
            _PROVIDER.add_span_processor(extra_span_processor)
        return _PROVIDER


def _shutdown_otel() -> None:
    provider = _PROVIDER
    if provider is not None:
        try:
            provider.shutdown()
        except Exception:
            pass


def get_tracer(name: str = "assay") -> otel_trace.Tracer:
    if not _INITIALIZED:
        init_otel()
    return otel_trace.get_tracer(name)


def current_trace_id() -> Optional[str]:
    span = otel_trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        return f"{ctx.trace_id:032x}"
    return None


def current_span_id() -> Optional[str]:
    span = otel_trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        return f"{ctx.span_id:016x}"
    return None


def capture_context() -> otel_context.Context:
    """Capture the current OTel Context for explicit cross-thread propagation via RunnableConfig."""
    return otel_context.get_current()


def extract_trace_context(headers: Mapping[str, Any]) -> otel_context.Context:
    """Extract W3C traceparent/tracestate safely; malformed headers fall back to a fresh context."""
    carrier: Dict[str, str] = {}
    for k in ("traceparent", "tracestate", "Traceparent", "Tracestate"):
        val = headers.get(k)
        if isinstance(val, str) and val.strip():
            carrier[k.lower()] = val.strip()
    if not carrier:
        return otel_context.Context()
    try:
        ctx = _PROPAGATOR.extract(carrier=carrier, context=otel_context.Context())
        span_ctx = otel_trace.get_current_span(ctx).get_span_context()
        if span_ctx is not None and span_ctx.is_valid:
            return ctx
    except Exception:
        pass
    return otel_context.Context()


def inject_trace_headers(headers: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Inject active W3C traceparent (dropping untrusted tracestate) into outbound HTTP headers."""
    out = {k: v for k, v in (headers or {}).items() if k.lower() != "tracestate"}
    try:
        tmp: Dict[str, str] = {}
        _PROPAGATOR.inject(tmp)
        if "traceparent" in tmp:
            out["traceparent"] = tmp["traceparent"]
    except Exception:
        pass
    return out


def set_span_error(span: Any, exc: BaseException) -> None:
    """Record a redacted error description and status without leaking raw secret-bearing messages."""
    if span is None:
        return
    try:
        safe_desc = f"{type(exc).__name__}: {_redact(str(exc))[:300]}"
        span.set_status(Status(StatusCode.ERROR, safe_desc))
        span.set_attribute("error.type", type(exc).__name__)
    except Exception:
        pass


def _safe_attrs(attributes: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    safe: Dict[str, Any] = {}
    for k, v in (attributes or {}).items():
        if v is None:
            continue
        if isinstance(v, (bool, int, float)):
            safe[str(k)] = v
        elif isinstance(v, str):
            safe[str(k)] = _redact(v)[:256]
        else:
            safe[str(k)] = _redact(str(v))[:256]
    return safe


def extract_sql_verb(sql: str) -> str:
    """Extract only an allowlisted ASCII SQL command keyword so literal values/secrets never enter spans."""
    text = (sql or "").lstrip()
    if not text:
        return "UNKNOWN"
    word = text.split(None, 1)[0].rstrip(";").upper()
    return word if word in _SQL_VERB_ALLOWLIST else "SQL"


@contextlib.contextmanager
def otel_context_scope(
    config: Optional[Mapping[str, Any]] = None,
    *,
    parent_context: Optional[otel_context.Context] = None,
    span_name: Optional[str] = None,
    kind: SpanKind = SpanKind.INTERNAL,
    attributes: Optional[Mapping[str, Any]] = None,
) -> Iterator[Any]:
    """Attach a parent OTel context inside worker threads, optionally open a child span, and always detach."""
    ctx = parent_context
    if ctx is None and isinstance(config, Mapping):
        configurable = config.get("configurable")
        if isinstance(configurable, Mapping):
            ctx = configurable.get("otel_context")
    token = None
    if ctx is not None:
        token = otel_context.attach(ctx)
    try:
        if span_name:
            tracer = get_tracer("assay.graph")
            with tracer.start_as_current_span(
                span_name,
                kind=kind,
                attributes=_safe_attrs(attributes),
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                try:
                    yield span
                except Exception as exc:
                    # LangGraph HITL interrupts pause execution intentionally; do not flag them as errors.
                    if type(exc).__name__ != "GraphInterrupt":
                        set_span_error(span, exc)
                    raise
        else:
            yield otel_trace.get_current_span()
    finally:
        if token is not None:
            otel_context.detach(token)


@contextlib.contextmanager
def start_db_span(dialect: str, sql: str) -> Iterator[Any]:
    """Emit a safe DB client span carrying only dialect and SQL verb (never raw SQL literals)."""
    verb = extract_sql_verb(sql)
    tracer = get_tracer("assay.db")
    with tracer.start_as_current_span(
        f"{dialect} {verb}",
        kind=SpanKind.CLIENT,
        attributes={"db.system": dialect, "db.operation.name": verb},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            sqlstate = getattr(exc, "sqlstate", None)
            desc = f"{type(exc).__name__} ({sqlstate})" if sqlstate else type(exc).__name__
            span.set_status(Status(StatusCode.ERROR, desc))
            span.set_attribute("error.type", type(exc).__name__)
            if sqlstate:
                span.set_attribute("db.response.status_code", str(sqlstate)[:16])
            raise


@contextlib.contextmanager
def start_redis_span(operation: str) -> Iterator[Any]:
    """Emit a safe Redis client span carrying only the command verb (never keys/passwords)."""
    op = (operation or "COMMAND").upper()[:16]
    tracer = get_tracer("assay.redis")
    with tracer.start_as_current_span(
        f"redis {op}",
        kind=SpanKind.CLIENT,
        attributes={"db.system": "redis", "db.operation.name": op},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            span.set_attribute("error.type", type(exc).__name__)
            raise


def start_llm_span(model: str, *, provider: str = "google_gemini") -> Tuple[Any, Any]:
    """Open a gen_ai.* client span returning (context_manager, None) helper via contextmanager."""
    tracer = get_tracer("assay.llm")
    return tracer.start_as_current_span(
        f"gen_ai.chat {model}",
        kind=SpanKind.CLIENT,
        attributes={
            "gen_ai.system": provider,
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": str(model or "unknown"),
        },
        record_exception=False,
        set_status_on_exception=False,
    ), None
