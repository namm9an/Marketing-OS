"""Streamable HTTP MCP server for Assay Marketing OS.

Implements the MCP Streamable HTTP transport (`2025-03-26`, also negotiating
`2025-06-18` and `2024-11-05`) with strict JSON-RPC 2.0 validation, tenant-bound
sessions, namespace isolation, prompt-injection defense, RBAC, and atomic quota
enforcement. Never imports `app.main`.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple, Type

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from app.agents.base import verify_citations
from app.agents.personas import PERSONA_PROFILES
from app.core.auth import GLOBAL_TENANT_ID
from app.core.config import settings
from app.core.deadlines import request_deadline
from app.core.exceptions import (
    AppException,
    GlobalQuotaExhaustedError,
    PersistenceError,
    UpstreamRateLimitError,
)
from app.core.grounding_verifier import verify_grounding
from app.core.rate_limiter import rate_limiter
from app.core.security import (
    PayloadTooLargeError,
    PromptInjectionError,
    clean_invisible_characters,
    validate_prompt,
)
from app.core.social_schemas import ContentStudioRequestSchema, SocialContentResponseSchema
from app.db.backend import DB_ERRORS, conn_dialect, get_pg_connection, is_postgres
from app.db.database import _KU_COLUMNS, _decode_ku_row, retry_on_locked, search_knowledge_units
from app.db.redis_client import REDIS_ERRORS, get_redis_client, is_redis_enabled
from app.graph.digest import build_network
from app.graph.social_content import QUALITY_BUDGETS, run_social_content
from app.memory import store
from app.services.llm_service import current_quota_reservation, redact_credentials

log = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_PROTOCOL_VERSIONS = (MCP_PROTOCOL_VERSION, "2025-06-18", "2024-11-05")
SERVER_NAME = "assay-marketing-os-mcp"
SERVER_VERSION = "2.0.0"

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_BATCH_SIZE = 5
MAX_JSON_DEPTH = 20
MAX_SESSIONS = 1000
MAX_SESSIONS_PER_TENANT = 100
SESSION_TTL_SECONDS = 3600.0
_REDIS_SESSION_PREFIX = "assay:mcp:sess:"
AI_TOOL_NAMES = frozenset({"generate_social_content"})

_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602
_JSONRPC_INTERNAL_ERROR = -32603
_JSONRPC_SESSION_ERROR = -32000
_JSONRPC_FORBIDDEN = -32003
_JSONRPC_QUOTA_EXCEEDED = -32005


class McpSessionStore:
    """Thread-safe tenant-bound MCP session registry backed by Redis when enabled or bounded memory."""

    def __init__(
        self,
        max_sessions: int = MAX_SESSIONS,
        max_sessions_per_tenant: int = MAX_SESSIONS_PER_TENANT,
        ttl_seconds: float = SESSION_TTL_SECONDS,
    ):
        self._max_sessions = max_sessions
        self._max_sessions_per_tenant = max(1, int(max_sessions_per_tenant))
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, Dict[str, Any]] = OrderedDict()

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self._ttl_seconds
        expired = [sid for sid, rec in self._sessions.items() if rec["last_seen"] <= cutoff]
        for sid in expired:
            self._sessions.pop(sid, None)

    def create(self, tenant_id: str, protocol_version: str) -> str:
        now = time.time()
        session_id = secrets.token_urlsafe(24)
        tid = str(tenant_id)
        record = {
            "tenant_id": tid,
            "created_at": now,
            "last_seen": now,
            "protocol_version": protocol_version,
        }
        if is_redis_enabled():
            try:
                client = get_redis_client()
                client.set(
                    f"{_REDIS_SESSION_PREFIX}{session_id}",
                    json.dumps(record),
                    ex=max(1, int(self._ttl_seconds)),
                )
                return session_id
            except REDIS_ERRORS as exc:
                log.warning("Redis MCP session create failed (%s)", type(exc).__name__)
                raise PersistenceError("MCP session store unavailable") from exc
        with self._lock:
            self._prune_locked(now)
            tenant_sids = [sid for sid, rec in self._sessions.items() if rec["tenant_id"] == tid]
            while len(tenant_sids) >= self._max_sessions_per_tenant:
                oldest = tenant_sids.pop(0)
                self._sessions.pop(oldest, None)
            while len(self._sessions) >= self._max_sessions:
                self._sessions.popitem(last=False)
            self._sessions[session_id] = record
        return session_id

    def get(self, session_id: str, *, tenant_id: str) -> Optional[Dict[str, Any]]:
        if not session_id:
            return None
        tid = str(tenant_id)
        now = time.time()
        if is_redis_enabled():
            try:
                client = get_redis_client()
                key = f"{_REDIS_SESSION_PREFIX}{session_id}"
                raw = client.get(key)
                if not raw:
                    return None
                rec = json.loads(raw)
                if not isinstance(rec, dict) or not hmac.compare_digest(str(rec.get("tenant_id") or ""), tid):
                    return None
                rec["last_seen"] = now
                if not client.set(key, json.dumps(rec), ex=max(1, int(self._ttl_seconds)), xx=True):
                    return None
                return dict(rec)
            except REDIS_ERRORS as exc:
                log.warning("Redis MCP session get failed (%s)", type(exc).__name__)
                raise PersistenceError("MCP session store unavailable") from exc
            except ValueError:
                return None
        with self._lock:
            self._prune_locked(now)
            rec = self._sessions.get(session_id)
            if rec is None:
                return None
            if not hmac.compare_digest(rec["tenant_id"], tid):
                return None
            rec["last_seen"] = now
            self._sessions.move_to_end(session_id)
            return dict(rec)

    def delete(self, session_id: str, *, tenant_id: str) -> bool:
        if not session_id:
            return False
        tid = str(tenant_id)
        if is_redis_enabled():
            try:
                client = get_redis_client()
                key = f"{_REDIS_SESSION_PREFIX}{session_id}"
                raw = client.get(key)
                if not raw:
                    return False
                rec = json.loads(raw)
                if not isinstance(rec, dict) or not hmac.compare_digest(str(rec.get("tenant_id") or ""), tid):
                    return False
                return bool(client.delete(key))
            except REDIS_ERRORS as exc:
                log.warning("Redis MCP session delete failed (%s)", type(exc).__name__)
                raise PersistenceError("MCP session store unavailable") from exc
            except ValueError:
                return False
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            rec = self._sessions.get(session_id)
            if rec is None or not hmac.compare_digest(rec["tenant_id"], tid):
                return False
            self._sessions.pop(session_id, None)
            return True

    def reset(self) -> None:
        with self._lock:
            self._sessions.clear()


mcp_session_store = McpSessionStore()


# --- Tool input schemas (strict extra="forbid") ------------------------------------


class _SearchGroundedCorpusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: StrictStr = Field(..., min_length=1, max_length=500)
    limit: StrictInt = Field(default=5, ge=1, le=20)


class _RecallSocialMemoryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: StrictStr = Field(..., min_length=1, max_length=500)
    persona_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=64)
    limit: StrictInt = Field(default=5, ge=1, le=20)


class _GroundingFactItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    organization: Optional[str] = None
    content: Optional[str] = None
    source_url: Optional[str] = None


class _VerifyContentGroundingArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: StrictStr = Field(..., min_length=1, max_length=32000)
    evidence_ids: List[StrictStr] = Field(default_factory=list, max_length=50)
    facts: Optional[List[_GroundingFactItem]] = Field(default=None, max_length=50)


class _CompetitorNetworkArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- JSON Schema helpers -----------------------------------------------------------


def _resolve_schema_node(node: Any, defs: Dict[str, Any], seen: frozenset[str]) -> Any:
    if isinstance(node, list):
        return [_resolve_schema_node(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref[len("#/$defs/"):]
        if name in defs and name not in seen:
            merged = dict(_resolve_schema_node(defs[name], defs, seen | {name}))
            for key, val in node.items():
                if key != "$ref":
                    merged[key] = _resolve_schema_node(val, defs, seen)
            return merged
    return {
        key: _resolve_schema_node(val, defs, seen)
        for key, val in node.items()
        if key != "$defs"
    }


def _inline_input_schema(model_cls: Type[BaseModel]) -> Dict[str, Any]:
    raw = model_cls.model_json_schema()
    defs = raw.get("$defs") if isinstance(raw.get("$defs"), dict) else {}
    return _resolve_schema_node(raw, defs, frozenset())


_TOOL_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "search_grounded_corpus",
        "description": "Search the tenant-visible grounded competitor and market corpus (read-only, 0 AI quota).",
        "model": _SearchGroundedCorpusArgs,
        "permission": "read",
    },
    {
        "name": "recall_social_memory",
        "description": "Recall social agent memories and standing rules strictly inside tenant-scoped readable namespaces (read-only, 0 AI quota).",
        "model": _RecallSocialMemoryArgs,
        "permission": "read",
    },
    {
        "name": "verify_content_grounding",
        "description": "Deterministically verify citations and factual grounding of draft content against supplied facts or tenant-scoped corpus evidence IDs (read-only, 0 AI quota).",
        "model": _VerifyContentGroundingArgs,
        "permission": "read",
    },
    {
        "name": "generate_social_content",
        "description": "Run the stateful LangGraph Social & Content Studio synchronously with prompt validation, RBAC, and quota enforcement.",
        "model": ContentStudioRequestSchema,
        "permission": "execute_ai",
    },
    {
        "name": "get_competitor_network",
        "description": "Return the deterministic competitor network graph backed by grounded facts and shared GPU SKUs (read-only, 0 AI quota).",
        "model": _CompetitorNetworkArgs,
        "permission": "read",
    },
)

_TOOL_BY_NAME: Dict[str, Dict[str, Any]] = {spec["name"]: spec for spec in _TOOL_SPECS}


def _build_tool_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "name": spec["name"],
            "description": spec["description"],
            "inputSchema": _inline_input_schema(spec["model"]),
        }
        for spec in _TOOL_SPECS
    ]


# --- HTTP / JSON-RPC helpers -------------------------------------------------------


def _get_header(headers: Dict[str, str], name: str) -> str:
    target = name.lower()
    for key, val in (headers or {}).items():
        if key.lower() == target:
            return str(val or "").strip()
    return ""


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, list):
        return [_redact_obj(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _redact_obj(v) for k, v in value.items()}
    return value


def _rpc_error_obj(
    req_id: Any,
    code: int,
    message: str,
    data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": redact_credentials(message)}
    if data:
        err["data"] = _redact_obj(data)
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _rpc_result_obj(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _valid_rpc_id(value: Any) -> Any:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _parse_accept_header(accept: str) -> Tuple[bool, bool, bool]:
    """Return (accepts_json, accepts_sse, accepts_wildcard)."""
    raw = (accept or "").strip()
    if not raw:
        return True, False, True
    has_json = False
    has_sse = False
    has_any = False
    for part in raw.split(","):
        pieces = [p.strip().lower() for p in part.split(";") if p.strip()]
        if not pieces:
            continue
        media = pieces[0]
        q_val = 1.0
        for param in pieces[1:]:
            if param.startswith("q="):
                try:
                    q_val = float(param[2:].strip())
                except ValueError:
                    q_val = 0.0
        if q_val <= 0.0:
            continue
        if media == "application/json" or media == "application/*":
            has_json = True
        elif media == "text/event-stream" or media == "text/*":
            has_sse = True
        elif media == "*/*":
            has_any = True
    return has_json, has_sse, has_any


def _format_rpc_http_response(
    payload: Any,
    status: int,
    extra_headers: Dict[str, str],
    accept: str,
) -> Tuple[Any, int, Dict[str, str], str]:
    has_json, has_sse, has_any = _parse_accept_header(accept)
    if has_sse and not has_json:
        encoded = json.dumps(payload, default=str)
        headers = {
            **extra_headers,
            "Cache-Control": "no-cache, no-store, private",
            "X-Accel-Buffering": "no",
        }
        return f"event: message\ndata: {encoded}\n\n", status, headers, "text/event-stream"
    if not has_json and not has_sse and not has_any:
        err = _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "Accept header must include application/json or text/event-stream")
        return err, 406, extra_headers, "application/json"
    return payload, status, extra_headers, "application/json"


def _check_json_nesting_depth(text: str, max_depth: int = MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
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
            if depth > 0:
                depth -= 1


def _has_unpaired_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _validate_parsed_json(root: Any, max_depth: int = MAX_JSON_DEPTH) -> None:
    stack: List[Tuple[Any, int]] = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON nesting depth exceeds maximum of {max_depth}")
        if isinstance(current, str):
            if _has_unpaired_surrogate(current):
                raise ValueError("Unpaired UTF-16 surrogate in JSON string")
        elif isinstance(current, dict):
            for key, val in current.items():
                if isinstance(key, str) and _has_unpaired_surrogate(key):
                    raise ValueError("Unpaired UTF-16 surrogate in JSON key")
                stack.append((val, depth + 1))
        elif isinstance(current, list):
            for item in current:
                stack.append((item, depth + 1))


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Unsupported JSON constant: {token}")


def _parse_json_body(raw_body: bytes, content_type: str) -> Tuple[Any, Optional[Tuple[Dict[str, Any], int]]]:
    if len(raw_body) > MAX_PAYLOAD_BYTES:
        return None, (_rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "Payload exceeds 64KB limit"), 413)
    if raw_body.strip():
        ct_base = (content_type or "").split(";", 1)[0].strip().lower()
        if ct_base != "application/json":
            return None, (_rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "Content-Type must be application/json"), 415)
    else:
        return None, (_rpc_error_obj(None, _JSONRPC_PARSE_ERROR, "Parse error: empty JSON body"), 400)
    try:
        text = raw_body.decode("utf-8", errors="strict")
        _check_json_nesting_depth(text, MAX_JSON_DEPTH)
        parsed = json.loads(text, parse_constant=_reject_json_constant)
        _validate_parsed_json(parsed, MAX_JSON_DEPTH)
        return parsed, None
    except (UnicodeError, ValueError, RecursionError) as exc:
        return None, (_rpc_error_obj(None, _JSONRPC_PARSE_ERROR, f"Parse error: {exc}"), 400)


# --- Internal tool execution helpers -----------------------------------------------


class _ToolRpcFailure(Exception):
    def __init__(
        self,
        code: int,
        message: str,
        *,
        http_status: int = 200,
        data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data
        self.headers = dict(headers or {})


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


@retry_on_locked()
def _lookup_grounded_facts_by_ids(evidence_ids: List[str], tenant_id: str) -> List[Dict[str, Any]]:
    if not evidence_ids:
        return []
    try:
        conn = _get_read_conn()
        if conn is None:
            return []
        try:
            placeholders = ",".join("?" * len(evidence_ids))
            if conn_dialect(conn) == "postgres":
                rows = conn.execute(
                    f"SELECT {_KU_COLUMNS} FROM knowledge_units "
                    f"WHERE tenant_id IN (?, ?) AND is_grounded = TRUE AND id IN ({placeholders})",
                    (GLOBAL_TENANT_ID, tenant_id, *evidence_ids),
                ).fetchall()
                return [_decode_ku_row(r) for r in rows]
            rows = conn.execute(
                f"SELECT {_KU_COLUMNS} FROM knowledge_units "
                f"WHERE tenant_id IN (?, ?) AND (enriched_by != 'legacy_seed' AND source_url IS NOT NULL AND TRIM(source_url) != '') "
                f"AND id IN ({placeholders})",
                (GLOBAL_TENANT_ID, tenant_id, *evidence_ids),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except DB_ERRORS as exc:
        log.exception("[MCP] Failed to query grounded facts by ID")
        raise PersistenceError("Corpus store unavailable") from exc


def _validate_content_studio_text_fields(args: ContentStudioRequestSchema) -> Tuple[str, Dict[str, Any]]:
    goal = validate_prompt(args.goal, max_chars=4000).strip()
    if not goal:
        raise _ToolRpcFailure(_JSONRPC_INVALID_PARAMS, "goal must not be empty", http_status=400)

    dumped = args.model_dump()
    if dumped.get("thread_id") is not None:
        clean_tid = validate_prompt(dumped["thread_id"], max_chars=128).strip()
        dumped["thread_id"] = clean_tid or None

    briefs: List[Dict[str, Any]] = []
    for item in dumped.get("inline_briefs") or []:
        cleaned = dict(item)
        cleaned["title"] = validate_prompt(cleaned["title"], max_chars=200)
        cleaned["content"] = validate_prompt(cleaned["content"], max_chars=2000)
        briefs.append(cleaned)
    dumped["inline_briefs"] = briefs

    dumped["standing_rules"] = [
        validate_prompt(rule, max_chars=1000) for rule in (dumped.get("standing_rules") or [])
    ]

    if dumped.get("custom_persona"):
        cp = dict(dumped["custom_persona"])
        for field in ("label", "tone", "vocabulary_register", "cta_style"):
            if isinstance(cp.get(field), str):
                cp[field] = validate_prompt(cp[field], max_chars=500)
        for list_field in ("anticipated_objections", "forbidden_phrases"):
            if isinstance(cp.get(list_field), list):
                cp[list_field] = [
                    validate_prompt(entry, max_chars=200) if isinstance(entry, str) else entry
                    for entry in cp[list_field]
                ]
        dumped["custom_persona"] = cp

    if dumped.get("voice_rules"):
        vr = dict(dumped["voice_rules"])
        for list_field in ("tone_overrides", "required_terms", "banned_terms"):
            if isinstance(vr.get(list_field), list):
                vr[list_field] = [
                    validate_prompt(entry, max_chars=200) if isinstance(entry, str) else entry
                    for entry in vr[list_field]
                ]
        dumped["voice_rules"] = vr

    return goal, dumped


def _extract_quota_error_details(err_body: Any) -> Tuple[str, Optional[int]]:
    message = "Quota exceeded"
    retry_after: Optional[int] = None
    data: Any = err_body
    if hasattr(err_body, "get_json"):
        data = err_body.get_json(silent=True)
        raw_ra = err_body.headers.get("Retry-After") if hasattr(err_body, "headers") else None
        if raw_ra is not None:
            try:
                retry_after = int(raw_ra)
            except ValueError:
                retry_after = None
    if isinstance(data, dict):
        if isinstance(data.get("message"), str) and data["message"].strip():
            message = data["message"]
        if retry_after is None and isinstance(data.get("retry_after"), int):
            retry_after = data["retry_after"]
    elif isinstance(data, str) and data.strip():
        message = data
    return message, retry_after


def _clear_flask_quota_reservation() -> None:
    try:
        from flask import g, has_request_context

        if has_request_context():
            g.quota_reservation_id = None
    except ImportError:
        return


def _format_validation_details(exc: ValidationError) -> List[Dict[str, Any]]:
    details: List[Dict[str, Any]] = []
    for err in exc.errors()[:12]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        details.append({"field": loc, "message": str(err.get("msg", "Invalid value"))})
    return details


def _tool_result(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
        "structuredContent": payload,
        "isError": False,
    }


def _exec_search_grounded_corpus(
    args: _SearchGroundedCorpusArgs,
    *,
    tenant_id: str,
    target_org: str,
) -> Dict[str, Any]:
    clean_query = validate_prompt(args.query, max_chars=500).strip()
    if not clean_query:
        raise _ToolRpcFailure(_JSONRPC_INVALID_PARAMS, "query must not be empty", http_status=400)
    rows = search_knowledge_units(
        clean_query,
        limit=args.limit,
        sourced_only=True,
        tenant_id=tenant_id,
        target_org=target_org,
    )
    return _tool_result({"query": clean_query, "count": len(rows), "items": rows})


def _exec_recall_social_memory(
    args: _RecallSocialMemoryArgs,
    *,
    tenant_id: str,
) -> Dict[str, Any]:
    clean_query = validate_prompt(args.query, max_chars=500).strip()
    clean_persona = validate_prompt(args.persona_id, max_chars=64).strip().lower() if args.persona_id else None
    if not clean_query:
        return _tool_result({"query": "", "namespaces": [], "memories": [], "standing_rules": [], "count": 0})
    allowed_namespaces = store.readable_namespaces("social", tenant_id=tenant_id)
    allowed_set = set(allowed_namespaces)
    raw_memories = store.search_memories(
        allowed_namespaces,
        query=clean_query,
        limit=args.limit,
        tenant_id=tenant_id,
        persona_id=clean_persona,
    )
    memories = [
        mem for mem in raw_memories
        if mem.get("namespace") in allowed_set and mem.get("tenant_id") == tenant_id
    ]
    raw_rules = store.recall_persona_rules(
        "social",
        persona_id=clean_persona,
        tenant_id=tenant_id,
        limit=args.limit,
    )
    rules = [
        rule for rule in raw_rules
        if rule.get("namespace") in allowed_set and rule.get("tenant_id") == tenant_id
    ]
    return _tool_result({
        "query": clean_query,
        "namespaces": sorted(allowed_set),
        "memories": memories,
        "standing_rules": rules,
        "count": len(memories),
    })


def _exec_verify_content_grounding(
    args: _VerifyContentGroundingArgs,
    *,
    tenant_id: str,
) -> Dict[str, Any]:
    clean_text = clean_invisible_characters(args.text)
    if not clean_text.strip():
        raise _ToolRpcFailure(_JSONRPC_INVALID_PARAMS, "text must not be empty", http_status=400)
    clean_evidence_ids = [
        clean_invisible_characters(eid).strip()[:128]
        for eid in args.evidence_ids
        if clean_invisible_characters(eid).strip()
    ]
    if args.facts is not None:
        active_facts = [
            item.model_dump(exclude_none=True) if isinstance(item, BaseModel) else item
            for item in args.facts[:50]
            if isinstance(item, (dict, BaseModel))
        ]
    elif clean_evidence_ids:
        active_facts = _lookup_grounded_facts_by_ids(clean_evidence_ids, tenant_id=tenant_id)
    else:
        active_facts = []
    retrieved_ids = {str(f.get("id")) for f in active_facts if f.get("id") is not None and str(f.get("id"))}
    valid_ids, invalid_count = (
        verify_citations(clean_evidence_ids, retrieved_ids) if clean_evidence_ids else ([], 0)
    )
    grounding = verify_grounding(
        clean_text,
        active_facts,
        cited_ids=clean_evidence_ids if clean_evidence_ids else None,
    )
    return _tool_result({
        "grounded": bool(grounding.get("grounded", False)) and invalid_count == 0,
        "citation_check": {"valid_ids": valid_ids, "invalid_count": invalid_count},
        "grounding_check": grounding,
    })


def _exec_generate_social_content(
    args: ContentStudioRequestSchema,
    *,
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    client_ip: str,
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
) -> Dict[str, Any]:
    goal, validated = _validate_content_studio_text_fields(args)
    quality_mode = validated["quality_mode"]
    fan_out = int(QUALITY_BUDGETS[quality_mode]["fan_out"])

    quota_err = quota_enforcer(fan_out)
    if quota_err is not None:
        err_body, err_status = quota_err
        message, retry_after = _extract_quota_error_details(err_body)
        extra = {"retry_after": retry_after} if retry_after is not None else None
        extra_hdrs = {"Retry-After": str(retry_after)} if retry_after is not None else {}
        raise _ToolRpcFailure(
            _JSONRPC_QUOTA_EXCEEDED,
            message,
            http_status=err_status,
            data=extra,
            headers=extra_hdrs,
        )

    log.info(
        "[MCP] Executing generate_social_content tenant=%s actor=%s client_ip=%s request_id=%s quality_mode=%s",
        tenant_id,
        actor,
        client_ip,
        request_id,
        quality_mode,
    )
    try:
        with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
            raw_result = run_social_content(
                goal,
                content_type=validated["content_type"],
                audience_persona=validated["audience_persona"],
                custom_persona=validated.get("custom_persona"),
                quality_mode=quality_mode,
                hitl_mode=validated["hitl_mode"],
                thread_id=validated.get("thread_id"),
                provider=settings.DEFAULT_MODEL,
                request_id=request_id,
                tenant_id=tenant_id,
                target_org=target_org,
                target_industry=target_industry,
                created_by=actor,
                created_by_user_id=actor_id,
                voice_rules=validated.get("voice_rules"),
                inline_briefs=validated.get("inline_briefs") or [],
                include_cross_agent_lenses=validated.get("include_cross_agent_lenses") or [],
                standing_rules=validated.get("standing_rules") or [],
                save_standing_rules=bool(validated.get("save_standing_rules", False)),
            )
        try:
            checked = SocialContentResponseSchema.model_validate(raw_result).model_dump()
        except ValidationError as exc:
            log.error("[MCP] Internal output schema mismatch for generate_social_content: %s", exc)
            raise _ToolRpcFailure(
                _JSONRPC_INTERNAL_ERROR,
                "Internal output schema validation failed",
                http_status=500,
            ) from None
        return _tool_result(checked)
    finally:
        res_id = current_quota_reservation()
        if res_id:
            try:
                rate_limiter.release_reservation(res_id)
            except Exception as rel_exc:
                log.warning("[MCP] Failed to release quota reservation %s: %s", res_id, type(rel_exc).__name__)
            finally:
                _clear_flask_quota_reservation()


def _handle_tools_call(
    req_id: Any,
    params: Dict[str, Any],
    *,
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    effective_permissions: frozenset[str],
    client_ip: str,
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
) -> Tuple[Dict[str, Any], int, Dict[str, str]]:
    tool_name = params.get("name")
    if not isinstance(tool_name, str) or tool_name not in _TOOL_BY_NAME:
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, f"Unknown tool: {tool_name!r}"), 200, {}
    spec = _TOOL_BY_NAME[tool_name]
    required_perm = spec["permission"]
    if required_perm not in effective_permissions:
        return (
            _rpc_error_obj(
                req_id,
                _JSONRPC_FORBIDDEN,
                f"Forbidden: missing required permission '{required_perm}'",
                data={"error_code": "forbidden"},
            ),
            403,
            {},
        )

    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, "Tool arguments must be an object"), 200, {}

    try:
        parsed_args = spec["model"].model_validate(arguments)
        if tool_name == "search_grounded_corpus":
            res = _exec_search_grounded_corpus(parsed_args, tenant_id=tenant_id, target_org=target_org)
        elif tool_name == "recall_social_memory":
            res = _exec_recall_social_memory(parsed_args, tenant_id=tenant_id)
        elif tool_name == "verify_content_grounding":
            res = _exec_verify_content_grounding(parsed_args, tenant_id=tenant_id)
        elif tool_name == "generate_social_content":
            res = _exec_generate_social_content(
                parsed_args,
                tenant_id=tenant_id,
                target_org=target_org,
                target_industry=target_industry,
                actor=actor,
                actor_id=actor_id,
                client_ip=client_ip,
                request_id=request_id,
                quota_enforcer=quota_enforcer,
            )
        else:
            network = build_network(target_org=target_org, tenant_id=tenant_id)
            res = _tool_result(network)
        return _rpc_result_obj(req_id, res), 200, {}
    except ValidationError as exc:
        return (
            _rpc_error_obj(
                req_id,
                _JSONRPC_INVALID_PARAMS,
                "Invalid tool arguments",
                data={"details": _format_validation_details(exc)},
            ),
            200,
            {},
        )
    except _ToolRpcFailure as exc:
        return _rpc_error_obj(req_id, exc.code, exc.message, data=exc.data), exc.http_status, exc.headers
    except (UpstreamRateLimitError, GlobalQuotaExhaustedError) as exc:
        retry_after = int(getattr(exc, "retry_after", None) or 60)
        return (
            _rpc_error_obj(
                req_id,
                _JSONRPC_QUOTA_EXCEEDED,
                str(exc),
                data={"error_code": exc.error_code, "retry_after": retry_after},
            ),
            429,
            {"Retry-After": str(retry_after)},
        )
    except PayloadTooLargeError as exc:
        return (
            _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, str(exc), data={"error_code": exc.error_code}),
            413,
            {},
        )
    except PromptInjectionError as exc:
        return (
            _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, str(exc), data={"error_code": exc.error_code}),
            400,
            {},
        )
    except PersistenceError as exc:
        return (
            _rpc_error_obj(req_id, _JSONRPC_SESSION_ERROR, str(exc), data={"error_code": exc.error_code}),
            503,
            {},
        )
    except AppException as exc:
        return (
            _rpc_error_obj(req_id, _JSONRPC_INTERNAL_ERROR, str(exc), data={"error_code": exc.error_code}),
            exc.status_code,
            {},
        )
    except ValueError as exc:
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, str(exc)), 200, {}
    except Exception:
        log.exception("[MCP] Unexpected tool error tool=%s tenant=%s request_id=%s", tool_name, tenant_id, request_id)
        return _rpc_error_obj(req_id, _JSONRPC_INTERNAL_ERROR, "Internal server error"), 500, {}


def _handle_resources_read(req_id: Any, params: Dict[str, Any], *, tenant_id: str) -> Tuple[Dict[str, Any], int]:
    uri = params.get("uri")
    if not isinstance(uri, str) or not uri.strip():
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, "Resource uri must be a non-empty string"), 200
    clean_uri = uri.strip()
    if clean_uri == "assay://corpus/grounded":
        rows = search_knowledge_units("", limit=50, sourced_only=True, tenant_id=tenant_id)
        org_counts: Dict[str, int] = {}
        for row in rows:
            org = str(row.get("organization") or "unknown")
            org_counts[org] = org_counts.get(org, 0) + 1
        summary = {
            "tenant_id": tenant_id,
            "total_returned": len(rows),
            "organizations": dict(sorted(org_counts.items())),
            "items": [
                {
                    "id": row.get("id"),
                    "organization": row.get("organization"),
                    "knowledge_class": row.get("knowledge_class"),
                    "confidence": row.get("confidence"),
                    "source_url": row.get("source_url"),
                    "content": str(row.get("content") or "")[:400],
                }
                for row in rows
            ],
        }
        return _rpc_result_obj(req_id, {
            "contents": [{"uri": clean_uri, "mimeType": "application/json", "text": json.dumps(summary, default=str)}]
        }), 200
    if clean_uri == "assay://content/personas":
        payload = {
            "personas": {pid: profile.model_dump() for pid, profile in PERSONA_PROFILES.items()},
        }
        return _rpc_result_obj(req_id, {
            "contents": [{"uri": clean_uri, "mimeType": "application/json", "text": json.dumps(payload, default=str)}]
        }), 200
    return _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, f"Unknown resource URI: {clean_uri}"), 200


def _dispatch_single_message(
    message: Any,
    *,
    session_id: str,
    tenant_id: str,
    target_org: str,
    target_industry: str,
    actor: str,
    actor_id: Optional[str],
    role: str,
    effective_permissions: frozenset[str],
    client_ip: str,
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
    in_batch: bool = False,
) -> Tuple[Optional[Dict[str, Any]], int, Dict[str, str]]:
    if not isinstance(message, dict):
        return _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "JSON-RPC message must be an object"), 400, {}
    has_id = "id" in message
    req_id = _valid_rpc_id(message.get("id")) if has_id else None
    if message.get("jsonrpc") != "2.0":
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_REQUEST, "jsonrpc must equal '2.0'"), 400, {}
    method = message.get("method")
    if not isinstance(method, str) or not method.strip():
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_REQUEST, "method must be a non-empty string"), 400, {}
    params_raw = message.get("params")
    if params_raw is None:
        params: Dict[str, Any] = {}
    elif isinstance(params_raw, dict):
        params = params_raw
    else:
        return _rpc_error_obj(req_id, _JSONRPC_INVALID_PARAMS, "params must be an object"), 200, {}

    if method == "initialize":
        if in_batch:
            return _rpc_error_obj(req_id, _JSONRPC_INVALID_REQUEST, "initialize is not allowed inside a batch"), 400, {}
        requested = params.get("protocolVersion")
        negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSION
        new_sid = mcp_session_store.create(tenant_id=tenant_id, protocol_version=negotiated)
        log.info(
            "[MCP] Initialized session tenant=%s role=%s protocol=%s request_id=%s",
            tenant_id,
            role,
            negotiated,
            request_id,
        )
        return (
            _rpc_result_obj(req_id, {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }),
            200,
            {"Mcp-Session-Id": new_sid, "MCP-Protocol-Version": negotiated},
        )

    if session_id and mcp_session_store.get(session_id, tenant_id=tenant_id) is None:
        return _rpc_error_obj(req_id, _JSONRPC_SESSION_ERROR, "Session not found"), 404, {}

    if method == "notifications/initialized":
        if has_id:
            return (
                _rpc_error_obj(req_id, _JSONRPC_INVALID_REQUEST, "notifications/initialized must not include an id"),
                400,
                {},
            )
        return None, 202, {}
    if not has_id:
        return None, 202, {}
    if method == "ping":
        return _rpc_result_obj(req_id, {}), 200, {}
    if method in ("tools/list", "resources/list", "resources/read"):
        if "read" not in effective_permissions:
            return (
                _rpc_error_obj(req_id, _JSONRPC_FORBIDDEN, "Forbidden: missing required permission 'read'", data={"error_code": "forbidden"}),
                403,
                {},
            )
        if method == "tools/list":
            return _rpc_result_obj(req_id, {"tools": _build_tool_definitions()}), 200, {}
        if method == "resources/list":
            return (
                _rpc_result_obj(req_id, {
                    "resources": [
                        {
                            "uri": "assay://corpus/grounded",
                            "name": "Grounded Corpus Summary",
                            "description": "Tenant-scoped grounded competitor and market facts.",
                            "mimeType": "application/json",
                        },
                        {
                            "uri": "assay://content/personas",
                            "name": "Content Studio Audience Personas",
                            "description": "Canonical audience persona profiles used by Social & Content Studio.",
                            "mimeType": "application/json",
                        },
                    ]
                }),
                200,
                {},
            )
        body, status = _handle_resources_read(req_id, params, tenant_id=tenant_id)
        return body, status, {}

    if method == "tools/call":
        body, status, tool_headers = _handle_tools_call(
            req_id,
            params,
            tenant_id=tenant_id,
            target_org=target_org,
            target_industry=target_industry,
            actor=actor,
            actor_id=actor_id,
            effective_permissions=effective_permissions,
            client_ip=client_ip,
            request_id=request_id,
            quota_enforcer=quota_enforcer,
        )
        return body, status, tool_headers

    return _rpc_error_obj(req_id, _JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}"), 200, {}


def _validate_batch_preconditions(batch: List[Any]) -> Optional[Tuple[Dict[str, Any], int]]:
    if not batch:
        return _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "Batch array must not be empty"), 400
    if len(batch) > MAX_BATCH_SIZE:
        return (
            _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, f"Batch size exceeds maximum of {MAX_BATCH_SIZE}"),
            400,
        )
    for item in batch:
        if not isinstance(item, dict):
            return _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "Every batch item must be a JSON-RPC object"), 400
        method = item.get("method")
        if method == "initialize":
            return _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, "initialize cannot be batched"), 400
        if method == "tools/call":
            params = item.get("params")
            if isinstance(params, dict) and params.get("name") in AI_TOOL_NAMES:
                return (
                    _rpc_error_obj(
                        _valid_rpc_id(item.get("id")),
                        _JSONRPC_INVALID_REQUEST,
                        "AI tool generate_social_content is forbidden in batch requests",
                    ),
                    400,
                )
    return None


# --- Public Streamable HTTP handlers -----------------------------------------------


def handle_mcp_post(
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
    role: str,
    effective_permissions: frozenset[str],
    client_ip: str,
    request_id: Optional[str],
    quota_enforcer: Callable[[int], Optional[Tuple[Any, int]]],
) -> Tuple[Any, int, Dict[str, str], str]:
    """Handle HTTP POST on the MCP Streamable HTTP endpoint."""
    proto_hdr = _get_header(headers, "MCP-Protocol-Version")
    if proto_hdr and proto_hdr not in SUPPORTED_PROTOCOL_VERSIONS:
        err = _rpc_error_obj(None, _JSONRPC_INVALID_REQUEST, f"Unsupported MCP-Protocol-Version: {proto_hdr}")
        return _format_rpc_http_response(err, 400, {}, accept)

    parsed, parse_err = _parse_json_body(raw_body, content_type)
    if parse_err is not None:
        err_body, err_status = parse_err
        return _format_rpc_http_response(err_body, err_status, {}, accept)

    session_id = _get_header(headers, "Mcp-Session-Id")
    if isinstance(parsed, list):
        sess_rec = mcp_session_store.get(session_id, tenant_id=tenant_id) if session_id else None
        if session_id and sess_rec is None:
            err = _rpc_error_obj(None, _JSONRPC_SESSION_ERROR, "Session not found")
            return _format_rpc_http_response(err, 404, {}, accept)
        effective_proto = proto_hdr or (sess_rec or {}).get("protocol_version") or MCP_PROTOCOL_VERSION
        if effective_proto == "2025-06-18":
            err = _rpc_error_obj(
                None,
                _JSONRPC_INVALID_REQUEST,
                "JSON-RPC batch arrays are not supported under MCP-Protocol-Version 2025-06-18",
            )
            return _format_rpc_http_response(err, 400, {}, accept)
        batch_err = _validate_batch_preconditions(parsed)
        if batch_err is not None:
            return _format_rpc_http_response(batch_err[0], batch_err[1], {}, accept)
        responses: List[Dict[str, Any]] = []
        for item in parsed:
            resp_obj, _resp_status, _ = _dispatch_single_message(
                item,
                session_id=session_id,
                tenant_id=tenant_id,
                target_org=target_org,
                target_industry=target_industry,
                actor=actor,
                actor_id=actor_id,
                role=role,
                effective_permissions=effective_permissions,
                client_ip=client_ip,
                request_id=request_id,
                quota_enforcer=quota_enforcer,
                in_batch=True,
            )
            if resp_obj is not None:
                responses.append(resp_obj)
        if not responses:
            return "", 202, {}, "text/plain"
        extra = {"Mcp-Session-Id": session_id} if session_id else {}
        return _format_rpc_http_response(responses, 200, extra, accept)

    resp_obj, resp_status, extra_headers = _dispatch_single_message(
        parsed,
        session_id=session_id,
        tenant_id=tenant_id,
        target_org=target_org,
        target_industry=target_industry,
        actor=actor,
        actor_id=actor_id,
        role=role,
        effective_permissions=effective_permissions,
        client_ip=client_ip,
        request_id=request_id,
        quota_enforcer=quota_enforcer,
    )
    if resp_obj is None:
        return "", resp_status, extra_headers, "text/plain"
    if session_id and "Mcp-Session-Id" not in extra_headers and resp_status != 404:
        extra_headers = {**extra_headers, "Mcp-Session-Id": session_id}
    return _format_rpc_http_response(resp_obj, resp_status, extra_headers, accept)


def handle_mcp_get(
    headers: Dict[str, str],
    *,
    tenant_id: str,
) -> Tuple[Any, int, Dict[str, str], str]:
    """Handle HTTP GET on the MCP endpoint without holding or EOF-looping SSE streams."""
    session_id = _get_header(headers, "Mcp-Session-Id")
    if session_id and mcp_session_store.get(session_id, tenant_id=tenant_id) is None:
        return _rpc_error_obj(None, _JSONRPC_SESSION_ERROR, "Session not found"), 404, {}, "application/json"
    return (
        _rpc_error_obj(
            None,
            _JSONRPC_INVALID_REQUEST,
            "Method Not Allowed: standalone SSE GET streams are disabled; use POST or DELETE",
        ),
        405,
        {"Allow": "POST, DELETE"},
        "application/json",
    )


def handle_mcp_delete(
    headers: Dict[str, str],
    *,
    tenant_id: str,
) -> Tuple[Any, int, Dict[str, str], str]:
    """Terminate a tenant-owned MCP session."""
    session_id = _get_header(headers, "Mcp-Session-Id")
    if not session_id or not mcp_session_store.delete(session_id, tenant_id=tenant_id):
        return _rpc_error_obj(None, _JSONRPC_SESSION_ERROR, "Session not found"), 404, {}, "application/json"
    return "", 204, {}, "text/plain"
