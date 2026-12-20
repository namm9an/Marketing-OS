"""
Transactional SQLite-Backed Idempotency-Key Store (IETF draft semantics).
"""

import hashlib
import json
import logging
import re
import sqlite3
import time
from typing import Any, Dict, Optional, Tuple

from app.core.exceptions import ConflictError, PersistenceError, RequestValidationError
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback as _safe_rollback
from app.services.llm_service import redact_credentials

log = logging.getLogger(__name__)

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
    """Multi-process-safe SQLite store for Idempotency-Key deduplication."""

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
                return "replay", (int(row["status_code"] or 200), json.loads(row["response_json"] or "{}"))

            conn.execute(
                "INSERT INTO idempotency_keys "
                "(tenant_id, user_scope, route_key, idem_key, request_hash, state, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, 'in_progress', ?, ?)",
                (tenant_id, user_scope, route_key, idem_key, request_hash, now, now + ttl_seconds),
            )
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
        try:
            return self._begin_db(
                tenant_id, user_scope, route_key, idem_key, request_hash, time.time(), ttl_seconds
            )
        except sqlite3.Error as exc:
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
    ) -> None:
        init_db()
        conn = get_connection(timeout=10.0)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE idempotency_keys SET state = 'completed', status_code = ?, response_json = ? "
                "WHERE tenant_id = ? AND user_scope = ? AND route_key = ? AND idem_key = ?",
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
    ) -> None:
        encoded = json.dumps(_redact_obj(payload), ensure_ascii=False)
        try:
            self._complete_db(tenant_id, user_scope, route_key, idem_key, status_code, encoded)
        except sqlite3.Error:
            log.exception("Idempotency complete failed; aborting in_progress lock and returning response")
            self.abort(tenant_id, user_scope, route_key, idem_key)

    @retry_on_locked()
    def _abort_db(self, tenant_id: str, user_scope: str, route_key: str, idem_key: str) -> None:
        init_db()
        conn = get_connection(timeout=10.0)
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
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

    def abort(self, tenant_id: str, user_scope: str, route_key: str, idem_key: str) -> None:
        try:
            self._abort_db(tenant_id, user_scope, route_key, idem_key)
        except sqlite3.Error:
            log.exception("Idempotency abort failed")

    @retry_on_locked()
    def reset(self) -> None:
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
