"""Structured JSON logging with correlation ContextVars and mandatory secret redaction.

Layer rule: may only import stdlib and app.core.config (redaction imported lazily).
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import sys
import traceback
from contextvars import ContextVar
from typing import Any, Dict, Iterator, Optional

from app.core.config import settings

_LOG_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("assay_log_context", default=None)

_STANDARD_RECORD_ATTRS = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime", "event", "fields",
})


def _redact_text(text: Any) -> str:
    """Lazily invoke central redact_credentials to avoid top-level import cycles."""
    from app.services.llm_service import redact_credentials

    return redact_credentials(text)


def _redact_obj(value: Any, _depth: int = 0) -> Any:
    if _depth > 4:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, bytes):
        return _redact_text(value)
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {_redact_text(str(k)): _redact_obj(v, _depth + 1) for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple, set)):
        return [_redact_obj(item, _depth + 1) for item in list(value)[:50]]
    return _redact_text(repr(value))


def get_log_context() -> Dict[str, Any]:
    return dict(_LOG_CONTEXT.get() or {})


def bind_log_context(**fields: Any) -> None:
    current = dict(_LOG_CONTEXT.get() or {})
    for key, val in fields.items():
        if val is not None:
            current[key] = val
    _LOG_CONTEXT.set(current)


def clear_log_context() -> None:
    _LOG_CONTEXT.set({})


@contextlib.contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    prev = _LOG_CONTEXT.get()
    merged = dict(prev or {})
    for key, val in fields.items():
        if val is not None:
            merged[key] = val
    token = _LOG_CONTEXT.set(merged)
    try:
        yield
    finally:
        _LOG_CONTEXT.reset(token)


def _active_trace_ids() -> tuple[Optional[str], Optional[str]]:
    try:
        from opentelemetry import trace as otel_trace

        span = otel_trace.get_current_span()
        ctx = span.get_span_context() if span is not None else None
        if ctx is not None and ctx.is_valid:
            return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    except Exception:
        pass
    return None, None


class RedactingJsonFormatter(logging.Formatter):
    """Single-line JSON log formatter enforcing secret redaction across messages, fields, and tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        ctx = _LOG_CONTEXT.get() or {}
        live_trace, live_span = _active_trace_ids()

        ts = datetime.datetime.fromtimestamp(record.created, tz=datetime.timezone.utc).isoformat()
        raw_msg = record.getMessage()
        safe_msg = _redact_text(raw_msg)
        event = getattr(record, "event", None) or record.name

        payload: Dict[str, Any] = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "event": _redact_text(str(event)),
            "message": safe_msg,
            "request_id": ctx.get("request_id"),
            "trace_id": live_trace or ctx.get("trace_id"),
            "span_id": live_span or ctx.get("span_id"),
            "tenant_id": ctx.get("tenant_id"),
            "user_id": ctx.get("user_id"),
            "agent": ctx.get("agent"),
        }

        extra_fields: Dict[str, Any] = {}
        explicit_fields = getattr(record, "fields", None)
        if isinstance(explicit_fields, dict):
            for k, v in explicit_fields.items():
                extra_fields[_redact_text(str(k))] = _redact_obj(v)
        for key, val in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
                extra_fields[_redact_text(str(key))] = _redact_obj(val)
        if extra_fields:
            payload["fields"] = extra_fields

        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc_val, exc_tb = record.exc_info
            tb_text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            payload["exc_type"] = exc_type.__name__
            # Redact full strings BEFORE slicing so secrets straddling cutoffs never leak prefixes.
            payload["exc_message"] = _redact_text(str(exc_val))[:500]
            payload["traceback"] = _redact_text(tb_text)[:4000]

        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging(level: Optional[str] = None, stream: Any = None, *, force: bool = False) -> None:
    """Attach the structured JSON stdout handler idempotently without removing test caplog handlers."""
    root = logging.getLogger()
    eff_level = (level or settings.LOG_LEVEL or "INFO").strip().upper()
    root.setLevel(getattr(logging, eff_level, logging.INFO))

    existing = [h for h in root.handlers if getattr(h, "_assay_json_handler", False)]
    if existing and not force:
        for h in existing:
            if stream is not None:
                h.setStream(stream)
            h.setLevel(getattr(logging, eff_level, logging.INFO))
        return

    for h in existing:
        root.removeHandler(h)

    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setLevel(getattr(logging, eff_level, logging.INFO))
    handler.setFormatter(RedactingJsonFormatter())
    handler._assay_json_handler = True  # type: ignore[attr-defined]
    root.addHandler(handler)


def audit_log(event: str, *, level: int = logging.INFO, **fields: Any) -> None:
    """Emit a structured JSON security/operational audit record via the assay.audit logger."""
    logger = logging.getLogger("assay.audit")
    logger.log(level, event, extra={"event": event, "fields": fields})
