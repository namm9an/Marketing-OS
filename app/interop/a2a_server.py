"""A2A Protocol server: AgentCard builder, durable task store, JSON-RPC 2.0 handler.

Implements A2A v0.2.5 over POST /a2a without importing app.main:
  - `build_agent_card(base_url)` for GET /.well-known/agent.json (+ agent-card.json alias)
  - Durable tenant-scoped `a2a_tasks` persistence (SQLite + PostgreSQL JSONB)
  - JSON-RPC 2.0 methods: `tasks/send`, `tasks/sendSubscribe` (SSE), `tasks/get`, `tasks/cancel`
  - LangGraph `interrupt()` <-> `input-required` checkpoint resume with maker-checker enforcement
  - Absorbing terminal states (`completed`, `canceled`, `failed`) enforced atomically in SQL
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from pydantic import ValidationError

from app.agents.base import AGENT_REGISTRY
from app.core.config import settings
from app.core.deadlines import request_deadline
from app.core.exceptions import (
    AppException,
    MakerCheckerError,
    PersistenceError,
    UpstreamRateLimitError,
)
from app.core.primitives import new_id, now_iso
from app.core.rate_limiter import rate_limiter
from app.core.security import (
    MAX_PAYLOAD_BYTES,
    PayloadTooLargeError,
    PromptInjectionError,
    validate_prompt,
)
from app.core.social_schemas import ContentResumeRequestSchema, ContentStudioRequestSchema
from app.db.backend import (
    DB_ERRORS,
    DB_INTEGRITY_ERRORS,
    conn_dialect,
    get_pg_connection,
    is_postgres,
    iso_str,
    safe_json_loads,
)
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback
from app.graph.social_content import (
    QUALITY_BUDGETS,
    get_thread_status,
    resume_social_content,
    run_social_content,
    stream_social_content,
)
from app.graph.workflow import swarm_engine
from app.services.llm_service import (
    current_quota_reservation,
    quota_reservation_scope,
    redact_credentials,
)

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "0.2.5"
MAX_JSON_DEPTH = 20
MAX_PARTS = 32
MAX_HISTORY_ENTRIES = 50
MAX_METADATA_BYTES = 8192

VALID_STATES = frozenset(
    {"submitted", "working", "input-required", "completed", "canceled", "failed"}
)
TERMINAL_STATES = frozenset({"completed", "canceled", "failed"})

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32000
JSONRPC_TASK_NOT_FOUND = -32001
JSONRPC_TASK_NOT_CANCELABLE = -32002
JSONRPC_FORBIDDEN = -32003
JSONRPC_RATE_LIMITED = -32029

_ALLOWED_METHODS = frozenset({
    "tasks/send",
    "tasks/sendSubscribe",
    "tasks/get",
    "tasks/cancel",
    "message/send",
    "message/stream",
})
_METHOD_ALIASES: Dict[str, str] = {
    "message/send": "tasks/send",
    "message/stream": "tasks/sendSubscribe",
}
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "token",
        "access_token",
        "secret",
        "password",
        "cookie",
        "x-api-key",
        "x-goog-api-key",
    }
)
_CONTENT_STUDIO_KEYS = (
    "content_type",
    "hitl_mode",
    "audience_persona",
    "custom_persona",
    "quality_mode",
    "voice_rules",
    "inline_briefs",
    "include_cross_agent_lenses",
    "standing_rules",
    "save_standing_rules",
)
_SKILL_ORDER = ("branding", "pr", "social", "product_marketing", "events")
_SKILL_METADATA: Dict[str, Dict[str, Any]] = {
    "branding": {
        "name": "Branding & Positioning",
        "description": "Develops evidence-grounded positioning archetypes, differentiation messaging, and brand briefs.",
        "tags": ["branding", "positioning", "strategy", "grounded"],
    },
    "pr": {
        "name": "PR & Competitive Intelligence",
        "description": "Synthesizes competitor announcements and market discourse into counter-narratives and media briefs.",
        "tags": ["pr", "competitive-intelligence", "media", "counter-narrative"],
    },
    "social": {
        "name": "Social & Content Studio",
        "description": "Produces audience-adaptive social posts, threads, emails, and technical/promotional blogs with grounding verification and optional HITL review.",
        "tags": ["social", "content-studio", "linkedin", "x-thread", "blog", "email"],
    },
    "product_marketing": {
        "name": "Product Marketing (PMM)",
        "description": "Creates product messaging, competitive battlecards, pricing narratives, and go-to-market plans.",
        "tags": ["pmm", "battlecards", "gtm", "pricing"],
    },
    "events": {
        "name": "Events & Field Marketing",
        "description": "Designs developer activations, keynote concepts, executive roundtables, and field event plans.",
        "tags": ["events", "field-marketing", "keynotes", "developer-relations"],
    },
}


# --- AgentCard Discovery -----------------------------------------------------------


def build_agent_card(base_url: str) -> Dict[str, Any]:
    """Return static A2A AgentCard metadata (zero tenant names, secrets, or DB paths)."""
    root = (base_url or "").strip().rstrip("/")
    skills: List[Dict[str, Any]] = []
    for skill_id in _SKILL_ORDER:
        if skill_id not in AGENT_REGISTRY:
            continue
        meta = _SKILL_METADATA[skill_id]
        skills.append(
            {
                "id": skill_id,
                "name": meta["name"],
                "description": meta["description"],
                "tags": list(meta["tags"]),
                "inputModes": ["text/plain", "application/json"],
                "outputModes": ["application/json", "text/plain"],
            }
        )
    return {
        "name": "Assay Marketing Strategy OS",
        "description": "Multi-agent competitive intelligence and evidence-grounded marketing strategy platform.",
        "url": f"{root}/a2a" if root else "/a2a",
        "version": settings.VERSION,
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "authentication": {
            "schemes": ["Bearer", "ApiKey"],
        },
        "securitySchemes": {
            "BearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT or Scoped API Key",
            },
            "ApiKeyAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "X-API-Key",
            },
        },
        "security": [
            {"BearerAuth": []},
            {"ApiKeyAuth": []},
        ],
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": skills,
    }


# --- Serialization & Validation Helpers --------------------------------------------


def _sanitize_value(value: Any, *, drop_sensitive_keys: bool = False) -> Any:
    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, list):
        return [_sanitize_value(item, drop_sensitive_keys=drop_sensitive_keys) for item in value]
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if drop_sensitive_keys and key_str.strip().lower() in _SENSITIVE_KEYS:
                continue
            out[key_str] = _sanitize_value(v, drop_sensitive_keys=drop_sensitive_keys)
        return out
    return value


def _sanitize_metadata(raw_meta: Any) -> Dict[str, Any]:
    if not isinstance(raw_meta, dict):
        return {}
    cleaned = {
        k: v
        for k, v in _sanitize_value(raw_meta, drop_sensitive_keys=True).items()
        if not str(k).startswith("_creator_owner_")
    }
    if len(json.dumps(cleaned, ensure_ascii=False)) <= MAX_METADATA_BYTES:
        return cleaned
    compact: Dict[str, Any] = {}
    for key in ("skill", "agent_type", "mode", "content_type", "audience_persona", "quality_mode", "hitl_mode"):
        if key in cleaned:
            compact[key] = cleaned[key]
    return compact


def _make_message(role: str, text: str = "", data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    parts: List[Dict[str, Any]] = []
    if text:
        parts.append({"kind": "text", "text": redact_credentials(text)})
    if data is not None:
        parts.append({"kind": "data", "data": _sanitize_value(data)})
    return {"messageId": new_id(), "kind": "message", "role": role, "parts": parts}


def _make_history_entry(state: str, message: Optional[Dict[str, Any]], timestamp: str) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"state": state, "timestamp": timestamp}
    if message is not None:
        entry["role"] = message.get("role", "agent")
        entry["parts"] = message.get("parts", [])
    return entry


def _append_history(history: List[Dict[str, Any]], entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    updated = [*history, entry]
    if len(updated) > MAX_HISTORY_ENTRIES:
        return [updated[0], *updated[-(MAX_HISTORY_ENTRIES - 1) :]]
    return updated


def _to_a2a_task_payload(record: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an internal `a2a_tasks` DB record into the A2A v0.2.5 wire format."""
    status: Dict[str, Any] = {
        "state": record["state"],
        "timestamp": record["updated_at"],
    }
    if record.get("status_message") is not None:
        status["message"] = record["status_message"]
    metadata = {
        k: v
        for k, v in (record.get("metadata") or {}).items()
        if not str(k).startswith("_creator_owner_")
    }
    metadata["skill"] = record["skill_id"]
    if record.get("decision_id"):
        metadata["decision_id"] = record["decision_id"]
    if record.get("checkpoint_thread_id"):
        metadata["checkpoint_thread_id"] = record["checkpoint_thread_id"]
    return {
        "id": record["id"],
        "contextId": record["context_id"],
        "kind": "task",
        "status": status,
        "artifacts": list(record.get("artifacts") or []),
        "history": list(record.get("history") or []),
        "metadata": metadata,
    }


def _rpc_result(
    rpc_id: Any,
    result: Any,
    status: int = 200,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], int, Dict[str, str], str]:
    return (
        {"jsonrpc": "2.0", "id": rpc_id, "result": result},
        status,
        dict(headers or {}),
        "application/json",
    )


def _rpc_error(
    rpc_id: Any,
    code: int,
    message: str,
    status: int,
    *,
    data: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], int, Dict[str, str], str]:
    err: Dict[str, Any] = {"code": code, "message": redact_credentials(message)}
    if data is not None:
        err["data"] = _sanitize_value(data)
    return (
        {"jsonrpc": "2.0", "id": rpc_id, "error": err},
        status,
        dict(headers or {}),
        "application/json",
    )


def _sse_frame(rpc_id: Any, result: Dict[str, Any]) -> str:
    payload = {"jsonrpc": "2.0", "id": rpc_id, "result": result}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _status_update_event(
    task_id: str,
    context_id: str,
    state: str,
    *,
    final: bool,
    message: Optional[Dict[str, Any]] = None,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    status_obj: Dict[str, Any] = {
        "state": state,
        "timestamp": timestamp or now_iso(),
    }
    if message is not None:
        status_obj["message"] = message
    return {
        "kind": "status-update",
        "taskId": task_id,
        "contextId": context_id,
        "status": status_obj,
        "final": bool(final),
    }


def _artifact_update_event(task_id: str, context_id: str, artifact: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "kind": "artifact-update",
        "taskId": task_id,
        "contextId": context_id,
        "artifact": artifact,
    }


def _check_json_depth(text: str, max_depth: int = MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting depth exceeds maximum of {max_depth}")
        elif ch in "}]":
            depth -= 1
            if depth < 0:
                raise ValueError("Malformed JSON brackets")


def _has_unpaired_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _reject_surrogates(root: Any) -> None:
    stack: List[Any] = [root]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if _has_unpaired_surrogate(current):
                raise ValueError("Unpaired UTF-16 surrogate in JSON string")
        elif isinstance(current, dict):
            for key, val in current.items():
                if isinstance(key, str) and _has_unpaired_surrogate(key):
                    raise ValueError("Unpaired UTF-16 surrogate in JSON key")
                stack.append(val)
        elif isinstance(current, list):
            stack.extend(current)


def _format_validation_error(exc: ValidationError) -> str:
    parts: List[str] = []
    for err in exc.errors()[:8]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "payload"
        etype = str(err.get("type", "invalid"))
        parts.append(f"{loc} ({etype})")
    return ", ".join(parts) if parts else "validation failed"


def _safe_release_reservation(res_id: Optional[str]) -> None:
    if res_id:
        try:
            rate_limiter.release_reservation(res_id)
        except Exception as exc:
            log.warning("A2A failed to release quota reservation %s: %s", res_id, type(exc).__name__)
    try:
        from flask import g, has_request_context

        if has_request_context():
            g.quota_reservation_id = None
    except ImportError:
        return


class _ClosableStream:
    """Iterator wrapper guaranteeing idempotent cleanup even if the SSE response is never consumed."""

    def __init__(self, inner: Iterator[str], on_close: Callable[[], None]):
        self._inner = inner
        self._on_close = on_close
        self._closed = False

    def __iter__(self) -> "_ClosableStream":
        return self

    def __next__(self) -> str:
        try:
            return next(self._inner)
        except StopIteration:
            self.close()
            raise
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            inner_close = getattr(self._inner, "close", None)
            if callable(inner_close):
                inner_close()
        finally:
            self._on_close()


def _parse_json_object(raw_body: bytes) -> Dict[str, Any]:
    text = raw_body.decode("utf-8")
    if not text.strip():
        raise ValueError("Empty JSON request body")
    _check_json_depth(text, max_depth=MAX_JSON_DEPTH)

    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Invalid JSON constant: {token}")

    parsed = json.loads(text, parse_constant=_reject_constant)
    if not isinstance(parsed, dict):
        raise TypeError("JSON-RPC request must be a JSON object")
    _reject_surrogates(parsed)
    return parsed


def _is_json_content_type(content_type: str) -> bool:
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media == "application/json" or media.endswith("+json")


def _validate_safe_id(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} must be a string")
    cleaned = raw.strip()
    if not _SAFE_ID_RE.match(cleaned):
        raise ValueError(f"{field_name} contains invalid characters or length")
    return cleaned


def _extract_parts(message: Any) -> Tuple[List[str], List[Dict[str, Any]]]:
    if not isinstance(message, dict):
        raise ValueError("params.message must be an object")
    role = message.get("role", "user")
    if role != "user":
        raise ValueError("params.message.role must be 'user'")
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("params.message.parts must be a non-empty list")
    if len(parts) > MAX_PARTS:
        raise ValueError(f"params.message.parts exceeds maximum of {MAX_PARTS} items")
    texts: List[str] = []
    datas: List[Dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError("Each message part must be an object")
        kind = part.get("kind") or part.get("type")
        if kind == "text":
            txt = part.get("text")
            if not isinstance(txt, str):
                raise ValueError("Text message part must contain string field 'text'")
            texts.append(txt)
        elif kind == "data":
            data = part.get("data")
            if not isinstance(data, dict):
                raise ValueError("Data message part must contain object field 'data'")
            datas.append(data)
        else:
            raise ValueError(f"Unsupported message part kind: {kind!r}")
    return texts, datas


def _validate_social_text_fields(options: Dict[str, Any]) -> None:
    """Validate nested user-authored Content Studio strings before quota debit."""
    inline_briefs = options.get("inline_briefs")
    if isinstance(inline_briefs, list):
        for item in inline_briefs:
            if isinstance(item, dict):
                if isinstance(item.get("title"), str):
                    item["title"] = validate_prompt(item["title"])
                if isinstance(item.get("content"), str):
                    item["content"] = validate_prompt(item["content"])
    standing_rules = options.get("standing_rules")
    if isinstance(standing_rules, list):
        options["standing_rules"] = [
            validate_prompt(r) if isinstance(r, str) else r for r in standing_rules
        ]
    custom_persona = options.get("custom_persona")
    if isinstance(custom_persona, dict):
        for field in ("label", "tone", "vocabulary_register", "cta_style"):
            if isinstance(custom_persona.get(field), str):
                custom_persona[field] = validate_prompt(custom_persona[field])
        for list_field in ("anticipated_objections", "forbidden_phrases"):
            vals = custom_persona.get(list_field)
            if isinstance(vals, list):
                custom_persona[list_field] = [
                    validate_prompt(v) if isinstance(v, str) else v for v in vals
                ]
    voice_rules = options.get("voice_rules")
    if isinstance(voice_rules, dict):
        for list_field in ("tone_overrides", "required_terms", "banned_terms"):
            vals = voice_rules.get(list_field)
            if isinstance(vals, list):
                voice_rules[list_field] = [
                    validate_prompt(v) if isinstance(v, str) else v for v in vals
                ]


def _normalize_quota_error(
    rpc_id: Any,
    quota_err: Tuple[Any, int],
) -> Tuple[Dict[str, Any], int, Dict[str, str], str]:
    payload, status = quota_err
    headers: Dict[str, str] = {}
    data: Dict[str, Any] = {}
    msg = "Quota reached"
    if hasattr(payload, "get_json"):
        parsed = payload.get_json(silent=True)
        if isinstance(parsed, dict):
            data = parsed
            msg = str(parsed.get("message") or parsed.get("error") or msg)
        retry_hdr = getattr(payload, "headers", {}).get("Retry-After")
        if retry_hdr:
            headers["Retry-After"] = str(retry_hdr)
    elif isinstance(payload, dict):
        data = payload
        msg = str(payload.get("message") or payload.get("error") or msg)
        if payload.get("retry_after") is not None:
            headers["Retry-After"] = str(payload["retry_after"])
    else:
        msg = str(payload or msg)
    if "Retry-After" not in headers and data.get("retry_after") is not None:
        headers["Retry-After"] = str(data["retry_after"])
    return _rpc_error(rpc_id, JSONRPC_RATE_LIMITED, msg, int(status), data=data, headers=headers)


# --- Durable Task Persistence (`a2a_tasks`) ----------------------------------------


_TASK_COLUMNS = (
    "id, tenant_id, context_id, skill_id, state, created_by, created_by_user_id, "
    "checkpoint_thread_id, decision_id, status_message_json, artifacts_json, "
    "history_json, metadata_json, created_at, updated_at"
)


def _row_to_task(row: Any) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "tenant_id": row["tenant_id"],
        "context_id": row["context_id"],
        "skill_id": row["skill_id"],
        "state": row["state"],
        "created_by": row["created_by"],
        "created_by_user_id": row["created_by_user_id"],
        "checkpoint_thread_id": row["checkpoint_thread_id"],
        "decision_id": row["decision_id"],
        "status_message": safe_json_loads(row["status_message_json"], None),
        "artifacts": safe_json_loads(row["artifacts_json"], []),
        "history": safe_json_loads(row["history_json"], []),
        "metadata": safe_json_loads(row["metadata_json"], {}),
        "created_at": iso_str(row["created_at"]),
        "updated_at": iso_str(row["updated_at"]),
    }


def _get_read_conn(timeout: float = 5.0):
    if is_postgres():
        return get_pg_connection(timeout=timeout)
    if not settings.DB_PATH.is_file():
        return None
    conn = sqlite3.connect(str(settings.DB_PATH), timeout=timeout, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))};")
        return conn
    except Exception:
        conn.close()
        raise


def get_a2a_task(task_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single durable A2A task strictly scoped to `tenant_id`."""
    clean_id = (task_id or "").strip()
    clean_tid = (tenant_id or "").strip()
    if not clean_id or not clean_tid:
        return None
    try:
        conn = _get_read_conn()
        if conn is None:
            return None
        try:
            row = conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE id = ? AND tenant_id = ?",
                (clean_id, clean_tid),
            ).fetchone()
            return _row_to_task(row) if row is not None else None
        finally:
            conn.close()
    except DB_ERRORS as exc:
        log.exception("Failed to read A2A task")
        raise PersistenceError("Task store unavailable") from exc


def list_a2a_tasks(tenant_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    """List durable A2A tasks strictly scoped to `tenant_id` (newest first)."""
    clean_tid = (tenant_id or "").strip()
    if not clean_tid:
        return []
    eff_limit = max(1, min(int(limit), 200))
    try:
        conn = _get_read_conn()
        if conn is None:
            return []
        try:
            rows = conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE tenant_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (clean_tid, eff_limit),
            ).fetchall()
            return [_row_to_task(r) for r in rows]
        finally:
            conn.close()
    except DB_ERRORS as exc:
        log.exception("Failed to list A2A tasks")
        raise PersistenceError("Task store unavailable") from exc


def _task_exists_any_tenant(task_id: str) -> bool:
    try:
        conn = _get_read_conn()
        if conn is None:
            return False
        try:
            row = conn.execute("SELECT 1 FROM a2a_tasks WHERE id = ? LIMIT 1", (task_id,)).fetchone()
            return row is not None
        finally:
            conn.close()
    except DB_ERRORS as exc:
        log.exception("Failed to check A2A task existence")
        raise PersistenceError("Task store unavailable") from exc


@retry_on_locked()
def _create_a2a_task_db(
    *,
    task_id: str,
    tenant_id: str,
    context_id: str,
    skill_id: str,
    created_by: Optional[str],
    created_by_user_id: Optional[str],
    user_message: Dict[str, Any],
    metadata: Dict[str, Any],
) -> Dict[str, Any]:
    init_db()
    ts = now_iso()
    status_msg = _make_message("agent", "Task submitted.")
    history = [_make_history_entry("submitted", user_message, ts)]
    msg_json = json.dumps(status_msg, ensure_ascii=False)
    hist_json = json.dumps(history, ensure_ascii=False)
    meta_json = json.dumps(metadata, ensure_ascii=False)
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn_dialect(conn) == "postgres":
            conn.execute(
                """
                INSERT INTO a2a_tasks (
                    id, tenant_id, context_id, skill_id, state,
                    created_by, created_by_user_id, checkpoint_thread_id, decision_id,
                    status_message_json, artifacts_json, history_json, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'submitted', ?, ?, NULL, NULL, ?::jsonb, '[]'::jsonb, ?::jsonb, ?::jsonb, ?, ?)
                """,
                (task_id, tenant_id, context_id, skill_id, created_by, created_by_user_id, msg_json, hist_json, meta_json, ts, ts),
            )
        else:
            conn.execute(
                """
                INSERT INTO a2a_tasks (
                    id, tenant_id, context_id, skill_id, state,
                    created_by, created_by_user_id, checkpoint_thread_id, decision_id,
                    status_message_json, artifacts_json, history_json, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'submitted', ?, ?, NULL, NULL, ?, '[]', ?, ?, ?, ?)
                """,
                (task_id, tenant_id, context_id, skill_id, created_by, created_by_user_id, msg_json, hist_json, meta_json, ts, ts),
            )
        row = conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE id = ? AND tenant_id = ?",
            (task_id, tenant_id),
        ).fetchone()
        conn.execute("COMMIT")
        return _row_to_task(row)
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


@retry_on_locked()
def _transition_a2a_task_db(
    task_id: str,
    tenant_id: str,
    new_state: str,
    *,
    allowed_from: Optional[frozenset[str]] = None,
    status_message: Optional[Dict[str, Any]] = None,
    append_artifact: Optional[Dict[str, Any]] = None,
    checkpoint_thread_id: Optional[str] = None,
    decision_id: Optional[str] = None,
    history_message: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Atomically transition a non-terminal A2A task; absorbing terminal states never revert."""
    if new_state not in VALID_STATES:
        raise ValueError(f"Invalid A2A task state: {new_state!r}")
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for_update = " FOR UPDATE" if conn_dialect(conn) == "postgres" else ""
        row = conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE id = ? AND tenant_id = ?{for_update}",
            (task_id, tenant_id),
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return False, None
        current_state = row["state"]
        if current_state in TERMINAL_STATES:
            conn.execute("COMMIT")
            return False, _row_to_task(row)
        if allowed_from is not None and current_state not in allowed_from:
            conn.execute("COMMIT")
            return False, _row_to_task(row)

        ts = now_iso()
        artifacts = safe_json_loads(row["artifacts_json"], [])
        if append_artifact is not None:
            artifacts = [*artifacts, _sanitize_value(append_artifact)]
        history = safe_json_loads(row["history_json"], [])
        eff_msg = _sanitize_value(status_message, drop_sensitive_keys=True) if status_message is not None else safe_json_loads(row["status_message_json"], None)
        hist_msg = _sanitize_value(history_message, drop_sensitive_keys=True) if history_message is not None else eff_msg
        history = _append_history(history, _make_history_entry(new_state, hist_msg, ts))

        eff_thread = checkpoint_thread_id if checkpoint_thread_id is not None else row["checkpoint_thread_id"]
        eff_decision = decision_id if decision_id is not None else row["decision_id"]

        msg_json = json.dumps(eff_msg, ensure_ascii=False) if eff_msg is not None else None
        art_json = json.dumps(artifacts, ensure_ascii=False)
        hist_json = json.dumps(history, ensure_ascii=False)

        if conn_dialect(conn) == "postgres":
            cur = conn.execute(
                """
                UPDATE a2a_tasks
                SET state = ?,
                    checkpoint_thread_id = ?,
                    decision_id = ?,
                    status_message_json = ?::jsonb,
                    artifacts_json = ?::jsonb,
                    history_json = ?::jsonb,
                    updated_at = ?
                WHERE id = ? AND tenant_id = ?
                  AND state NOT IN ('completed', 'canceled', 'failed')
                """,
                (new_state, eff_thread, eff_decision, msg_json, art_json, hist_json, ts, task_id, tenant_id),
            )
        else:
            cur = conn.execute(
                """
                UPDATE a2a_tasks
                SET state = ?,
                    checkpoint_thread_id = ?,
                    decision_id = ?,
                    status_message_json = ?,
                    artifacts_json = ?,
                    history_json = ?,
                    updated_at = ?
                WHERE id = ? AND tenant_id = ?
                  AND state NOT IN ('completed', 'canceled', 'failed')
                """,
                (new_state, eff_thread, eff_decision, msg_json, art_json, hist_json, ts, task_id, tenant_id),
            )
        updated_row = conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE id = ? AND tenant_id = ?",
            (task_id, tenant_id),
        ).fetchone()
        conn.execute("COMMIT")
        return cur.rowcount > 0, (_row_to_task(updated_row) if updated_row is not None else None)
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


@retry_on_locked()
def _cancel_a2a_task_atomic(task_id: str, tenant_id: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Atomically cancel a non-terminal task strictly within `tenant_id`."""
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for_update = " FOR UPDATE" if conn_dialect(conn) == "postgres" else ""
        row = conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE id = ? AND tenant_id = ?{for_update}",
            (task_id, tenant_id),
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return "not_found", None
        if row["state"] in TERMINAL_STATES:
            conn.execute("COMMIT")
            return "terminal", _row_to_task(row)

        ts = now_iso()
        cancel_msg = _make_message("agent", "Task canceled by caller.")
        history = _append_history(
            safe_json_loads(row["history_json"], []),
            _make_history_entry("canceled", cancel_msg, ts),
        )
        msg_json = json.dumps(cancel_msg, ensure_ascii=False)
        hist_json = json.dumps(history, ensure_ascii=False)

        if conn_dialect(conn) == "postgres":
            cur = conn.execute(
                """
                UPDATE a2a_tasks
                SET state = 'canceled',
                    status_message_json = ?::jsonb,
                    history_json = ?::jsonb,
                    updated_at = ?
                WHERE id = ? AND tenant_id = ?
                  AND state NOT IN ('completed', 'canceled', 'failed')
                """,
                (msg_json, hist_json, ts, task_id, tenant_id),
            )
        else:
            cur = conn.execute(
                """
                UPDATE a2a_tasks
                SET state = 'canceled',
                    status_message_json = ?,
                    history_json = ?,
                    updated_at = ?
                WHERE id = ? AND tenant_id = ?
                  AND state NOT IN ('completed', 'canceled', 'failed')
                """,
                (msg_json, hist_json, ts, task_id, tenant_id),
            )
        updated_row = conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM a2a_tasks WHERE id = ? AND tenant_id = ?",
            (task_id, tenant_id),
        ).fetchone()
        conn.execute("COMMIT")
        if cur.rowcount == 0:
            return "terminal", (_row_to_task(updated_row) if updated_row is not None else None)
        return "canceled", (_row_to_task(updated_row) if updated_row is not None else None)
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def cancel_a2a_task(task_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    """Cancel a non-terminal task scoped to `tenant_id`; returns None if not found."""
    clean_id = (task_id or "").strip()
    clean_tid = (tenant_id or "").strip()
    if not clean_id or not clean_tid:
        return None
    try:
        _, task = _cancel_a2a_task_atomic(clean_id, clean_tid)
        return task
    except DB_ERRORS as exc:
        log.exception("Failed to cancel A2A task")
        raise PersistenceError("Task store unavailable") from exc


# --- Execution Helpers -------------------------------------------------------------


def _build_result_artifact(skill_id: str, res: Dict[str, Any]) -> Dict[str, Any]:
    sanitized = _sanitize_value(res)
    summary = ""
    if skill_id == "social" and isinstance(sanitized.get("deliverable"), dict):
        deliv = sanitized["deliverable"]
        summary = str(
            deliv.get("summary")
            or deliv.get("full_post")
            or deliv.get("body_markdown")
            or deliv.get("title")
            or deliv.get("subject_line")
            or deliv.get("topic_hook")
            or ""
        )[:4000]
    elif isinstance(sanitized.get("positioning"), dict):
        summary = str(sanitized["positioning"].get("statement") or "")[:4000]
    parts: List[Dict[str, Any]] = []
    if summary:
        parts.append({"kind": "text", "text": summary})
    parts.append({"kind": "data", "data": sanitized})
    return {
        "artifactId": new_id(),
        "name": f"{skill_id}_result",
        "parts": parts,
    }


def _check_maker_checker(
    *,
    actor: str,
    actor_id: Optional[str],
    owner_username: Optional[str] = None,
    owner_user_id: Optional[str] = None,
    task: Dict[str, Any],
    thread_status: Dict[str, Any],
) -> None:
    candidate_names = {
        n.strip().lower()
        for n in (actor, owner_username)
        if isinstance(n, str) and n.strip()
    }
    candidate_uids = {
        u.strip()
        for u in (actor_id, owner_user_id)
        if isinstance(u, str) and u.strip()
    }
    if not candidate_names and not candidate_uids:
        raise MakerCheckerError("Maker-checker violation: authenticated reviewer identity is required.")

    task_meta = task.get("metadata") if isinstance(task.get("metadata"), dict) else {}
    for creator_name, creator_uid in (
        (task.get("created_by"), task.get("created_by_user_id")),
        (task_meta.get("_creator_owner_username"), task_meta.get("_creator_owner_user_id")),
        (thread_status.get("created_by"), thread_status.get("created_by_user_id")),
    ):
        same_uid = bool(creator_uid and str(creator_uid).strip() in candidate_uids)
        same_name = bool(creator_name and str(creator_name).strip().lower() in candidate_names)
        if same_uid or same_name:
            raise MakerCheckerError(
                "Maker-checker violation: creators cannot review or resume their own escalated tasks."
            )


def _extract_resume_request(texts: List[str], datas: List[Dict[str, Any]]) -> Dict[str, Any]:
    raw_payload: Dict[str, Any] = {}
    if datas:
        for item in datas:
            raw_payload.update(item)
    plain_notes: List[str] = []
    for txt in texts:
        stripped = txt.strip()
        if not stripped:
            continue
        if not datas and stripped.startswith("{"):
            try:
                _check_json_depth(stripped, max_depth=MAX_JSON_DEPTH)
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    raw_payload.update(parsed)
                    continue
            except (ValueError, TypeError):
                pass
        plain_notes.append(txt)
    if "feedback" not in raw_payload and plain_notes:
        raw_payload["feedback"] = "\n".join(plain_notes)
    if "feedback" in raw_payload and isinstance(raw_payload["feedback"], str) and raw_payload["feedback"]:
        raw_payload["feedback"] = validate_prompt(raw_payload["feedback"], max_chars=2000)
    validated = ContentResumeRequestSchema.model_validate(raw_payload)
    return validated.model_dump()


def _parse_new_task_input(
    texts: List[str],
    datas: List[Dict[str, Any]],
    metadata: Dict[str, Any],
) -> Tuple[str, str, bool, Optional[Dict[str, Any]]]:
    raw_skill = metadata.get("skill") or metadata.get("agent_type") or "branding"
    if not isinstance(raw_skill, str):
        raise ValueError("metadata.skill must be a string")
    skill_id = raw_skill.strip().lower()
    if skill_id not in AGENT_REGISTRY:
        raise ValueError(f"Unknown skill {raw_skill!r}; allowed: {', '.join(_SKILL_ORDER)}")

    merged_data: Dict[str, Any] = {}
    for d in datas:
        merged_data.update(d)

    raw_text_goal = "\n".join(t for t in texts if t.strip()).strip()
    raw_data_goal = merged_data.get("goal")
    if raw_text_goal:
        goal = validate_prompt(raw_text_goal)
        if isinstance(raw_data_goal, str) and raw_data_goal.strip():
            validate_prompt(raw_data_goal)
    elif isinstance(raw_data_goal, str) and raw_data_goal.strip():
        goal = validate_prompt(raw_data_goal.strip())
    else:
        raise ValueError("Task message must include a non-empty goal text or data.goal field")

    is_content_studio = skill_id == "social" and (
        metadata.get("mode") == "content_studio"
        or any(k in metadata for k in _CONTENT_STUDIO_KEYS)
        or any(k in merged_data for k in _CONTENT_STUDIO_KEYS)
    )
    if not is_content_studio:
        return skill_id, goal, False, None

    cs_options: Dict[str, Any] = {}
    for key in _CONTENT_STUDIO_KEYS:
        if key in metadata:
            cs_options[key] = metadata[key]
        if key in merged_data:
            cs_options[key] = merged_data[key]
    _validate_social_text_fields(cs_options)
    cs_options["goal"] = goal
    cs_validated = ContentStudioRequestSchema.model_validate(cs_options).model_dump()
    return skill_id, cs_validated["goal"], True, cs_validated


def _parse_inner_sse_event(chunk: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    event_name: Optional[str] = None
    data_lines: List[str] = []
    for line in chunk.splitlines():
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if not data_lines:
        return event_name, None
    try:
        parsed = json.loads("\n".join(data_lines))
        return event_name, parsed if isinstance(parsed, dict) else None
    except ValueError:
        return event_name, None


def _persist_terminal_error(
    task_id: str,
    tenant_id: str,
    exc: BaseException,
) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    if isinstance(exc, AppException):
        safe_err = redact_credentials(str(exc) or exc.__class__.__name__)[:400]
    else:
        safe_err = "Internal task execution error"
    err_msg = _make_message("agent", f"Task failed: {safe_err}")
    transitioned, task = _transition_a2a_task_db(
        task_id,
        tenant_id,
        "failed",
        status_message=err_msg,
        history_message=err_msg,
    )
    return transitioned, task, safe_err


def _persist_social_outcome(
    task_id: str,
    tenant_id: str,
    res: Dict[str, Any],
) -> Tuple[bool, Optional[Dict[str, Any]], str, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    status = res.get("status")
    thread_id = res.get("thread_id")
    if status == "interrupted":
        intr_payload = _sanitize_value(res.get("interrupt_payload") or {})
        reason = str(res.get("escalation_reason") or "Human review required before publishing.")
        msg = _make_message("agent", reason, data={"interrupt_payload": intr_payload, "thread_id": thread_id})
        transitioned, task = _transition_a2a_task_db(
            task_id,
            tenant_id,
            "input-required",
            status_message=msg,
            checkpoint_thread_id=thread_id,
            history_message=msg,
        )
        return transitioned, task, "input-required", msg, None

    artifact = _build_result_artifact("social", res)
    msg = _make_message("agent", "Task completed.")
    transitioned, task = _transition_a2a_task_db(
        task_id,
        tenant_id,
        "completed",
        status_message=msg,
        append_artifact=artifact,
        checkpoint_thread_id=thread_id,
        decision_id=res.get("decision_id"),
        history_message=msg,
    )
    return transitioned, task, "completed", msg, artifact


def _persist_specialist_outcome(
    task_id: str,
    tenant_id: str,
    skill_id: str,
    res: Dict[str, Any],
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[Dict[str, Any]], Dict[str, Any]]:
    artifact = _build_result_artifact(skill_id, res)
    decision_id = (res.get("decision") or {}).get("id") if isinstance(res.get("decision"), dict) else None
    msg = _make_message("agent", "Task completed.")
    transitioned, task = _transition_a2a_task_db(
        task_id,
        tenant_id,
        "completed",
        status_message=msg,
        append_artifact=artifact,
        decision_id=decision_id,
        history_message=msg,
    )
    return transitioned, task, artifact, msg


def _content_studio_kwargs(
    cs_params: Dict[str, Any],
    *,
    task_id: str,
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    request_id: Optional[str],
) -> Dict[str, Any]:
    return {
        "content_type": cs_params["content_type"],
        "audience_persona": cs_params["audience_persona"],
        "custom_persona": cs_params.get("custom_persona"),
        "quality_mode": cs_params["quality_mode"],
        "hitl_mode": cs_params["hitl_mode"],
        "thread_id": f"a2a-{task_id}",
        "request_id": request_id,
        "tenant_id": tenant_id,
        "target_org": target_org,
        "target_industry": target_industry,
        "created_by": actor,
        "created_by_user_id": actor_id,
        "voice_rules": cs_params.get("voice_rules"),
        "inline_briefs": cs_params.get("inline_briefs") or [],
        "include_cross_agent_lenses": cs_params.get("include_cross_agent_lenses") or [],
        "standing_rules": cs_params.get("standing_rules") or [],
        "save_standing_rules": bool(cs_params.get("save_standing_rules", False)),
    }


def _stream_new_task(
    *,
    rpc_id: Any,
    task_id: str,
    context_id: str,
    skill_id: str,
    goal: str,
    is_content_studio: bool,
    cs_params: Optional[Dict[str, Any]],
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    request_id: Optional[str],
    reservation_id: Optional[str],
) -> Iterator[str]:
    state_flags = {"settled": False, "released": False}

    def _cleanup_unsettled() -> None:
        if not state_flags["settled"]:
            state_flags["settled"] = True
            try:
                cancel_msg = _make_message("agent", "Task stream disconnected before completion.")
                _transition_a2a_task_db(
                    task_id,
                    tenant_id,
                    "canceled",
                    allowed_from=frozenset({"submitted", "working"}),
                    status_message=cancel_msg,
                    history_message=cancel_msg,
                )
            except DB_ERRORS as db_exc:
                log.warning("A2A stream cleanup failed for task %s: %s", task_id, type(db_exc).__name__)
        if not state_flags["released"]:
            state_flags["released"] = True
            _safe_release_reservation(reservation_id)

    def _gen() -> Iterator[str]:
        try:
            with quota_reservation_scope(reservation_id), request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                yield _sse_frame(
                    rpc_id,
                    _status_update_event(
                        task_id,
                        context_id,
                        "working",
                        final=False,
                        message=_make_message("agent", "Task execution started."),
                    ),
                )
                if is_content_studio and cs_params is not None:
                    kwargs = _content_studio_kwargs(
                        cs_params,
                        task_id=task_id,
                        tenant_id=tenant_id,
                        target_org=target_org,
                        target_industry=target_industry,
                        actor=actor,
                        actor_id=actor_id,
                        request_id=request_id,
                    )
                    for chunk in stream_social_content(goal, **kwargs):
                        ev_name, ev_data = _parse_inner_sse_event(chunk)
                        if ev_name == "node" and ev_data is not None:
                            node_name = str(ev_data.get("node") or "step")
                            yield _sse_frame(
                                rpc_id,
                                _status_update_event(
                                    task_id,
                                    context_id,
                                    "working",
                                    final=False,
                                    message=_make_message("agent", f"Stage completed: {node_name}"),
                                ),
                            )
                        elif ev_name in ("interrupted", "completed") and ev_data is not None:
                            won, task, final_state, msg, artifact = _persist_social_outcome(task_id, tenant_id, ev_data)
                            state_flags["settled"] = True
                            if won:
                                if artifact is not None:
                                    yield _sse_frame(rpc_id, _artifact_update_event(task_id, context_id, artifact))
                                yield _sse_frame(
                                    rpc_id,
                                    _status_update_event(
                                        task_id,
                                        context_id,
                                        final_state,
                                        final=True,
                                        message=msg,
                                        timestamp=(task or {}).get("updated_at"),
                                    ),
                                )
                            else:
                                win_state = (task or {}).get("state", "canceled")
                                yield _sse_frame(
                                    rpc_id,
                                    _status_update_event(
                                        task_id,
                                        context_id,
                                        win_state,
                                        final=True,
                                        message=(task or {}).get("status_message"),
                                        timestamp=(task or {}).get("updated_at"),
                                    ),
                                )
                            return
                    won_err, task, safe_err = _persist_terminal_error(
                        task_id, tenant_id, RuntimeError("Content Studio stream ended without terminal event")
                    )
                    state_flags["settled"] = True
                    yield _sse_frame(
                        rpc_id,
                        _status_update_event(
                            task_id,
                            context_id,
                            (task or {}).get("state", "failed"),
                            final=True,
                            message=_make_message("agent", f"Task failed: {safe_err}") if won_err else (task or {}).get("status_message"),
                            timestamp=(task or {}).get("updated_at"),
                        ),
                    )
                    return

                res = swarm_engine.run(
                    goal_statement=goal,
                    agent_type=skill_id,
                    tenant_id=tenant_id,
                    target_org=target_org,
                    target_industry=target_industry,
                    created_by=actor,
                    created_by_user_id=actor_id,
                    request_id=request_id,
                )
                won, task, artifact, msg = _persist_specialist_outcome(task_id, tenant_id, skill_id, res)
                state_flags["settled"] = True
                if won and artifact is not None:
                    yield _sse_frame(rpc_id, _artifact_update_event(task_id, context_id, artifact))
                    yield _sse_frame(
                        rpc_id,
                        _status_update_event(
                            task_id,
                            context_id,
                            "completed",
                            final=True,
                            message=msg,
                            timestamp=(task or {}).get("updated_at"),
                        ),
                    )
                else:
                    win_state = (task or {}).get("state", "canceled")
                    yield _sse_frame(
                        rpc_id,
                        _status_update_event(
                            task_id,
                            context_id,
                            win_state,
                            final=True,
                            message=(task or {}).get("status_message"),
                            timestamp=(task or {}).get("updated_at"),
                        ),
                    )
        except GeneratorExit:
            _cleanup_unsettled()
            raise
        except Exception as exc:
            log.warning("A2A streaming task %s failed: %s", task_id, redact_credentials(str(exc)))
            won_err, task, safe_err = _persist_terminal_error(task_id, tenant_id, exc)
            state_flags["settled"] = True
            yield _sse_frame(
                rpc_id,
                _status_update_event(
                    task_id,
                    context_id,
                    (task or {}).get("state", "failed"),
                    final=True,
                    message=_make_message("agent", f"Task failed: {safe_err}") if won_err else (task or {}).get("status_message"),
                    timestamp=(task or {}).get("updated_at"),
                ),
            )
        finally:
            _cleanup_unsettled()

    return _ClosableStream(_gen(), _cleanup_unsettled)


def _stream_resume_task(
    *,
    rpc_id: Any,
    task_id: str,
    context_id: str,
    checkpoint_thread_id: str,
    resume_req: Dict[str, Any],
    tenant_id: str,
    actor: str,
    actor_id: Optional[str],
    request_id: Optional[str],
    reservation_id: Optional[str],
) -> Iterator[str]:
    state_flags = {"settled": False, "released": False}

    def _cleanup_unsettled() -> None:
        if not state_flags["settled"]:
            state_flags["settled"] = True
            try:
                revert_msg = _make_message("agent", "Resume stream disconnected; awaiting human review.")
                _transition_a2a_task_db(
                    task_id,
                    tenant_id,
                    "input-required",
                    allowed_from=frozenset({"working"}),
                    status_message=revert_msg,
                    history_message=revert_msg,
                )
            except DB_ERRORS as db_exc:
                log.warning("A2A resume stream cleanup failed for task %s: %s", task_id, type(db_exc).__name__)
        if not state_flags["released"]:
            state_flags["released"] = True
            _safe_release_reservation(reservation_id)

    def _gen() -> Iterator[str]:
        try:
            with quota_reservation_scope(reservation_id), request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                yield _sse_frame(
                    rpc_id,
                    _status_update_event(
                        task_id,
                        context_id,
                        "working",
                        final=False,
                        message=_make_message("agent", "Resuming task from human review checkpoint."),
                    ),
                )
                res = resume_social_content(
                    checkpoint_thread_id,
                    approved=bool(resume_req["approved"]),
                    feedback=resume_req["feedback"],
                    max_extra_revisions=int(resume_req["max_extra_revisions"]),
                    tenant_id=tenant_id,
                    reviewer=actor,
                    reviewer_user_id=actor_id,
                    request_id=request_id,
                )
                won, task, final_state, msg, artifact = _persist_social_outcome(task_id, tenant_id, res)
                state_flags["settled"] = True
                if won:
                    if artifact is not None:
                        yield _sse_frame(rpc_id, _artifact_update_event(task_id, context_id, artifact))
                    yield _sse_frame(
                        rpc_id,
                        _status_update_event(
                            task_id,
                            context_id,
                            final_state,
                            final=True,
                            message=msg,
                            timestamp=(task or {}).get("updated_at"),
                        ),
                    )
                else:
                    yield _sse_frame(
                        rpc_id,
                        _status_update_event(
                            task_id,
                            context_id,
                            (task or {}).get("state", "canceled"),
                            final=True,
                            message=(task or {}).get("status_message"),
                            timestamp=(task or {}).get("updated_at"),
                        ),
                    )
        except GeneratorExit:
            _cleanup_unsettled()
            raise
        except Exception as exc:
            safe_err = (
                redact_credentials(str(exc) or exc.__class__.__name__)[:400]
                if isinstance(exc, AppException)
                else "Internal task resume error"
            )
            log.warning("A2A resume stream %s failed: %s", task_id, redact_credentials(str(exc)))
            err_msg = _make_message("agent", f"Resume failed: {safe_err}")
            try:
                st = get_thread_status(tenant_id, checkpoint_thread_id)
                still_interrupted = bool(st.get("exists") and st.get("interrupted"))
            except Exception as st_exc:
                log.warning(
                    "A2A resume stream checkpoint status check failed for %s (%s); preserving input-required",
                    task_id,
                    type(st_exc).__name__,
                )
                still_interrupted = True
            target_state = "input-required" if still_interrupted else "failed"
            won_tr, task = _transition_a2a_task_db(
                task_id,
                tenant_id,
                target_state,
                status_message=err_msg,
                history_message=err_msg,
            )
            state_flags["settled"] = True
            yield _sse_frame(
                rpc_id,
                _status_update_event(
                    task_id,
                    context_id,
                    (task or {}).get("state", target_state),
                    final=True,
                    message=err_msg if won_tr else (task or {}).get("status_message"),
                    timestamp=(task or {}).get("updated_at"),
                ),
            )
        finally:
            _cleanup_unsettled()

    return _ClosableStream(_gen(), _cleanup_unsettled)


# --- JSON-RPC 2.0 POST /a2a Entrypoint ---------------------------------------------


def _handle_resume_task(
    *,
    rpc_id: Any,
    method: str,
    existing: Dict[str, Any],
    texts: List[str],
    datas: List[Dict[str, Any]],
    tenant_id: str,
    actor: str,
    actor_id: Optional[str],
    owner_username: Optional[str] = None,
    owner_user_id: Optional[str] = None,
    effective_permissions: frozenset[str],
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
) -> Tuple[Any, int, Dict[str, str], str]:
    if "review_decision" not in effective_permissions:
        return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, "Permission 'review_decision' is required to resume a task", 403)

    checkpoint_thread_id = existing.get("checkpoint_thread_id")
    if not checkpoint_thread_id:
        _persist_terminal_error(
            existing["id"], tenant_id, RuntimeError("Missing checkpoint thread for input-required task")
        )
        return _rpc_error(rpc_id, JSONRPC_TASK_NOT_CANCELABLE, "Task checkpoint unavailable", 409)

    try:
        thread_status = get_thread_status(tenant_id, checkpoint_thread_id)
    except PersistenceError:
        return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, "Checkpoint store unavailable", 503)

    if not thread_status.get("exists") or not thread_status.get("interrupted"):
        return _rpc_error(rpc_id, JSONRPC_TASK_NOT_CANCELABLE, "Task is not awaiting human review", 409)

    try:
        _check_maker_checker(
            actor=actor,
            actor_id=actor_id,
            owner_username=owner_username,
            owner_user_id=owner_user_id,
            task=existing,
            thread_status=thread_status,
        )
    except MakerCheckerError as err:
        return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, err.message, 403, data={"error_code": err.error_code})

    try:
        resume_req = _extract_resume_request(texts, datas)
    except PayloadTooLargeError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, err.message, 413, data={"error_code": err.error_code})
    except PromptInjectionError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, err.message, 400, data={"error_code": err.error_code})
    except ValidationError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, f"Invalid resume payload: {_format_validation_error(err)}", 400)
    except (ValueError, TypeError) as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, f"Invalid resume payload: {err}", 400)

    quota_err = quota_enforcer(2)
    if quota_err is not None:
        return _normalize_quota_error(rpc_id, quota_err)

    res_id = current_quota_reservation()
    reservation_transferred = False
    try:
        resume_note = _make_message(
            "user",
            f"Human review submitted (approved={resume_req['approved']}).",
            data={"approved": resume_req["approved"], "feedback": resume_req["feedback"]},
        )
        cas_ok, cas_task = _transition_a2a_task_db(
            existing["id"],
            tenant_id,
            "working",
            allowed_from=frozenset({"input-required"}),
            status_message=_make_message("agent", "Resuming task from human review checkpoint."),
            history_message=resume_note,
        )
        if not cas_ok or cas_task is None:
            return _rpc_error(rpc_id, JSONRPC_TASK_NOT_CANCELABLE, "Task is no longer awaiting human review", 409)

        if method == "tasks/sendSubscribe":
            gen = _stream_resume_task(
                rpc_id=rpc_id,
                task_id=existing["id"],
                context_id=existing["context_id"],
                checkpoint_thread_id=checkpoint_thread_id,
                resume_req=resume_req,
                tenant_id=tenant_id,
                actor=actor,
                actor_id=actor_id,
                request_id=request_id,
                reservation_id=res_id,
            )
            reservation_transferred = True
            return (
                gen,
                200,
                {"Cache-Control": "no-cache, no-store, private", "X-Accel-Buffering": "no"},
                "text/event-stream",
            )

        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                res = resume_social_content(
                    checkpoint_thread_id,
                    approved=bool(resume_req["approved"]),
                    feedback=resume_req["feedback"],
                    max_extra_revisions=int(resume_req["max_extra_revisions"]),
                    tenant_id=tenant_id,
                    reviewer=actor,
                    reviewer_user_id=actor_id,
                    request_id=request_id,
                )
            _, updated_task, _, _, _ = _persist_social_outcome(existing["id"], tenant_id, res)
            return _rpc_result(rpc_id, _to_a2a_task_payload(updated_task or cas_task), 200)
        except Exception as exc:
            safe_err = (
                redact_credentials(str(exc) or exc.__class__.__name__)[:400]
                if isinstance(exc, AppException)
                else "Internal task resume error"
            )
            log.warning("A2A resume failed for task %s: %s", existing["id"], redact_credentials(str(exc)))
            err_msg = _make_message("agent", f"Resume failed: {safe_err}")
            try:
                st = get_thread_status(tenant_id, checkpoint_thread_id)
                still_interrupted = bool(st.get("exists") and st.get("interrupted"))
            except Exception as st_exc:
                log.warning(
                    "A2A resume checkpoint status check failed for %s (%s); preserving input-required",
                    existing["id"],
                    type(st_exc).__name__,
                )
                still_interrupted = True
            if still_interrupted:
                won_rev, rev_task = _transition_a2a_task_db(
                    existing["id"],
                    tenant_id,
                    "input-required",
                    status_message=err_msg,
                    history_message=err_msg,
                )
                if not won_rev and rev_task is not None and rev_task["state"] in TERMINAL_STATES:
                    return _rpc_result(rpc_id, _to_a2a_task_payload(rev_task), 200)
                if isinstance(exc, UpstreamRateLimitError):
                    retry_after = int(exc.retry_after or 60)
                    return _rpc_error(
                        rpc_id,
                        JSONRPC_RATE_LIMITED,
                        safe_err,
                        429,
                        data={"error_code": exc.error_code, "retry_after": retry_after},
                        headers={"Retry-After": str(retry_after)},
                    )
                http_status = exc.status_code if isinstance(exc, AppException) else 502
                return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, safe_err, http_status)
            _, failed_task = _transition_a2a_task_db(
                existing["id"],
                tenant_id,
                "failed",
                status_message=err_msg,
                history_message=err_msg,
            )
            return _rpc_result(rpc_id, _to_a2a_task_payload(failed_task or cas_task), 200)
    except DB_ERRORS:
        log.exception("Database failure during A2A task resume")
        return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, "Task store unavailable", 503)
    finally:
        if res_id and not reservation_transferred:
            _safe_release_reservation(res_id)


def _handle_send_task(
    *,
    rpc_id: Any,
    method: str,
    params: Dict[str, Any],
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    owner_username: Optional[str] = None,
    owner_user_id: Optional[str] = None,
    effective_permissions: frozenset[str],
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
) -> Tuple[Any, int, Dict[str, str], str]:
    if "execute_ai" not in effective_permissions and "review_decision" not in effective_permissions:
        return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, "Insufficient permissions for A2A task execution", 403)

    try:
        task_id = _validate_safe_id(params["id"], "params.id") if params.get("id") is not None else new_id()
        raw_ctx = params.get("contextId") if params.get("contextId") is not None else params.get("sessionId")
        context_id = _validate_safe_id(raw_ctx, "params.contextId") if raw_ctx is not None else new_id()
        texts, datas = _extract_parts(params.get("message"))
    except ValueError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, str(err), 400)

    raw_meta = params.get("metadata") if params.get("metadata") is not None else {}
    if not isinstance(raw_meta, dict):
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, "params.metadata must be an object", 400)

    try:
        existing = get_a2a_task(task_id, tenant_id)
        if existing is None and params.get("id") is not None and _task_exists_any_tenant(task_id):
            return _rpc_error(rpc_id, JSONRPC_TASK_NOT_FOUND, "Task not found", 404)
    except PersistenceError:
        return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, "Task store unavailable", 503)

    if existing is not None:
        if existing["state"] in TERMINAL_STATES:
            return _rpc_error(
                rpc_id,
                JSONRPC_TASK_NOT_CANCELABLE,
                f"Task already in terminal state '{existing['state']}'",
                409,
            )
        if existing["state"] == "input-required":
            return _handle_resume_task(
                rpc_id=rpc_id,
                method=method,
                existing=existing,
                texts=texts,
                datas=datas,
                tenant_id=tenant_id,
                actor=actor,
                actor_id=actor_id,
                owner_username=owner_username,
                owner_user_id=owner_user_id,
                effective_permissions=effective_permissions,
                request_id=request_id,
                quota_enforcer=quota_enforcer,
            )
        return _rpc_error(
            rpc_id,
            JSONRPC_TASK_NOT_CANCELABLE,
            f"Task is currently '{existing['state']}' and cannot accept new messages",
            409,
        )

    if "execute_ai" not in effective_permissions:
        return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, "Permission 'execute_ai' is required to start a task", 403)

    try:
        skill_id, goal, is_content_studio, cs_params = _parse_new_task_input(texts, datas, raw_meta)
    except PayloadTooLargeError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, err.message, 413, data={"error_code": err.error_code})
    except PromptInjectionError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, err.message, 400, data={"error_code": err.error_code})
    except ValidationError as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, f"Invalid task parameters: {_format_validation_error(err)}", 400)
    except (ValueError, TypeError) as err:
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, f"Invalid task parameters: {err}", 400)

    fan_out = (
        int(QUALITY_BUDGETS[cs_params["quality_mode"]]["fan_out"])
        if is_content_studio and cs_params is not None
        else 1
    )
    quota_err = quota_enforcer(fan_out)
    if quota_err is not None:
        return _normalize_quota_error(rpc_id, quota_err)

    res_id = current_quota_reservation()
    reservation_transferred = False
    try:
        user_msg = _make_message("user", goal)
        clean_meta = _sanitize_metadata(raw_meta)
        if isinstance(owner_username, str) and owner_username.strip():
            clean_meta["_creator_owner_username"] = owner_username.strip()
        if isinstance(owner_user_id, str) and owner_user_id.strip():
            clean_meta["_creator_owner_user_id"] = owner_user_id.strip()
        try:
            _create_a2a_task_db(
                task_id=task_id,
                tenant_id=tenant_id,
                context_id=context_id,
                skill_id=skill_id,
                created_by=actor,
                created_by_user_id=actor_id,
                user_message=user_msg,
                metadata=clean_meta,
            )
        except DB_INTEGRITY_ERRORS:
            if get_a2a_task(task_id, tenant_id) is None:
                return _rpc_error(rpc_id, JSONRPC_TASK_NOT_FOUND, "Task not found", 404)
            return _rpc_error(rpc_id, JSONRPC_TASK_NOT_CANCELABLE, "Task already exists", 409)

        won_working, working_task = _transition_a2a_task_db(
            task_id,
            tenant_id,
            "working",
            allowed_from=frozenset({"submitted"}),
            status_message=_make_message("agent", "Task execution started."),
            history_message=_make_message("agent", "Task execution started."),
        )
        if not won_working:
            if working_task is None:
                return _rpc_error(rpc_id, JSONRPC_TASK_NOT_FOUND, "Task not found", 404)
            return _rpc_result(rpc_id, _to_a2a_task_payload(working_task), 200)

        if method == "tasks/sendSubscribe":
            gen = _stream_new_task(
                rpc_id=rpc_id,
                task_id=task_id,
                context_id=context_id,
                skill_id=skill_id,
                goal=goal,
                is_content_studio=is_content_studio,
                cs_params=cs_params,
                tenant_id=tenant_id,
                target_org=target_org,
                target_industry=target_industry,
                actor=actor,
                actor_id=actor_id,
                request_id=request_id,
                reservation_id=res_id,
            )
            reservation_transferred = True
            return (
                gen,
                200,
                {"Cache-Control": "no-cache, no-store, private", "X-Accel-Buffering": "no"},
                "text/event-stream",
            )

        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                if is_content_studio and cs_params is not None:
                    kwargs = _content_studio_kwargs(
                        cs_params,
                        task_id=task_id,
                        tenant_id=tenant_id,
                        target_org=target_org,
                        target_industry=target_industry,
                        actor=actor,
                        actor_id=actor_id,
                        request_id=request_id,
                    )
                    res = run_social_content(goal, **kwargs)
                    _, final_task, _, _, _ = _persist_social_outcome(task_id, tenant_id, res)
                else:
                    res = swarm_engine.run(
                        goal_statement=goal,
                        agent_type=skill_id,
                        tenant_id=tenant_id,
                        target_org=target_org,
                        target_industry=target_industry,
                        created_by=actor,
                        created_by_user_id=actor_id,
                        request_id=request_id,
                    )
                    _, final_task, _, _ = _persist_specialist_outcome(task_id, tenant_id, skill_id, res)
            return _rpc_result(rpc_id, _to_a2a_task_payload(final_task or working_task), 200)
        except Exception as exc:
            log.warning("A2A task %s failed: %s", task_id, redact_credentials(str(exc)))
            _, failed_task, _ = _persist_terminal_error(task_id, tenant_id, exc)
            return _rpc_result(rpc_id, _to_a2a_task_payload(failed_task or working_task), 200)
    except DB_ERRORS:
        log.exception("Database failure during A2A task execution")
        return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, "Task store unavailable", 503)
    finally:
        if res_id and not reservation_transferred:
            _safe_release_reservation(res_id)


def handle_a2a_post(
    raw_body: bytes,
    *,
    content_type: str,
    accept: str,
    headers: Dict[str, str],
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    owner_username: Optional[str] = None,
    owner_user_id: Optional[str] = None,
    role: str,
    effective_permissions: frozenset[str],
    client_ip: str,
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
) -> Tuple[Any, int, Dict[str, str], str]:
    """Handle JSON-RPC 2.0 POST /a2a requests and return `(body_or_iter, status, headers, mimetype)`."""
    del accept, headers, role, client_ip  # Authenticated & rate-limited by caller middleware.

    body_bytes = raw_body or b""
    if len(body_bytes) > MAX_PAYLOAD_BYTES:
        return _rpc_error(
            None,
            JSONRPC_INVALID_REQUEST,
            f"Payload exceeds maximum allowed size of {MAX_PAYLOAD_BYTES} bytes",
            413,
        )
    if body_bytes.strip() and not _is_json_content_type(content_type):
        return _rpc_error(
            None,
            JSONRPC_INVALID_REQUEST,
            "Content-Type must be application/json",
            415,
        )

    try:
        payload = _parse_json_object(body_bytes)
    except TypeError:
        return _rpc_error(None, JSONRPC_INVALID_REQUEST, "JSON-RPC request must be a single object", 400)
    except (UnicodeDecodeError, ValueError) as err:
        return _rpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {err}", 400)

    rpc_id = payload.get("id")
    if rpc_id is not None and (isinstance(rpc_id, bool) or not isinstance(rpc_id, (str, int))):
        return _rpc_error(None, JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC id", 400)
    if payload.get("jsonrpc") != "2.0":
        return _rpc_error(rpc_id, JSONRPC_INVALID_REQUEST, "jsonrpc must be '2.0'", 400)

    method = payload.get("method")
    if not isinstance(method, str) or not method.strip():
        return _rpc_error(rpc_id, JSONRPC_INVALID_REQUEST, "method must be a non-empty string", 400)
    if method not in _ALLOWED_METHODS:
        return _rpc_error(rpc_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}", 404)
    method = _METHOD_ALIASES.get(method, method)

    params = payload.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, "params must be an object", 400)

    eff_tenant = (tenant_id or "").strip()
    if not eff_tenant:
        return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, "Missing tenant context", 403)

    if method == "tasks/get":
        if "read" not in effective_permissions:
            return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, "Permission 'read' is required", 403)
        try:
            task_id = _validate_safe_id(params.get("id"), "params.id")
        except ValueError as err:
            return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, str(err), 400)
        try:
            task = get_a2a_task(task_id, eff_tenant)
        except PersistenceError:
            return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, "Task store unavailable", 503)
        if task is None:
            return _rpc_error(rpc_id, JSONRPC_TASK_NOT_FOUND, "Task not found", 404)
        return _rpc_result(rpc_id, _to_a2a_task_payload(task), 200)

    if method == "tasks/cancel":
        if "execute_ai" not in effective_permissions and "review_decision" not in effective_permissions:
            return _rpc_error(rpc_id, JSONRPC_FORBIDDEN, "Permission 'execute_ai' or 'review_decision' is required", 403)
        try:
            task_id = _validate_safe_id(params.get("id"), "params.id")
        except ValueError as err:
            return _rpc_error(rpc_id, JSONRPC_INVALID_PARAMS, str(err), 400)
        try:
            outcome, task = _cancel_a2a_task_atomic(task_id, eff_tenant)
        except DB_ERRORS:
            log.exception("Database failure during A2A task cancel")
            return _rpc_error(rpc_id, JSONRPC_INTERNAL_ERROR, "Task store unavailable", 503)
        if outcome == "not_found" or task is None:
            return _rpc_error(rpc_id, JSONRPC_TASK_NOT_FOUND, "Task not found", 404)
        if outcome == "terminal":
            return _rpc_error(
                rpc_id,
                JSONRPC_TASK_NOT_CANCELABLE,
                f"Task not cancelable in state '{task['state']}'",
                409,
            )
        return _rpc_result(rpc_id, _to_a2a_task_payload(task), 200)

    return _handle_send_task(
        rpc_id=rpc_id,
        method=method,
        params=params,
        tenant_id=eff_tenant,
        target_org=target_org,
        target_industry=target_industry,
        actor=actor,
        actor_id=actor_id,
        owner_username=owner_username,
        owner_user_id=owner_user_id,
        effective_permissions=effective_permissions,
        request_id=request_id,
        quota_enforcer=quota_enforcer,
    )
