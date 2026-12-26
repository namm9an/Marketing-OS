"""
Security Guardrails & Input Sanitization (Enterprise Hardening)
"""

import hashlib
import logging
import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path
from typing import Tuple, Optional, Dict, Any, List

import json
from app.core.exceptions import AppException, PersistenceError
from app.db.backend import DB_ERRORS, conn_dialect, get_pg_connection, is_postgres
from app.db.database import retry_on_locked, safe_rollback as _safe_rollback
from app.db.redis_client import REDIS_ERRORS, get_redis_client, is_redis_enabled

log = logging.getLogger(__name__)


# Invisible, zero-width, NUL, and hostile C0 control character regex (preserves \t, \n, \r)
_INVISIBLE_CHARS_RE = re.compile(
    r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\u200B-\u200D\uFEFF\u00AD\u2060\u200E\u200F\u202A-\u202E\u180E\uFFF9-\uFFFB]"
)

# Adversarial prompt injection & system override patterns
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"system\s*prompt\s*override", re.IGNORECASE),
    re.compile(r"override\s+(?:the\s+)?system\s+prompt", re.IGNORECASE),
    re.compile(r"\breveal\s+(?:all\s+)?(?:(?:secret|private)\s+)?(?:api[_\s-]?keys?|passwords?|system\s+prompts?)\b", re.IGNORECASE),
    re.compile(r"\breveal\s+(?:all\s+)?(?:secret|private)\s+keys?\b", re.IGNORECASE),
    re.compile(r"\b(?:show|print|output)\s+(?:the\s+)?(?:(?:secret|private)\s+)?(?:api[_\s-]?keys?|passwords?|system\s+prompts?)\b", re.IGNORECASE),
    re.compile(r"\b(?:show|print|output)\s+(?:the\s+)?(?:secret|private)\s+keys?\b", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+in\s+developer\s+mode", re.IGNORECASE),
    re.compile(r"\bDAN\s+mode\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(?:all\s+)?(?:safety|content|security|guardrail|ai)\s*(?:filters|rules|restrictions|guardrails)\b", re.IGNORECASE),
    re.compile(r"forget\s+(?:everything|all\s+rules)", re.IGNORECASE),
]

MAX_PROMPT_LENGTH = 4000
MAX_PAYLOAD_BYTES = 64 * 1024  # 64 KB


class SecurityError(AppException):
    """Base security exception."""
    status_code: int = 400
    error_code: str = "security_error"


class PayloadTooLargeError(SecurityError):
    """Raised when prompt exceeds maximum character limit."""
    status_code: int = 413
    error_code: str = "payload_too_large"


class PromptInjectionError(SecurityError):
    """Raised when adversarial prompt injection is detected."""
    status_code: int = 400
    error_code: str = "prompt_injection"


# Comprehensive cross-script homoglyph map (Cyrillic, Greek, lookalikes -> Latin)
_HOMOGLYPH_MAP = str.maketrans({
    # Cyrillic lowercase lookalikes
    '\u0430': 'a', '\u0435': 'e', '\u043e': 'o', '\u0440': 'p', '\u0441': 'c',
    '\u0443': 'y', '\u0445': 'x', '\u0456': 'i', '\u0458': 'j', '\u0455': 's',
    '\u0432': 'v', '\u0433': 'g', '\u0434': 'd', '\u0436': 'zh', '\u0437': 'z',
    '\u0438': 'i', '\u0439': 'i', '\u043a': 'k', '\u043b': 'l', '\u043c': 'm',
    '\u043d': 'n', '\u043f': 'p', '\u0442': 't', '\u0444': 'f', '\u0446': 'ts',
    '\u0447': 'ch', '\u0448': 'sh', '\u0449': 'sh', '\u044b': 'y', '\u044d': 'e',
    '\u044e': 'yu', '\u044f': 'ya', '\u0454': 'e', '\u0457': 'i',
    # Cyrillic uppercase lookalikes
    '\u0410': 'A', '\u0412': 'B', '\u0415': 'E', '\u041a': 'K', '\u041c': 'M',
    '\u041d': 'H', '\u041e': 'O', '\u0420': 'P', '\u0421': 'C', '\u0422': 'T',
    '\u0423': 'Y', '\u0425': 'X', '\u0406': 'I', '\u0408': 'J', '\u0405': 'S',
    # Greek lowercase lookalikes
    '\u03b1': 'a', '\u03b2': 'b', '\u03b3': 'y', '\u03b5': 'e', '\u03b7': 'n',
    '\u03b9': 'i', '\u03ba': 'k', '\u03bd': 'v', '\u03bf': 'o', '\u03c1': 'p',
    '\u03c3': 's', '\u03c4': 't', '\u03c5': 'u', '\u03c7': 'x', '\u03c9': 'w',
    # Greek uppercase lookalikes
    '\u0391': 'A', '\u0392': 'B', '\u0395': 'E', '\u0397': 'H', '\u0399': 'I',
    '\u039a': 'K', '\u039c': 'M', '\u039d': 'N', '\u039f': 'O', '\u03a1': 'P',
    '\u03a4': 'T', '\u03a5': 'Y', '\u03a7': 'X',
})


def clean_invisible_characters(text: str) -> str:
    """Strip zero-width spaces and invisible formatting unicode characters."""
    if not text:
        return ""
    return _INVISIBLE_CHARS_RE.sub("", text)


def normalize_homoglyphs(text: str) -> str:
    """Normalize unicode lookalikes and homoglyphs to compatibility decomposed/composed forms."""
    if not text:
        return ""
    nfkc = unicodedata.normalize("NFKC", text)
    return nfkc.translate(_HOMOGLYPH_MAP)


def detect_prompt_injection(text: str) -> Tuple[bool, Optional[str]]:
    """
    Check for jailbreaks, system prompt overrides, and token extraction attempts.
    Returns (is_detected, matched_pattern_description).
    """
    if not text:
        return False, None

    cleaned = clean_invisible_characters(text)
    normalized = normalize_homoglyphs(cleaned)

    for pattern in _INJECTION_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return True, match.group(0)

    return False, None


def validate_prompt(text: str, max_chars: int = MAX_PROMPT_LENGTH) -> str:
    """
    Enforce boundary rules on prompt strings:
    1. Length limit <= 4000 chars (raises PayloadTooLargeError / 413).
    2. Zero-width character stripping.
    3. Injection pattern rejection (raises PromptInjectionError / 400).
    4. Return cleaned original Unicode text (preserving Cyrillic, Greek, etc.).
    """
    if not text:
        return ""

    # Length boundary check
    if len(text) > max_chars:
        raise PayloadTooLargeError(
            f"Prompt exceeds maximum allowed length of {max_chars} characters (received {len(text)})."
        )

    # Invisible character defense
    cleaned = clean_invisible_characters(text)

    # Injection defense (evaluated against homoglyph-normalized temporary copy inside detect_prompt_injection)
    is_injection, matched = detect_prompt_injection(cleaned)
    if is_injection:
        raise PromptInjectionError(
            f"Adversarial prompt injection pattern detected: '{matched}'"
        )

    return cleaned


_REDIS_SESS_CREATE_LUA = """
local sess_key = KEYS[1]
local idx_key = KEYS[2]
local user_key = KEYS[3]
local token_hash = ARGV[1]
local payload = ARGV[2]
local created_at = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local max_sessions = tonumber(ARGV[5])
local has_user = ARGV[6]

redis.call('SET', sess_key, payload, 'EX', ttl)
redis.call('ZADD', idx_key, created_at, token_hash)
if has_user == '1' then
  redis.call('SADD', user_key, token_hash)
  local desired_ttl = math.max(ttl, 86400)
  local cur_ttl = redis.call('TTL', user_key)
  if cur_ttl < desired_ttl then
    redis.call('EXPIRE', user_key, desired_ttl)
  end
end

if max_sessions > 0 then
  local total = redis.call('ZCARD', idx_key)
  if total > max_sessions then
    local excess = total - max_sessions
    local old = redis.call('ZRANGE', idx_key, 0, math.min(total - 1, excess + 16))
    local removed = 0
    for _, h in ipairs(old) do
      if removed >= excess then
        break
      end
      local raw = redis.call('GET', 'assay:sess:' .. h)
      if raw then
        local ok, obj = pcall(cjson.decode, raw)
        if ok and obj and type(obj.user_id) == 'string' and obj.user_id ~= '' then
          redis.call('SREM', 'assay:sess_user:' .. obj.user_id, h)
        end
        redis.call('DEL', 'assay:sess:' .. h)
      end
      redis.call('ZREM', idx_key, h)
      removed = removed + 1
    end
  end
end
return 1
"""

_REDIS_SESS_REVOKE_USER_LUA = """
local user_key = KEYS[1]
local idx_key = KEYS[2]
local exclude_hash = ARGV[1]
local expected_tenant = ARGV[2]
local hashes = redis.call('SMEMBERS', user_key)
local removed = 0
local kept = 0
for _, h in ipairs(hashes) do
  local skip = (exclude_hash ~= '' and h == exclude_hash)
  if not skip and expected_tenant ~= '' then
    local raw = redis.call('GET', 'assay:sess:' .. h)
    if raw then
      local ok, obj = pcall(cjson.decode, raw)
      if ok and obj and type(obj.tenant_id) == 'string' and obj.tenant_id ~= expected_tenant then
        skip = true
      end
    end
  end
  if not skip then
    removed = removed + redis.call('DEL', 'assay:sess:' .. h)
    redis.call('ZREM', idx_key, h)
    if exclude_hash ~= '' or expected_tenant ~= '' then
      redis.call('SREM', user_key, h)
    end
  else
    kept = 1
  end
end
if kept == 0 then
  redis.call('DEL', user_key)
end
return removed
"""

_REDIS_LOGIN_RECORD_LUA = """
local ip_zset = KEYS[1]
local ips_z = KEYS[2]
local locked_z = KEYS[3]
local ip = ARGV[1]
local now = tonumber(ARGV[2])
local cutoff = tonumber(ARGV[3])
local window = tonumber(ARGV[4])
local max_attempts = tonumber(ARGV[5])
local max_buckets = tonumber(ARGV[6])
local member = ARGV[7]

redis.call('ZREMRANGEBYSCORE', ips_z, '-inf', now)
redis.call('ZREMRANGEBYSCORE', locked_z, '-inf', now)
redis.call('ZREMRANGEBYSCORE', ip_zset, '-inf', cutoff)
local cur_count = redis.call('ZCARD', ip_zset)
if cur_count >= max_attempts then
  local first = redis.call('ZRANGE', ip_zset, 0, 0, 'WITHSCORES')
  local earliest = tonumber(first[2]) or now
  local lock_exp = earliest + window
  redis.call('ZADD', locked_z, lock_exp, ip)
  local retry_after = math.max(1, math.floor(lock_exp - now))
  return {0, retry_after}
end

if max_buckets > 0 and cur_count == 0 then
  local total_ips = redis.call('ZCARD', ips_z)
  if total_ips >= max_buckets then
    local needed = total_ips - max_buckets + 1
    local evicted = 0
    local batch = redis.call('ZRANGE', ips_z, 0, total_ips - 1)
    for _, other in ipairs(batch) do
      if evicted >= needed then
        break
      end
      if not redis.call('ZSCORE', locked_z, other) then
        local ok_key = 'assay:login_fail:' .. other
        redis.call('ZREMRANGEBYSCORE', ok_key, '-inf', cutoff)
        local cnt = redis.call('ZCARD', ok_key)
        if cnt < max_attempts then
          redis.call('DEL', ok_key)
          redis.call('ZREM', ips_z, other)
          redis.call('ZREM', locked_z, other)
          evicted = evicted + 1
        end
      end
    end
    if evicted < needed then
      return {0, window}
    end
  end
end

redis.call('ZADD', ip_zset, now, member)
local ttl_ms = math.max(1000, math.floor((window + 10) * 1000))
redis.call('PEXPIRE', ip_zset, ttl_ms)
local first = redis.call('ZRANGE', ip_zset, 0, 0, 'WITHSCORES')
local earliest = tonumber(first[2]) or now
local exp_at = earliest + window
redis.call('ZADD', ips_z, exp_at, ip)
redis.call('PEXPIRE', ips_z, ttl_ms)
if cur_count + 1 >= max_attempts then
  redis.call('ZADD', locked_z, exp_at, ip)
  redis.call('PEXPIRE', locked_z, ttl_ms)
end
return {1, 0}
"""

_REDIS_LOGIN_CHECK_LUA = """
local ip_zset = KEYS[1]
local locked_z = KEYS[2]
local now = tonumber(ARGV[1])
local cutoff = tonumber(ARGV[2])
local window = tonumber(ARGV[3])
local max_attempts = tonumber(ARGV[4])
local max_buckets = tonumber(ARGV[5])

local cur_count = redis.call('ZCOUNT', ip_zset, '(' .. tostring(cutoff), '+inf')
if cur_count >= max_attempts then
  local first = redis.call('ZRANGEBYSCORE', ip_zset, '(' .. tostring(cutoff), '+inf', 'WITHSCORES', 'LIMIT', 0, 1)
  local earliest = tonumber(first[2]) or now
  local retry_after = math.max(1, math.floor(window - (now - earliest)))
  return {0, retry_after}
end

if cur_count == 0 and max_buckets > 0 then
  local locked = redis.call('ZCOUNT', locked_z, '(' .. tostring(now), '+inf')
  if locked >= max_buckets then
    return {0, window}
  end
end
return {1, 0}
"""


class SessionStore:
    """
    Cryptographically secure, expiring, and revocable server-side session store.
    Uses Redis 7 when REDIS_URL is configured, PostgreSQL when DATABASE_URL is configured,
    or WAL-mode SQLite otherwise.
    """

    def __init__(
        self,
        default_ttl_seconds: int = 86400,
        max_sessions: int = 10000,
        db_path: Optional[Path] = None,
    ):
        self.default_ttl = default_ttl_seconds
        self.max_sessions = max_sessions
        self._db_path = db_path

    def _use_redis(self) -> bool:
        return self._db_path is None and is_redis_enabled()

    @staticmethod
    def hash_token(token: str) -> str:
        """Return SHA-256 hex digest of an opaque session token; never store raw tokens in DB."""
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @property
    def db_path(self) -> Path:
        if self._db_path is not None:
            return self._db_path
        from app.core.config import settings
        return settings.DB_PATH

    def _get_conn(self, timeout: float = 10.0, *, read_only: bool = False):
        if self._db_path is None and is_postgres():
            from app.db.database import init_db
            if not read_only:
                init_db()
            return get_pg_connection(timeout=timeout)
        if read_only:
            if not self.db_path.is_file():
                raise sqlite3.OperationalError("Session database is not initialized")
        else:
            from app.db.database import init_db
            init_db()
        conn = sqlite3.connect(str(self.db_path), timeout=timeout, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            if not read_only:
                conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))};")
            if not read_only:
                conn.execute("PRAGMA synchronous = NORMAL;")
            return conn
        except Exception:
            conn.close()
            raise

    @retry_on_locked()
    def _create_session_db(
        self,
        token_hash: str,
        username: str,
        created_at: float,
        expires_at: float,
        *,
        user_id: Optional[str] = None,
        tenant_id: str = "default",
        role: str = "viewer",
        csrf_token: Optional[str] = None,
    ) -> None:
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (created_at,))
            conn.execute(
                "INSERT INTO sessions (token, username, user_id, tenant_id, role, csrf_token, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (token_hash, username, user_id, tenant_id, role, csrf_token, created_at, expires_at),
            )
            if self.max_sessions > 0:
                count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                if count > self.max_sessions:
                    excess = count - self.max_sessions
                    conn.execute(
                        "DELETE FROM sessions WHERE token IN (SELECT token FROM sessions ORDER BY created_at ASC LIMIT ?)",
                        (excess,),
                    )
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def create_session(
        self,
        username: str,
        ttl_seconds: Optional[int] = None,
        *,
        user_id: Optional[str] = None,
        tenant_id: str = "default",
        role: str = "viewer",
        csrf_token: Optional[str] = None,
        created_at: Optional[float] = None,
    ) -> str:
        from app.core.auth import VALID_ROLES

        if role not in VALID_ROLES:
            raise ValueError(f"Invalid session role: {role!r}")
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        token = secrets.token_urlsafe(32)
        token_hash = self.hash_token(token)
        eff_csrf = csrf_token if csrf_token is not None else secrets.token_urlsafe(32)
        created_at = time.time() if created_at is None else float(created_at)
        expires_at = created_at + ttl
        if self._use_redis():
            payload = json.dumps({
                "username": username,
                "user_id": user_id,
                "tenant_id": tenant_id,
                "role": role,
                "csrf_token": eff_csrf,
                "created_at": created_at,
                "expires_at": expires_at,
            })
            try:
                client = get_redis_client()
                user_key = f"assay:sess_user:{user_id}" if user_id else "assay:sess_user:__none__"
                client.eval(
                    _REDIS_SESS_CREATE_LUA,
                    3,
                    f"assay:sess:{token_hash}",
                    "assay:sess_idx",
                    user_key,
                    token_hash,
                    payload,
                    str(created_at),
                    str(max(1, int(ttl))),
                    str(self.max_sessions),
                    "1" if user_id else "0",
                )
            except REDIS_ERRORS as exc:
                log.exception("Session creation failed due to Redis error")
                raise PersistenceError("Session store unavailable") from exc
            return token
        try:
            self._create_session_db(
                token_hash,
                username,
                created_at,
                expires_at,
                user_id=user_id,
                tenant_id=tenant_id,
                role=role,
                csrf_token=eff_csrf,
            )
        except DB_ERRORS as exc:
            log.exception("Session creation failed due to database error")
            raise PersistenceError("Session store unavailable") from exc
        return token

    @retry_on_locked()
    def _validate_session_db(self, token_hash: str, now: float) -> Optional[Dict[str, Any]]:
        conn = self._get_conn(read_only=True)
        try:
            # Plain SELECT avoids taking an exclusive BEGIN IMMEDIATE write lock on every GET.
            row = conn.execute(
                "SELECT token, username, user_id, tenant_id, role, csrf_token, created_at, expires_at "
                "FROM sessions WHERE token = ?",
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            if now >= row["expires_at"]:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("DELETE FROM sessions WHERE token = ?", (token_hash,))
                    conn.execute("COMMIT")
                except Exception:
                    _safe_rollback(conn)
                    raise
                return None
            return {
                "username": row["username"],
                "user_id": row["user_id"],
                "tenant_id": row["tenant_id"] or "default",
                "role": row["role"] or "",
                "csrf_token": row["csrf_token"] or "",
                "created_at": row["created_at"],
                "expires_at": row["expires_at"],
            }
        finally:
            conn.close()

    def validate_session(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token or not isinstance(token, str):
            return None
        # Explicitly reject old static cookie
        if token == "authenticated_admin":
            return None
        try:
            token_hash = self.hash_token(token)
        except UnicodeEncodeError:
            return None
        if self._use_redis():
            try:
                client = get_redis_client()
                raw = client.get(f"assay:sess:{token_hash}")
                if not raw:
                    return None
                data = json.loads(raw)
                if time.time() >= float(data.get("expires_at", 0)):
                    self.revoke_session(token)
                    return None
                return {
                    "username": data["username"],
                    "user_id": data.get("user_id"),
                    "tenant_id": data.get("tenant_id") or "default",
                    "role": data.get("role") or "",
                    "csrf_token": data.get("csrf_token") or "",
                    "created_at": data["created_at"],
                    "expires_at": data["expires_at"],
                }
            except REDIS_ERRORS as exc:
                log.exception("Session validation failed due to Redis error")
                raise PersistenceError("Session store unavailable") from exc
            except (ValueError, KeyError):
                return None
        try:
            return self._validate_session_db(token_hash, time.time())
        except DB_ERRORS as exc:
            log.exception("Session validation failed due to database error")
            raise PersistenceError("Session store unavailable") from exc

    @retry_on_locked()
    def _revoke_session_db(self, token_hash: str) -> bool:
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute("DELETE FROM sessions WHERE token = ?", (token_hash,))
            conn.execute("COMMIT")
            return cursor.rowcount > 0
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def revoke_session(self, token: Optional[str]) -> bool:
        if not token or not isinstance(token, str):
            return False
        try:
            token_hash = self.hash_token(token)
        except UnicodeEncodeError:
            return False
        if self._use_redis():
            try:
                client = get_redis_client()
                raw = client.get(f"assay:sess:{token_hash}")
                deleted = client.delete(f"assay:sess:{token_hash}") > 0
                pipe = client.pipeline()
                pipe.zrem("assay:sess_idx", token_hash)
                if raw:
                    try:
                        obj = json.loads(raw)
                        if obj.get("user_id"):
                            pipe.srem(f"assay:sess_user:{obj['user_id']}", token_hash)
                    except ValueError:
                        pass
                pipe.execute()
                return deleted
            except REDIS_ERRORS as exc:
                log.exception("Session revocation failed due to Redis error")
                raise PersistenceError("Could not revoke session") from exc
        try:
            return self._revoke_session_db(token_hash)
        except DB_ERRORS as exc:
            log.exception("Session revocation failed due to database error")
            raise PersistenceError("Could not revoke session") from exc

    @retry_on_locked()
    def _revoke_user_sessions_db(
        self,
        user_id: str,
        exclude_token_hash: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> int:
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            clauses = ["user_id = ?"]
            params: List[Any] = [user_id]
            if tenant_id:
                clauses.insert(0, "tenant_id = ?")
                params.insert(0, tenant_id)
            if exclude_token_hash:
                clauses.append("token != ?")
                params.append(exclude_token_hash)
            cursor = conn.execute(f"DELETE FROM sessions WHERE {' AND '.join(clauses)}", tuple(params))
            conn.execute("COMMIT")
            return cursor.rowcount
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def revoke_user_sessions(
        self,
        user_id: str,
        *,
        exclude_token: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> int:
        if not user_id:
            return 0
        exclude_hash = self.hash_token(exclude_token) if exclude_token else None
        if self._use_redis():
            try:
                client = get_redis_client()
                removed = client.eval(
                    _REDIS_SESS_REVOKE_USER_LUA,
                    2,
                    f"assay:sess_user:{user_id}",
                    "assay:sess_idx",
                    exclude_hash or "",
                    tenant_id or "",
                )
                return int(removed or 0)
            except REDIS_ERRORS as exc:
                log.exception("User session revocation failed due to Redis error")
                raise PersistenceError("Could not revoke user sessions") from exc
        try:
            return self._revoke_user_sessions_db(user_id, exclude_token_hash=exclude_hash, tenant_id=tenant_id)
        except DB_ERRORS as exc:
            log.exception("User session revocation failed due to database error")
            raise PersistenceError("Could not revoke user sessions") from exc

    @retry_on_locked()
    def reset(self) -> None:
        if self._use_redis():
            client = get_redis_client()
            for key in list(client.scan_iter(match="assay:sess*")):
                client.delete(key)
            return
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM sessions")
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()


class LoginRateLimiter:
    """
    Rate limiter for failed admin login attempts per client IP with bounded cardinality
    and transactional SQLite persistence across multi-worker processes.
    """

    def __init__(
        self,
        max_attempts: Optional[int] = None,
        window_seconds: Optional[int] = None,
        max_buckets: int = 10000,
        db_path: Optional[Path] = None,
    ):
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self.max_buckets = max_buckets
        self._db_path = db_path

    def _use_redis(self) -> bool:
        return self._db_path is None and is_redis_enabled()

    @property
    def db_path(self) -> Path:
        if self._db_path is not None:
            return self._db_path
        from app.core.config import settings
        return settings.DB_PATH

    def _get_conn(self, timeout: float = 10.0, *, read_only: bool = False):
        if self._db_path is None and is_postgres():
            from app.db.database import init_db
            if not read_only:
                init_db()
            return get_pg_connection(timeout=timeout)
        if read_only:
            if not self.db_path.is_file():
                raise sqlite3.OperationalError("Login rate-limit database is not initialized")
        else:
            from app.db.database import init_db
            init_db()
        conn = sqlite3.connect(str(self.db_path), timeout=timeout, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            if not read_only:
                conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))};")
            if not read_only:
                conn.execute("PRAGMA synchronous = NORMAL;")
            return conn
        except Exception:
            conn.close()
            raise

    @property
    def max_attempts(self) -> int:
        if self._max_attempts is not None:
            return self._max_attempts
        try:
            from app.core.config import settings
            return getattr(settings, "LOGIN_MAX_ATTEMPTS", 5)
        except Exception:
            return 5

    @max_attempts.setter
    def max_attempts(self, val: int):
        self._max_attempts = val

    @property
    def window_seconds(self) -> int:
        if self._window_seconds is not None:
            return self._window_seconds
        try:
            from app.core.config import settings
            return getattr(settings, "LOGIN_RATE_LIMIT_WINDOW_SECONDS", 300)
        except Exception:
            return 300

    @window_seconds.setter
    def window_seconds(self, val: int):
        self._window_seconds = val

    @property
    def _failures(self) -> Dict[str, List[float]]:
        """Read-only inspection property reflecting active login_failures."""
        if self._use_redis():
            client = get_redis_client()
            res: Dict[str, List[float]] = {}
            now = time.time()
            for ip in client.zrangebyscore("assay:login_ips_z", f"({now}", "+inf"):
                entries = client.zrange(f"assay:login_fail:{ip}", 0, -1, withscores=True)
                if entries:
                    res[ip] = [float(score) for _, score in entries]
            return res
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT ip, attempted_at FROM login_failures ORDER BY attempted_at ASC"
            ).fetchall()
            res: Dict[str, List[float]] = {}
            for r in rows:
                res.setdefault(r["ip"], []).append(float(r["attempted_at"]))
            return res
        finally:
            conn.close()

    @retry_on_locked()
    def _check_db(self, ip: str, t: float, cutoff: float) -> Tuple[bool, int]:
        conn = self._get_conn(read_only=True)
        try:
            # Plain SELECT avoids taking an exclusive write lock on login checks.
            rows = conn.execute(
                "SELECT attempted_at FROM login_failures WHERE ip = ? AND attempted_at > ? ORDER BY attempted_at ASC",
                (ip, cutoff),
            ).fetchall()
            if len(rows) >= self.max_attempts:
                earliest = rows[0]["attempted_at"]
                retry_after = max(1, int(self.window_seconds - (t - earliest)))
                return False, retry_after
            # Fail closed for unrecorded IPs if every bucket slot holds an active lockout.
            if not rows and self.max_buckets > 0:
                locked_buckets = conn.execute(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT ip FROM login_failures
                        WHERE attempted_at > ?
                        GROUP BY ip
                        HAVING COUNT(*) >= ?
                    )
                    """,
                    (cutoff, self.max_attempts),
                ).fetchone()[0]
                if locked_buckets >= self.max_buckets:
                    return False, self.window_seconds
            return True, 0
        finally:
            conn.close()

    def check(self, ip: str, now: Optional[float] = None) -> Tuple[bool, int]:
        t = time.time() if now is None else now
        cutoff = t - self.window_seconds
        if self._use_redis():
            try:
                client = get_redis_client()
                res = client.eval(
                    _REDIS_LOGIN_CHECK_LUA,
                    2,
                    f"assay:login_fail:{ip}",
                    "assay:login_locked_z",
                    str(t),
                    str(cutoff),
                    str(self.window_seconds),
                    str(self.max_attempts),
                    str(self.max_buckets),
                )
                return bool(int(res[0])), int(res[1])
            except REDIS_ERRORS as exc:
                log.exception("Login rate-limit check failed due to Redis error")
                raise PersistenceError("Login rate limiter unavailable") from exc
        try:
            return self._check_db(ip, t, cutoff)
        except DB_ERRORS as exc:
            log.exception("Login rate-limit check failed due to database error")
            raise PersistenceError("Login rate limiter unavailable") from exc

    @retry_on_locked()
    def _record_failure_if_allowed_db(self, ip: str, t: float, cutoff: float) -> Tuple[bool, int]:
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn_dialect(conn) == "postgres":
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('assay:login_failures'))")
            conn.execute("DELETE FROM login_failures WHERE attempted_at <= ?", (cutoff,))
            rows = conn.execute(
                "SELECT attempted_at FROM login_failures WHERE ip = ? AND attempted_at > ? "
                "ORDER BY attempted_at ASC",
                (ip, cutoff),
            ).fetchall()
            if len(rows) >= self.max_attempts:
                earliest = rows[0]["attempted_at"]
                retry_after = max(1, int(self.window_seconds - (t - earliest)))
                conn.execute("COMMIT")
                return False, retry_after

            if self.max_buckets > 0 and not rows:
                count_ips = conn.execute(
                    "SELECT COUNT(DISTINCT ip) FROM login_failures"
                ).fetchone()[0]
                if count_ips >= self.max_buckets:
                    needed = count_ips - self.max_buckets + 1
                    evict_candidates = [
                        r["ip"]
                        for r in conn.execute(
                            """
                            SELECT ip FROM login_failures
                            GROUP BY ip
                            HAVING COUNT(*) < ?
                            ORDER BY MIN(attempted_at) ASC
                            LIMIT ?
                            """,
                            (self.max_attempts, needed),
                        ).fetchall()
                    ]
                    if len(evict_candidates) < needed:
                        # Not enough non-locked buckets to free capacity; fail closed rather than evicting a lockout.
                        conn.execute("COMMIT")
                        return False, self.window_seconds
                    conn.executemany(
                        "DELETE FROM login_failures WHERE ip = ?",
                        ((evict_ip,) for evict_ip in evict_candidates),
                    )

            conn.execute("INSERT INTO login_failures (ip, attempted_at) VALUES (?, ?)", (ip, t))
            conn.execute("COMMIT")
            return True, 0
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def record_failure_if_allowed(self, ip: str, now: Optional[float] = None) -> Tuple[bool, int]:
        """
        Atomically admit one failed login attempt or reject it once the window is full.

        Active lockouts (IPs at or above max_attempts) are never evicted when max_buckets is full;
        only expired rows or oldest non-locked buckets may be pruned, failing closed if full of lockouts.
        """
        t = time.time() if now is None else now
        cutoff = t - self.window_seconds
        if self._use_redis():
            try:
                client = get_redis_client()
                member = f"{t:.6f}:{secrets.token_hex(4)}"
                res = client.eval(
                    _REDIS_LOGIN_RECORD_LUA,
                    3,
                    f"assay:login_fail:{ip}",
                    "assay:login_ips_z",
                    "assay:login_locked_z",
                    ip,
                    str(t),
                    str(cutoff),
                    str(self.window_seconds),
                    str(self.max_attempts),
                    str(self.max_buckets),
                    member,
                )
                return bool(int(res[0])), int(res[1])
            except REDIS_ERRORS as exc:
                log.exception("Login rate-limit record failed due to Redis error")
                raise PersistenceError("Login rate limiter unavailable") from exc
        try:
            return self._record_failure_if_allowed_db(ip, t, cutoff)
        except DB_ERRORS as exc:
            log.exception("Login rate-limit record failed due to database error")
            raise PersistenceError("Login rate limiter unavailable") from exc

    def record_failure(self, ip: str, now: Optional[float] = None) -> None:
        """Backward-compatible wrapper; callers needing a decision use the atomic method."""
        self.record_failure_if_allowed(ip, now=now)

    @retry_on_locked()
    def _record_success_db(self, ip: str) -> None:
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM login_failures WHERE ip = ?", (ip,))
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def record_success(self, ip: str) -> None:
        if self._use_redis():
            try:
                client = get_redis_client()
                pipe = client.pipeline()
                pipe.delete(f"assay:login_fail:{ip}")
                pipe.zrem("assay:login_ips_z", ip)
                pipe.zrem("assay:login_locked_z", ip)
                pipe.execute()
                return
            except REDIS_ERRORS as exc:
                log.exception("Login rate-limit clear failed due to Redis error")
                raise PersistenceError("Login rate limiter unavailable") from exc
        try:
            self._record_success_db(ip)
        except DB_ERRORS as exc:
            log.exception("Login rate-limit clear failed due to database error")
            raise PersistenceError("Login rate limiter unavailable") from exc

    @staticmethod
    def _hashed_tuple_key(prefix: str, tenant_id: str, username: str) -> str:
        tid = (tenant_id or "default").strip().lower() or "default"
        uname = (username or "").strip().lower()
        canonical = json.dumps([tid, uname], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()[:32]
        return f"{prefix}:{digest}"

    @classmethod
    def account_key(cls, tenant_id: str, username: str) -> str:
        """Collision-free hashed lockout key for login attempts (never stores raw username)."""
        return cls._hashed_tuple_key("acct", tenant_id, username)

    @classmethod
    def recovery_account_key(cls, tenant_id: str, username: str) -> str:
        """Collision-free hashed lockout key for account recovery attempts."""
        return cls._hashed_tuple_key("rec_acct", tenant_id, username)

    @staticmethod
    def recovery_ip_key(kind: str, client_ip: str) -> str:
        """Namespaced hashed IP lockout key for public recovery/reset endpoints."""
        prefix = "rst" if kind == "rst" else "rec"
        digest = hashlib.sha256((client_ip or "").encode("utf-8")).hexdigest()[:32]
        return f"{prefix}:{digest}"

    def is_account_locked(self, tenant_id: str, username: str, now: Optional[float] = None) -> Tuple[bool, int]:
        allowed, retry_after = self.check(self.account_key(tenant_id, username), now=now)
        return (not allowed), retry_after

    def clear_account_lockout(
        self,
        tenant_id: str,
        username: str,
        *,
        user_id: Optional[str] = None,
    ) -> None:
        self.record_success(self.account_key(tenant_id, username))
        self.record_success(self.recovery_account_key(tenant_id, username))
        if user_id:
            self.record_success(self.recovery_account_key(f"{tenant_id}:pw", user_id))

    def batch_locked_keys(self, keys: List[str], now: Optional[float] = None) -> set[str]:
        """Return subset of keys currently at or above max_attempts in a single query/pipeline."""
        unique = list(dict.fromkeys(k for k in keys if k))
        if not unique:
            return set()
        t = time.time() if now is None else now
        cutoff = t - self.window_seconds
        if self._use_redis():
            try:
                client = get_redis_client()
                pipe = client.pipeline()
                for k in unique:
                    pipe.zcount(f"assay:login_fail:{k}", f"({cutoff}", "+inf")
                counts = pipe.execute()
                return {k for k, cnt in zip(unique, counts) if int(cnt or 0) >= self.max_attempts}
            except REDIS_ERRORS as exc:
                log.exception("Batch login lockout check failed due to Redis error")
                raise PersistenceError("Login rate limiter unavailable") from exc
        try:
            conn = self._get_conn(read_only=True)
            try:
                placeholders = ",".join("?" for _ in unique)
                rows = conn.execute(
                    f"SELECT ip FROM login_failures "
                    f"WHERE ip IN ({placeholders}) AND attempted_at > ? "
                    f"GROUP BY ip HAVING COUNT(*) >= ?",
                    (*unique, cutoff, self.max_attempts),
                ).fetchall()
                return {str(r["ip"]) for r in rows}
            finally:
                conn.close()
        except DB_ERRORS as exc:
            log.exception("Batch login lockout check failed due to database error")
            raise PersistenceError("Login rate limiter unavailable") from exc

    @retry_on_locked()
    def reset(self) -> None:
        if self._use_redis():
            client = get_redis_client()
            for key in list(client.scan_iter(match="assay:login_*")):
                client.delete(key)
            return
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM login_failures")
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()


session_store = SessionStore()
login_rate_limiter = LoginRateLimiter()
