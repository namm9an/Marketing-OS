"""
Transactional SQLite-Backed Idempotency-Key Store (IETF draft semantics).
"""

import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, Optional, Tuple

from app.core.exceptions import ConflictError, PersistenceError, RequestValidationError
from app.db.backend import DB_ERRORS, DB_INTEGRITY_ERRORS, safe_json_loads
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback as _safe_rollback
from app.db.redis_client import REDIS_ERRORS, get_redis_client, is_redis_enabled
from app.services.llm_service import redact_credentials

log = logging.getLogger(__name__)

_LUA_IDEM_BEGIN = """
local key = KEYS[1]
local req_hash = ARGV[1]
local raw = redis.call('GET', key)
if raw then
  local obj = cjson.decode(raw)
  if obj.request_hash ~= req_hash then
    return {'conflict_hash', ''}
  end
  if obj.state == 'in_progress' then
    return {'conflict_in_progress', ''}
  end
  return {'replay', raw}
end
local val = cjson.encode({request_hash = req_hash, state = 'in_progress'})
redis.call('SET', key, val, 'EX', 300)
return {'execute', ''}
"""

_LUA_IDEM_ABORT = """
local key = KEYS[1]
local expected_hash = ARGV[1] or ''
local raw = redis.call('GET', key)
if raw then
  local obj = cjson.decode(raw)
  if obj.state == 'in_progress' and (expected_hash == '' or obj.request_hash == expected_hash) then
    redis.call('DEL', key)
    return 1
  end
end
return 0
"""

_LUA_IDEM_COMPLETE = """
local key = KEYS[1]
local status_code = tonumber(ARGV[1])
local resp_json = ARGV[2]
local ttl = tonumber(ARGV[3])
local expected_hash = ARGV[4] or ''
local raw = redis.call('GET', key)
if not raw then
  return 0
end
local obj = cjson.decode(raw)
if obj.state ~= 'in_progress' then
  return 0
end
if expected_hash ~= '' and obj.request_hash ~= expected_hash then
  return 0
end
local req_hash = obj.request_hash or ''
if req_hash == '' then
  return 0
end
local val = cjson.encode({request_hash = req_hash, state = 'completed', status_code = status_code, response_json = resp_json})
redis.call('SET', key, val, 'EX', ttl)
return 1
"""

_IDEM_KEY_RE = re.compile(r"^[\x21-\x7E]{1,128}$")


def parse_idempotency_key(raw: Optional[str]) -> Optional[str]:
    """Validate optional Idempotency-Key header (printable ASCII, 1..128 chars)."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if not _IDEM_KEY_RE.fullmatch(cleaned):
        raise RequestValidationError("Idempotency-Key must be 1-128 printable ASCII characters.")
    return cleaned


def hash_request_payload(payload: Any) -> str:
    """Compute canonical SHA-256 fingerprint of a validated request payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_obj(v) for v in value]
    return value


class IdempotencyStore:
    """Multi-process-safe store for Idempotency-Key deduplication (Redis 7 or SQL)."""

    @staticmethod
    def _redis_key(tenant_id: str, user_scope: str, route_key: str, idem_key: str) -> str:
        digest = hashlib.sha256(f"{tenant_id}|{user_scope}|{route_key}|{idem_key}".encode("utf-8")).hexdigest()
        return f"assay:idem:{digest}"

    @retry_on_locked()
    def _begin_db(
        self,
        tenant_id: str,
        user_scope: str,
        route_key: str,
        idem_key: str,
        request_hash: str,
        now: float,
        ttl_seconds: int,
    ) -> Tuple[str, Optional[Tuple[int, Dict[str, Any]]]]:
        init_db()
        conn = get_connection(timeout=10.0)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM idempotency_keys WHERE expires_at <= ? OR (state = 'in_progress' AND created_at <= ?)",
                (now, now - 300.0),
            )
            row = conn.execute(
                "SELECT request_hash, state, status_code, response_json FROM idempotency_keys "
                "WHERE tenant_id = ? AND user_scope = ? AND route_key = ? AND idem_key = ?",
                (tenant_id, user_scope, route_key, idem_key),
            ).fetchone()
            if row is not None:
                conn.execute("COMMIT")
                if row["request_hash"] != request_hash:
                    raise ConflictError("Idempotency-Key already used with a different request payload.")
                if row["state"] == "in_progress":
                    raise ConflictError("A request with this Idempotency-Key is currently in progress.")
                return "replay", (int(row["status_code"] or 200), safe_json_loads(row["response_json"], {}))

            try:
                conn.execute(
                    "INSERT INTO idempotency_keys "
                    "(tenant_id, user_scope, route_key, idem_key, request_hash, state, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, 'in_progress', ?, ?)",
                    (tenant_id, user_scope, route_key, idem_key, request_hash, now, now + ttl_seconds),
                )
            except DB_INTEGRITY_ERRORS:
                _safe_rollback(conn)
                raise ConflictError("A request with this Idempotency-Key is currently in progress.") from None
            conn.execute("COMMIT")
            return "execute", None
        except ConflictError:
            raise
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def begin(
        self,
        tenant_id: str,
        user_scope: str,
        route_key: str,
        idem_key: str,
        request_hash: str,
        *,
        ttl_seconds: int = 86400,
    ) -> Tuple[str, Optional[Tuple[int, Dict[str, Any]]]]:
        if is_redis_enabled():
            try:
                client = get_redis_client()
                res = client.eval(
                    _LUA_IDEM_BEGIN,
                    1,
                    self._redis_key(tenant_id, user_scope, route_key, idem_key),
                    request_hash,
                )
                status = str(res[0])
                if status == "conflict_hash":
                    raise ConflictError("Idempotency-Key already used with a different request payload.")
                if status == "conflict_in_progress":
                    raise ConflictError("A request with this Idempotency-Key is currently in progress.")
                if status == "replay":
                    obj = json.loads(res[1])
                    return "replay", (int(obj.get("status_code") or 200), safe_json_loads(obj.get("response_json"), {}))
                return "execute", None
            except ConflictError:
                raise
            except REDIS_ERRORS as exc:
                log.exception("Idempotency begin failed due to Redis error")
                raise PersistenceError("Idempotency store unavailable") from exc
        try:
            return self._begin_db(
                tenant_id, user_scope, route_key, idem_key, request_hash, time.time(), ttl_seconds
            )
        except DB_ERRORS as exc:
            log.exception("Idempotency begin failed due to database error")
            raise PersistenceError("Idempotency store unavailable") from exc

    @retry_on_locked()
    def _complete_db(
        self,
        tenant_id: str,
        user_scope: str,
        route_key: str,
        idem_key: str,
        status_code: int,
        payload_json: str,
        request_hash: Optional[str] = None,
    ) -> None:
        init_db()
        conn = get_connection(timeout=10.0)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            if request_hash:
                conn.execute(
                    "UPDATE idempotency_keys SET state = 'completed', status_code = ?, response_json = ? "
                    "WHERE tenant_id = ? AND user_scope = ? AND route_key = ? AND idem_key = ? "
                    "AND state = 'in_progress' AND request_hash = ?",
                    (int(status_code), payload_json, tenant_id, user_scope, route_key, idem_key, request_hash),
                )
            else:
                conn.execute(
                    "UPDATE idempotency_keys SET state = 'completed', status_code = ?, response_json = ? "
                    "WHERE tenant_id = ? AND user_scope = ? AND route_key = ? AND idem_key = ? "
                    "AND state = 'in_progress'",
                    (int(status_code), payload_json, tenant_id, user_scope, route_key, idem_key),
                )
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def complete(
        self,
        tenant_id: str,
        user_scope: str,
        route_key: str,
        idem_key: str,
        status_code: int,
        payload: Dict[str, Any],
        *,
        request_hash: Optional[str] = None,
        ttl_seconds: int = 86400,
    ) -> None:
        encoded = json.dumps(_redact_obj(payload), ensure_ascii=False)
        if is_redis_enabled():
            try:
                client = get_redis_client()
                client.eval(
                    _LUA_IDEM_COMPLETE,
                    1,
                    self._redis_key(tenant_id, user_scope, route_key, idem_key),
                    str(int(status_code)),
                    encoded,
                    str(max(1, int(ttl_seconds))),
                    request_hash or "",
                )
                return
            except REDIS_ERRORS:
                log.exception("Idempotency complete failed in Redis; aborting in_progress lock")
                self.abort(tenant_id, user_scope, route_key, idem_key, request_hash=request_hash)
                return
        try:
            self._complete_db(tenant_id, user_scope, route_key, idem_key, status_code, encoded, request_hash=request_hash)
        except DB_ERRORS:
            log.exception("Idempotency complete failed; aborting in_progress lock and returning response")
            self.abort(tenant_id, user_scope, route_key, idem_key, request_hash=request_hash)

    @retry_on_locked()
    def _abort_db(
        self,
        tenant_id: str,
        user_scope: str,
        route_key: str,
        idem_key: str,
        request_hash: Optional[str] = None,
    ) -> None:
        init_db()
        conn = get_connection(timeout=10.0)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            if request_hash:
                conn.execute(
                    "DELETE FROM idempotency_keys "
                    "WHERE tenant_id = ? AND user_scope = ? AND route_key = ? AND idem_key = ? "
                    "AND state = 'in_progress' AND request_hash = ?",
                    (tenant_id, user_scope, route_key, idem_key, request_hash),
                )
            else:
                conn.execute(
                    "DELETE FROM idempotency_keys "
                    "WHERE tenant_id = ? AND user_scope = ? AND route_key = ? AND idem_key = ? AND state = 'in_progress'",
                    (tenant_id, user_scope, route_key, idem_key),
                )
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def abort(
        self,
        tenant_id: str,
        user_scope: str,
        route_key: str,
        idem_key: str,
        *,
        request_hash: Optional[str] = None,
    ) -> None:
        if is_redis_enabled():
            try:
                client = get_redis_client()
                client.eval(
                    _LUA_IDEM_ABORT,
                    1,
                    self._redis_key(tenant_id, user_scope, route_key, idem_key),
                    request_hash or "",
                )
            except REDIS_ERRORS:
                log.exception("Idempotency abort failed in Redis")
            return
        try:
            self._abort_db(tenant_id, user_scope, route_key, idem_key, request_hash=request_hash)
        except DB_ERRORS:
            log.exception("Idempotency abort failed")

    @retry_on_locked()
    def reset(self) -> None:
        if is_redis_enabled():
            client = get_redis_client()
            for key in list(client.scan_iter(match="assay:idem:*")):
                client.delete(key)
            return
        init_db()
        conn = get_connection(timeout=10.0)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM idempotency_keys")
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()


idempotency_store = IdempotencyStore()
