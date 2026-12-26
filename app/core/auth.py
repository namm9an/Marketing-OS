"""Multi-tenant identity, OWASP password hashing, RBAC, and request tenant context.

Deep module owning:
  - Password hashing: Argon2id (OWASP primary via argon2-cffi) with Python stdlib
    scrypt fallback ($scrypt$16384$8$1$<salt>$<dk>) when argon2-cffi is not installed.
  - Timing-safe fixed-length 32-byte digest comparisons + dummy KDF on unknown users.
  - Tenant & user persistence (tenants, users tables) with RBAC roles:
    viewer, operator, cmo_reviewer, admin (least-privilege 'viewer' default).
  - Request-scoped TenantContext via contextvars.ContextVar.
"""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError, PersistenceError
from app.core.primitives import new_id
from app.core.security import login_rate_limiter, session_store
from app.db.backend import DB_ERRORS, DB_INTEGRITY_ERRORS, conn_dialect, db_bool, get_pg_connection, is_postgres, iso_str
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback
from app.db.redis_client import is_redis_enabled

log = logging.getLogger(__name__)

DEFAULT_TENANT_ID = "default"
GLOBAL_TENANT_ID = "global"
VALID_ROLES = ("viewer", "operator", "cmo_reviewer", "admin")
RESET_TOKEN_PREFIX = "assay_rst_"
RECOVERY_CODE_PREFIX = "assay_rc_"
RECOVERY_CODE_COUNT = 8
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_WEAK_PASSWORD_DENYLIST = frozenset({
    "marketing2026",
    "password1234",
    "123456789012",
    "admin1234567",
    "qwerty123456",
    "letmein12345",
})
_UNSET: Any = object()

_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RESET_TOKEN_RE = re.compile(r"^assay_rst_[A-Za-z0-9_-]{16,240}$")


class DuplicateUserError(ValueError):
    """Raised when a username or email already exists within the tenant."""


class InvalidCredentialsError(ValueError):
    """Raised when password or account recovery credentials fail verification."""


class InvalidResetTokenError(ValueError):
    """Raised when a password reset token is invalid, expired, used, or inactive."""

ROLE_PERMISSIONS: Dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "operator": frozenset({"read", "execute_ai"}),
    "cmo_reviewer": frozenset({"read", "execute_ai", "review_decision"}),
    "admin": frozenset({"read", "execute_ai", "review_decision", "manage_users"}),
}


def has_permission(role: Optional[str], permission: str) -> bool:
    """Return True if role is valid and grants the requested permission."""
    if not role or role not in VALID_ROLES:
        return False
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


# --- Tenant Request Context --------------------------------------------------------


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str = DEFAULT_TENANT_ID
    tenant_name: str = ""
    tenant_industry: str = ""
    user_id: Optional[str] = None
    username: Optional[str] = None
    role: str = "viewer"


_TENANT_CTX: contextvars.ContextVar[Optional[TenantContext]] = contextvars.ContextVar(
    "assay_tenant_ctx", default=None
)


def set_tenant_context(
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
    tenant_name: str = "",
    tenant_industry: str = "",
    user_id: Optional[str] = None,
    username: Optional[str] = None,
    role: str = "viewer",
) -> contextvars.Token:
    safe_role = role if role in VALID_ROLES else "viewer"
    return _TENANT_CTX.set(
        TenantContext(
            tenant_id=tenant_id or DEFAULT_TENANT_ID,
            tenant_name=tenant_name or "",
            tenant_industry=tenant_industry or "",
            user_id=user_id,
            username=username,
            role=safe_role,
        )
    )


def reset_tenant_context(token: contextvars.Token) -> None:
    _TENANT_CTX.reset(token)


def get_tenant_context() -> Optional[TenantContext]:
    return _TENANT_CTX.get()


def get_current_tenant_id() -> str:
    ctx = _TENANT_CTX.get()
    return ctx.tenant_id if (ctx and ctx.tenant_id) else DEFAULT_TENANT_ID


def get_current_target_org() -> str:
    ctx = _TENANT_CTX.get()
    if ctx and ctx.tenant_name:
        return ctx.tenant_name
    return settings.TARGET_ORGANIZATION


def get_current_target_industry() -> str:
    ctx = _TENANT_CTX.get()
    if ctx and ctx.tenant_industry:
        return ctx.tenant_industry
    return settings.TARGET_INDUSTRY


def get_current_actor() -> Tuple[Optional[str], Optional[str]]:
    ctx = _TENANT_CTX.get()
    if ctx:
        return ctx.username, ctx.user_id
    return None, None


def resolve_execution_scope(
    *,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
) -> Tuple[str, str, str, Optional[str], Optional[str]]:
    """Resolve tenant_id, org, industry, and actor without cross-tenant ContextVar bleed."""
    ctx = _TENANT_CTX.get()
    eff_tenant = tenant_id or (ctx.tenant_id if (ctx and ctx.tenant_id) else DEFAULT_TENANT_ID)
    same_ctx = bool(ctx and ctx.tenant_id == eff_tenant)

    eff_org = target_org
    eff_industry = target_industry
    if same_ctx and ctx is not None:
        eff_org = eff_org or ctx.tenant_name
        eff_industry = eff_industry or ctx.tenant_industry
    if (not eff_org or not eff_industry) and eff_tenant != DEFAULT_TENANT_ID:
        t_row = get_tenant(eff_tenant)
        if t_row:
            eff_org = eff_org or t_row["name"]
            eff_industry = eff_industry or t_row["industry"]
    eff_org = eff_org or settings.TARGET_ORGANIZATION
    eff_industry = eff_industry or settings.TARGET_INDUSTRY

    if created_by is not None:
        eff_created_by = created_by
    else:
        eff_created_by = ctx.username if (same_ctx and ctx is not None) else None

    if created_by_user_id is not None:
        eff_created_uid = created_by_user_id
    else:
        eff_created_uid = ctx.user_id if (same_ctx and ctx is not None) else None

    return eff_tenant, eff_org, eff_industry, eff_created_by, eff_created_uid


# --- Read-Only SQLite Connection Helper (no write PRAGMAs on auth reads) -----------


def _get_read_conn(timeout: float = 5.0):
    if is_postgres():
        return get_pg_connection(timeout=timeout)
    if not settings.DB_PATH.is_file():
        raise sqlite3.OperationalError("Authentication database is not initialized")
    conn = sqlite3.connect(str(settings.DB_PATH), timeout=timeout, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))};")
        return conn
    except Exception:
        conn.close()
        raise


# --- Password Hashing (Argon2id primary, stdlib scrypt fallback) -------------------

try:
    from argon2 import PasswordHasher as _Argon2Hasher
    from argon2.exceptions import VerifyMismatchError as _Argon2Mismatch, InvalidHashError as _Argon2Invalid

    _ARGON2_HASHER = _Argon2Hasher(time_cost=2, memory_cost=19456, parallelism=1)
except ImportError:  # pragma: no cover - local dev without argon2-cffi uses stdlib scrypt
    _ARGON2_HASHER = None
    _Argon2Mismatch = ValueError
    _Argon2Invalid = ValueError

_SCRYPT_N = 2**14  # 16384 (~16 MiB)
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def _digest_compare(a: str, b: str, compare_fn: Callable[[bytes, bytes], bool] = hmac.compare_digest) -> bool:
    """Fixed-length 32-byte SHA-256 constant-time comparison (resilient to any length/Unicode)."""
    try:
        return compare_fn(
            hashlib.sha256(a.encode("utf-8")).digest(),
            hashlib.sha256(b.encode("utf-8")).digest(),
        )
    except UnicodeError:
        return False


def hash_password(password: str) -> str:
    """Hash password with per-user random salt; never strips whitespace or truncates length."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string")
    if _ARGON2_HASHER is not None:
        return _ARGON2_HASHER.hash(password)
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=64 * 1024 * 1024,
        dklen=_SCRYPT_DKLEN,
    )
    return f"$scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(
    password: str,
    password_hash: str,
    compare_fn: Callable[[bytes, bytes], bool] = hmac.compare_digest,
) -> bool:
    """Verify password against an Argon2id or scrypt hash using fixed 32-byte constant-time compare."""
    if not isinstance(password, str) or not isinstance(password_hash, str) or not password_hash:
        return compare_fn(hashlib.sha256(b"0").digest(), hashlib.sha256(b"1").digest())

    if password_hash.startswith("$argon2"):
        if _ARGON2_HASHER is None:
            log.error("Argon2 password hash present but argon2-cffi is not installed")
            return compare_fn(hashlib.sha256(b"0").digest(), hashlib.sha256(b"1").digest())
        try:
            ok = bool(_ARGON2_HASHER.verify(password_hash, password))
        except (_Argon2Mismatch, _Argon2Invalid):
            ok = False
        marker = b"ok" if ok else b"no"
        return compare_fn(hashlib.sha256(marker).digest(), hashlib.sha256(b"ok").digest())

    if password_hash.startswith("$scrypt$"):
        parts = password_hash.split("$")
        if len(parts) != 7:
            return compare_fn(hashlib.sha256(b"0").digest(), hashlib.sha256(b"1").digest())
        try:
            n_val = int(parts[2])
            r_val = int(parts[3])
            p_val = int(parts[4])
            salt = bytes.fromhex(parts[5])
            expected = bytes.fromhex(parts[6])
            derived = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=n_val,
                r=r_val,
                p=p_val,
                maxmem=max(64 * 1024 * 1024, 128 * n_val * r_val * 2),
                dklen=len(expected),
            )
            return compare_fn(hashlib.sha256(derived).digest(), hashlib.sha256(expected).digest())
        except (ValueError, UnicodeError, OverflowError, MemoryError):
            return compare_fn(hashlib.sha256(b"0").digest(), hashlib.sha256(b"1").digest())

    return compare_fn(hashlib.sha256(b"0").digest(), hashlib.sha256(b"1").digest())


# Precomputed dummy hash so unknown-user login attempts pay identical KDF work.
_DUMMY_PASSWORD_HASH = hash_password("assay-dummy-timing-guard-2026")


# --- Tenant & User Persistence -----------------------------------------------------


def _validate_slug(slug: str) -> str:
    cleaned = (slug or "").strip().lower()
    if not _SLUG_RE.match(cleaned) or cleaned == GLOBAL_TENANT_ID:
        raise ValueError(f"Invalid tenant slug: {slug!r}")
    return cleaned


@retry_on_locked()
def _create_tenant_db(tid: str, clean_slug: str, clean_name: str, clean_industry: str) -> Dict[str, Any]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO tenants (id, slug, name, industry, is_active) VALUES (?, ?, ?, ?, ?)",
            (tid, clean_slug, clean_name, clean_industry, db_bool(True, conn_dialect(conn))),
        )
        conn.execute("COMMIT")
        return {
            "id": tid,
            "slug": clean_slug,
            "name": clean_name,
            "industry": clean_industry,
            "is_active": True,
        }
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def create_tenant(
    slug: str,
    name: str,
    industry: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    clean_slug = _validate_slug(slug)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Tenant name must be non-empty")
    clean_industry = (industry or "").strip() or settings.TARGET_INDUSTRY
    tid = _validate_slug(tenant_id) if tenant_id else clean_slug
    try:
        return _create_tenant_db(tid, clean_slug, clean_name, clean_industry)
    except DB_INTEGRITY_ERRORS as exc:
        raise ValueError(f"Tenant '{clean_slug}' already exists") from exc
    except DB_ERRORS as exc:
        log.exception("Failed to create tenant")
        raise PersistenceError("Tenant store unavailable") from exc


@retry_on_locked()
def _get_tenant_db(key: str) -> Optional[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        row = conn.execute(
            "SELECT id, slug, name, industry, is_active, created_at "
            "FROM tenants WHERE id = ? OR lower(slug) = lower(?) "
            "ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END LIMIT 1",
            (key, key, key),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["is_active"] = bool(out["is_active"])
        out["created_at"] = iso_str(out.get("created_at"))
        return out
    finally:
        conn.close()


def get_tenant(tenant_id_or_slug: str) -> Optional[Dict[str, Any]]:
    key = (tenant_id_or_slug or "").strip()
    if not key:
        return None
    try:
        return _get_tenant_db(key)
    except DB_ERRORS as exc:
        log.exception("Failed to read tenant")
        raise PersistenceError("Tenant store unavailable") from exc


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def validate_password_policy(password: str) -> str:
    """Validate password length, control characters, repeats, and weak defaults without trimming."""
    if not isinstance(password, str):
        raise ValueError("Password must be a string.")
    if len(password) < 12 or len(password) > 1024:
        raise ValueError("Password must be between 12 and 1024 characters.")
    if not password.strip():
        raise ValueError("Password cannot consist solely of whitespace.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        raise ValueError("Password cannot contain control characters.")
    if len(set(password)) < 2:
        raise ValueError("Password cannot repeat a single character.")
    if password.lower() in _WEAK_PASSWORD_DENYLIST:
        raise ValueError("Password is too common or matches a known default.")
    return password


_INVISIBLE_USERNAME_CHARS = frozenset(
    "\u00a0\u180e\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\ufeff"
)


def normalize_username(username: str) -> str:
    clean = (username or "").strip() if isinstance(username, str) else ""
    if (
        not clean
        or len(clean) > 128
        or any(ord(ch) < 32 or ord(ch) == 127 or ch in _INVISIBLE_USERNAME_CHARS for ch in clean)
    ):
        raise ValueError("Username must be 1 to 128 printable characters.")
    return clean


def normalize_email(email: Optional[str]) -> Optional[str]:
    if email is None:
        return None
    if not isinstance(email, str):
        raise ValueError("Email must be a string.")
    clean = email.strip()
    if not clean:
        return None
    if len(clean) > 254 or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean) or not _EMAIL_RE.match(clean):
        raise ValueError("Invalid email address format.")
    return clean.lower()


def _safe_user_dict(row: Any) -> Dict[str, Any]:
    out = dict(row)
    return {
        "id": out["id"],
        "tenant_id": out["tenant_id"],
        "username": out["username"],
        "email": out.get("email"),
        "role": out["role"],
        "is_active": bool(out["is_active"]),
        "password_changed_at": iso_str(out.get("password_changed_at")),
        "created_at": iso_str(out.get("created_at")),
    }


def _advisory_lock_tenant_users(conn: Any, tenant_id: str) -> None:
    if conn_dialect(conn) == "postgres":
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (f"assay:users:{tenant_id}",))


def _advisory_lock_user(conn: Any, user_id: str) -> None:
    if conn_dialect(conn) == "postgres":
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (f"assay:user:{user_id}",))


def _revoke_sessions_in_tx(conn: Any, user_id: str, tenant_id: Optional[str] = None) -> int:
    if is_redis_enabled():
        return 0
    if tenant_id:
        return conn.execute("DELETE FROM sessions WHERE tenant_id = ? AND user_id = ?", (tenant_id, user_id)).rowcount
    return conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount


def _format_recovery_code(raw_16: str) -> str:
    return f"{RECOVERY_CODE_PREFIX}{raw_16[0:4]}-{raw_16[4:8]}-{raw_16[8:12]}-{raw_16[12:16]}"


def _normalize_recovery_code(raw_code: str) -> str:
    if not isinstance(raw_code, str):
        return ""
    s = raw_code.strip()
    if not s or len(s) > 64:
        return ""
    if s.lower().startswith(RECOVERY_CODE_PREFIX):
        s = s[len(RECOVERY_CODE_PREFIX):]
    cleaned = re.sub(r"[-\s]+", "", s).upper()
    if len(cleaned) != 16 or any(ch not in _RECOVERY_ALPHABET for ch in cleaned):
        return ""
    return cleaned


def _hash_recovery_code(user_id: str, normalized_code: str) -> str:
    return hashlib.sha256(f"{user_id}:{normalized_code}".encode("utf-8")).hexdigest()


def _resolve_tenant_row_in_conn(conn: Any, tenant_key: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, slug, name, industry, is_active "
        "FROM tenants WHERE id = ? OR lower(slug) = lower(?) "
        "ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END LIMIT 1",
        (tenant_key, tenant_key, tenant_key),
    ).fetchone()
    return dict(row) if row is not None else None


@retry_on_locked()
def _get_user_by_id_db(user_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        row = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        return _safe_user_dict(row) if row is not None else None
    finally:
        conn.close()


def get_user_by_id(user_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    """Fetch live user record (active flag, current role, safe metadata) for session & admin checks."""
    if not user_id or not tenant_id:
        return None
    try:
        return _get_user_by_id_db(user_id, tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to read user")
        raise PersistenceError("User store unavailable") from exc


@retry_on_locked()
def _get_user_by_username_db(username: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        tenant_row = _resolve_tenant_row_in_conn(conn, tenant_id)
        if tenant_row is None:
            return None
        row = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE tenant_id = ? AND lower(username) = lower(?)",
            (tenant_row["id"], username),
        ).fetchone()
        return _safe_user_dict(row) if row is not None else None
    finally:
        conn.close()


def get_user_by_username(username: str, tenant_id: str = DEFAULT_TENANT_ID) -> Optional[Dict[str, Any]]:
    clean_user = (username or "").strip()
    if not clean_user or not tenant_id:
        return None
    try:
        return _get_user_by_username_db(clean_user, tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to read user by username")
        raise PersistenceError("User store unavailable") from exc


@retry_on_locked()
def _list_users_db(tenant_id: str) -> List[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        rows = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE tenant_id = ? ORDER BY created_at ASC, username ASC",
            (tenant_id,),
        ).fetchall()
        return [_safe_user_dict(r) for r in rows]
    finally:
        conn.close()


def list_users(tenant_id: str) -> List[Dict[str, Any]]:
    """List tenant users with safe metadata and current login-lockout status (never exposes secrets)."""
    if not tenant_id:
        return []
    try:
        users = _list_users_db(tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to list users")
        raise PersistenceError("User store unavailable") from exc
    key_by_id = {u["id"]: login_rate_limiter.account_key(tenant_id, u["username"]) for u in users}
    locked_keys = login_rate_limiter.batch_locked_keys(list(key_by_id.values()))
    for u in users:
        u["locked"] = key_by_id[u["id"]] in locked_keys
    return users


@retry_on_locked()
def _has_any_users_db(tenant_id: str = DEFAULT_TENANT_ID) -> bool:
    conn = _get_read_conn(timeout=5.0)
    try:
        row = conn.execute(
            "SELECT 1 FROM users WHERE tenant_id = ? LIMIT 1",
            (tenant_id,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def has_any_users(tenant_id: str = DEFAULT_TENANT_ID) -> bool:
    try:
        return _has_any_users_db(tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to check user table")
        raise PersistenceError("User store unavailable") from exc


@retry_on_locked()
def _create_user_db(
    user_id: str,
    tenant_id: str,
    clean_user: str,
    clean_email: Optional[str],
    pw_hash: str,
    role: str,
    is_active: bool,
    password_changed_at: str,
) -> Dict[str, Any]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        tenant_row = _resolve_tenant_row_in_conn(conn, tenant_id)
        if tenant_row is None:
            safe_rollback(conn)
            raise ValueError(f"Unknown tenant: {tenant_id!r}")
        resolved_tid = tenant_row["id"]
        _advisory_lock_tenant_users(conn, resolved_tid)
        conn.execute(
            """
            INSERT INTO users (id, tenant_id, username, email, password_hash, password_changed_at, role, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                resolved_tid,
                clean_user,
                clean_email,
                pw_hash,
                password_changed_at,
                role,
                db_bool(is_active, conn_dialect(conn)),
            ),
        )
        row = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        conn.execute("COMMIT")
        return _safe_user_dict(row)
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def create_user(
    username: str,
    password: str,
    role: str = "operator",
    tenant_id: str = DEFAULT_TENANT_ID,
    *,
    is_active: bool = True,
    email: Optional[str] = None,
    enforce_policy: bool = False,
) -> Dict[str, Any]:
    clean_user = normalize_username(username)
    clean_email = normalize_email(email)
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role {role!r}; must be one of {VALID_ROLES}")
    if enforce_policy:
        validate_password_policy(password)
    pw_hash = hash_password(password)
    user_id = new_id()
    changed_at = _utc_now_iso()
    try:
        return _create_user_db(user_id, tenant_id, clean_user, clean_email, pw_hash, role, is_active, changed_at)
    except DB_INTEGRITY_ERRORS as exc:
        raise DuplicateUserError(f"Username or email already exists in tenant '{tenant_id}'") from exc
    except DB_ERRORS as exc:
        log.exception("Failed to create user")
        raise PersistenceError("User store unavailable") from exc


@retry_on_locked()
def _update_user_db(
    user_id: str,
    tenant_id: str,
    *,
    actor_user_id: Optional[str],
    role: Optional[str],
    email: Any,
    is_active: Optional[bool],
    allow_last_admin_override: bool,
    max_target_permissions: Optional[frozenset[str]] = None,
) -> Tuple[Dict[str, Any], bool, int]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _advisory_lock_tenant_users(conn, tenant_id)
        _advisory_lock_user(conn, user_id)
        target = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        if target is None:
            safe_rollback(conn)
            raise NotFoundError("User not found.")
        target_active = bool(target["is_active"])
        target_role = target["role"]
        new_role = target_role if role is None else role
        if max_target_permissions is not None:
            if (
                not ROLE_PERMISSIONS.get(target_role, frozenset()).issubset(max_target_permissions)
                or not ROLE_PERMISSIONS.get(new_role, frozenset()).issubset(max_target_permissions)
            ):
                safe_rollback(conn)
                raise PermissionError("M2M clients cannot manage users with permissions exceeding their own.")
        new_active = target_active if is_active is None else bool(is_active)
        new_email = target["email"] if email is _UNSET else email

        if actor_user_id and actor_user_id == user_id:
            if not new_active or (target_role == "admin" and new_role != "admin"):
                safe_rollback(conn)
                raise ConflictError("Administrators cannot demote or deactivate their own account.")

        loses_admin = target_role == "admin" and target_active and (new_role != "admin" or not new_active)
        if loses_admin and not allow_last_admin_override:
            active_admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE tenant_id = ? AND role = 'admin' AND is_active = ?",
                (tenant_id, db_bool(True, conn_dialect(conn))),
            ).fetchone()[0]
            if int(active_admins) <= 1:
                safe_rollback(conn)
                raise ConflictError("Cannot demote or deactivate the last active admin in this tenant.")

        now = time.time()
        conn.execute(
            "UPDATE users SET role = ?, email = ?, is_active = ? WHERE id = ? AND tenant_id = ?",
            (new_role, new_email, db_bool(new_active, conn_dialect(conn)), user_id, tenant_id),
        )
        revoked = 0
        deactivated = target_active and not new_active
        if deactivated:
            conn.execute(
                "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                (now, user_id),
            )
            revoked = _revoke_sessions_in_tx(conn, user_id, tenant_id=tenant_id)

        updated = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        conn.execute("COMMIT")
        return _safe_user_dict(updated), deactivated, revoked
    except (NotFoundError, ConflictError, PermissionError):
        raise
    except DB_INTEGRITY_ERRORS as exc:
        safe_rollback(conn)
        raise ConflictError("Email is already in use in this tenant.") from exc
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def update_user(
    user_id: str,
    tenant_id: str,
    *,
    actor_user_id: Optional[str] = None,
    role: Optional[str] = None,
    email: Any = _UNSET,
    is_active: Optional[bool] = None,
    allow_last_admin_override: bool = False,
    max_target_permissions: Optional[frozenset[str]] = None,
) -> Dict[str, Any]:
    if role is None and email is _UNSET and is_active is None:
        raise ValueError("Provide at least one field to update.")
    if role is not None and role not in VALID_ROLES:
        raise ValueError(f"Invalid role {role!r}; must be one of {VALID_ROLES}")
    clean_email = _UNSET if email is _UNSET else normalize_email(email)
    try:
        updated, deactivated, _ = _update_user_db(
            user_id,
            tenant_id,
            actor_user_id=actor_user_id,
            role=role,
            email=clean_email,
            is_active=is_active,
            allow_last_admin_override=allow_last_admin_override,
            max_target_permissions=max_target_permissions,
        )
    except (NotFoundError, ConflictError, PermissionError):
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to update user")
        raise PersistenceError("User store unavailable") from exc
    if deactivated and is_redis_enabled():
        session_store.revoke_user_sessions(user_id, tenant_id=tenant_id)
    return updated


@retry_on_locked()
def _fetch_user_auth_row(user_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        row = conn.execute(
            "SELECT id, tenant_id, username, role, is_active, password_hash "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


@retry_on_locked()
def _change_password_db(
    user_id: str,
    tenant_id: str,
    old_hash: str,
    new_hash: str,
    changed_at: str,
    now: float,
) -> Tuple[Dict[str, Any], int]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _advisory_lock_user(conn, user_id)
        cursor = conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? "
            "WHERE id = ? AND tenant_id = ? AND is_active = ? AND password_hash = ?",
            (new_hash, changed_at, user_id, tenant_id, db_bool(True, conn_dialect(conn)), old_hash),
        )
        if cursor.rowcount != 1:
            safe_rollback(conn)
            raise InvalidCredentialsError("Current password is invalid.")
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, user_id),
        )
        revoked = _revoke_sessions_in_tx(conn, user_id, tenant_id=tenant_id)
        row = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        conn.execute("COMMIT")
        return _safe_user_dict(row), revoked
    except InvalidCredentialsError:
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def change_password(user_id: str, tenant_id: str, current_password: str, new_password: str) -> Dict[str, Any]:
    """Verify current password, enforce policy, atomically update hash, invalidate reset tokens & sessions."""
    try:
        row = _fetch_user_auth_row(user_id, tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to fetch user for password change")
        raise PersistenceError("User store unavailable") from exc
    if row is None or not bool(row["is_active"]):
        verify_password(current_password, _DUMMY_PASSWORD_HASH)
        raise InvalidCredentialsError("Current password is invalid.")
    if not verify_password(current_password, row["password_hash"]):
        raise InvalidCredentialsError("Current password is invalid.")
    if new_password == current_password:
        raise ValueError("New password must differ from current password.")
    validate_password_policy(new_password)
    new_hash = hash_password(new_password)
    changed_at = _utc_now_iso()
    try:
        user_rec, revoked = _change_password_db(
            user_id, tenant_id, row["password_hash"], new_hash, changed_at, time.time()
        )
    except InvalidCredentialsError:
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to update password")
        raise PersistenceError("User store unavailable") from exc
    if is_redis_enabled():
        revoked = session_store.revoke_user_sessions(user_id, tenant_id=tenant_id)
    login_rate_limiter.clear_account_lockout(tenant_id, user_rec["username"], user_id=user_id)
    return {
        "user_id": user_rec["id"],
        "username": user_rec["username"],
        "role": user_rec["role"],
        "tenant_id": user_rec["tenant_id"],
        "password_changed_at": user_rec["password_changed_at"],
        "sessions_revoked": revoked,
    }


@retry_on_locked()
def _admin_reset_password_db(
    user_id: str,
    tenant_id: str,
    new_hash: str,
    changed_at: str,
    now: float,
) -> Tuple[Dict[str, Any], int]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _advisory_lock_user(conn, user_id)
        cursor = conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ? AND tenant_id = ?",
            (new_hash, changed_at, user_id, tenant_id),
        )
        if cursor.rowcount != 1:
            safe_rollback(conn)
            raise NotFoundError("User not found.")
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, user_id),
        )
        revoked = _revoke_sessions_in_tx(conn, user_id, tenant_id=tenant_id)
        row = conn.execute(
            "SELECT id, tenant_id, username, email, role, is_active, password_changed_at, created_at "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        conn.execute("COMMIT")
        return _safe_user_dict(row), revoked
    except NotFoundError:
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def admin_reset_password(user_id: str, tenant_id: str, new_password: str) -> Dict[str, Any]:
    """Reset a user's password out-of-band (CLI break-glass), revoking sessions & clearing lockouts."""
    validate_password_policy(new_password)
    new_hash = hash_password(new_password)
    try:
        user_rec, revoked = _admin_reset_password_db(user_id, tenant_id, new_hash, _utc_now_iso(), time.time())
    except NotFoundError:
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to reset password")
        raise PersistenceError("User store unavailable") from exc
    if is_redis_enabled():
        revoked = session_store.revoke_user_sessions(user_id, tenant_id=tenant_id)
    login_rate_limiter.clear_account_lockout(tenant_id, user_rec["username"], user_id=user_id)
    return {
        "user_id": user_rec["id"],
        "username": user_rec["username"],
        "tenant_id": user_rec["tenant_id"],
        "password_changed_at": user_rec["password_changed_at"],
        "sessions_revoked": revoked,
    }


@retry_on_locked()
def _create_reset_token_db(
    token_id: str,
    user_id: str,
    tenant_id: str,
    token_prefix: str,
    token_hash: str,
    now: float,
    expires_at: float,
    created_by: Optional[str],
    created_by_user_id: Optional[str],
    max_target_permissions: Optional[frozenset[str]] = None,
) -> Dict[str, Any]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _advisory_lock_user(conn, user_id)
        for_upd = " FOR UPDATE" if conn_dialect(conn) == "postgres" else ""
        target = conn.execute(
            f"SELECT id, role, is_active FROM users WHERE id = ? AND tenant_id = ?{for_upd}",
            (user_id, tenant_id),
        ).fetchone()
        if target is None:
            safe_rollback(conn)
            raise NotFoundError("User not found.")
        if max_target_permissions is not None and not ROLE_PERMISSIONS.get(target["role"], frozenset()).issubset(max_target_permissions):
            safe_rollback(conn)
            raise PermissionError("M2M clients cannot issue reset tokens for users with permissions exceeding their own.")
        if not bool(target["is_active"]):
            safe_rollback(conn)
            raise ConflictError("Cannot issue a reset token for an inactive user.")
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, user_id),
        )
        conn.execute(
            """
            INSERT INTO password_reset_tokens (
                id, tenant_id, user_id, token_prefix, token_hash,
                created_by, created_by_user_id, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (token_id, tenant_id, user_id, token_prefix, token_hash, created_by, created_by_user_id, expires_at),
        )
        row = conn.execute(
            "SELECT created_at FROM password_reset_tokens WHERE id = ?",
            (token_id,),
        ).fetchone()
        conn.execute("COMMIT")
        return {
            "token_prefix": token_prefix,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "expires_at": expires_at,
            "created_at": iso_str(row["created_at"]) if row is not None else _utc_now_iso(),
        }
    except (NotFoundError, ConflictError):
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def create_password_reset_token(
    user_id: str,
    tenant_id: str,
    *,
    ttl_seconds: Optional[int] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
    now: Optional[float] = None,
    max_target_permissions: Optional[frozenset[str]] = None,
) -> Dict[str, Any]:
    """Issue a single-use expiring password reset token, storing only its SHA-256 hash."""
    raw_ttl = settings.PASSWORD_RESET_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    if isinstance(raw_ttl, bool) or not isinstance(raw_ttl, int) or raw_ttl < 60 or raw_ttl > 86400:
        raise ValueError("ttl_seconds must be an integer between 60 and 86400.")
    ts = time.time() if now is None else float(now)
    raw_token = f"{RESET_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
    token_prefix = raw_token[:16]
    try:
        meta = _create_reset_token_db(
            new_id(),
            user_id,
            tenant_id,
            token_prefix,
            token_hash,
            ts,
            ts + raw_ttl,
            created_by,
            created_by_user_id,
            max_target_permissions=max_target_permissions,
        )
    except (NotFoundError, ConflictError, PermissionError):
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to issue password reset token")
        raise PersistenceError("Password reset store unavailable") from exc
    return {"reset_token": raw_token, **meta}


@retry_on_locked()
def _consume_reset_token_db(
    token_hash: str,
    new_hash: str,
    changed_at: str,
    now: float,
) -> Tuple[str, str, str, int]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT r.id AS token_id, r.token_hash, r.tenant_id, r.user_id, r.expires_at, r.used_at,
                   u.username, u.is_active AS user_active,
                   t.is_active AS tenant_active
            FROM password_reset_tokens r
            JOIN users u ON u.id = r.user_id AND u.tenant_id = r.tenant_id
            JOIN tenants t ON t.id = r.tenant_id
            WHERE r.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        candidate_hash = row["token_hash"] if row is not None else ""
        hash_ok = _digest_compare(token_hash, candidate_hash)
        if (
            row is None
            or not hash_ok
            or row["used_at"] is not None
            or float(row["expires_at"]) <= now
            or not bool(row["user_active"])
            or not bool(row["tenant_active"])
        ):
            safe_rollback(conn)
            raise InvalidResetTokenError("Password reset token is invalid or expired.")

        _advisory_lock_user(conn, row["user_id"])
        claim = conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? "
            "WHERE id = ? AND used_at IS NULL AND expires_at > ?",
            (now, row["token_id"], now),
        )
        if claim.rowcount != 1:
            safe_rollback(conn)
            raise InvalidResetTokenError("Password reset token is invalid or expired.")

        upd = conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? "
            "WHERE id = ? AND tenant_id = ? AND is_active = ?",
            (new_hash, changed_at, row["user_id"], row["tenant_id"], db_bool(True, conn_dialect(conn))),
        )
        if upd.rowcount != 1:
            safe_rollback(conn)
            raise InvalidResetTokenError("Password reset token is invalid or expired.")

        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, row["user_id"]),
        )
        revoked = _revoke_sessions_in_tx(conn, row["user_id"], tenant_id=row["tenant_id"])
        conn.execute("COMMIT")
        return row["user_id"], row["tenant_id"], row["username"], revoked
    except InvalidResetTokenError:
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def consume_password_reset_token(
    raw_token: str,
    new_password: str,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Validate policy, consume a single-use reset token atomically, rotate password, and revoke sessions."""
    validate_password_policy(new_password)
    # Hash unconditionally before the DB lookup so malformed, invalid, and valid tokens share identical KDF cost.
    new_hash = hash_password(new_password)
    clean_tok = raw_token.strip() if isinstance(raw_token, str) else ""
    if not _RESET_TOKEN_RE.match(clean_tok):
        raise InvalidResetTokenError("Password reset token is invalid or expired.")
    token_hash = hashlib.sha256(clean_tok.encode("ascii")).hexdigest()
    ts = time.time() if now is None else float(now)
    try:
        user_id, tenant_id, username, revoked = _consume_reset_token_db(token_hash, new_hash, _utc_now_iso(), ts)
    except InvalidResetTokenError:
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to consume password reset token")
        raise PersistenceError("Password reset store unavailable") from exc
    if is_redis_enabled():
        revoked = session_store.revoke_user_sessions(user_id, tenant_id=tenant_id)
    login_rate_limiter.clear_account_lockout(tenant_id, username, user_id=user_id)
    return {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "username": username,
        "sessions_revoked": revoked,
    }


@retry_on_locked()
def _replace_recovery_codes_db(
    user_id: str,
    tenant_id: str,
    expected_pw_hash: str,
    code_hashes: List[str],
) -> None:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _advisory_lock_user(conn, user_id)
        for_upd = " FOR UPDATE" if conn_dialect(conn) == "postgres" else ""
        live = conn.execute(
            f"SELECT is_active, password_hash FROM users WHERE id = ? AND tenant_id = ?{for_upd}",
            (user_id, tenant_id),
        ).fetchone()
        if live is None or not bool(live["is_active"]) or live["password_hash"] != expected_pw_hash:
            safe_rollback(conn)
            raise InvalidCredentialsError("Current password is invalid.")
        conn.execute("DELETE FROM user_recovery_codes WHERE user_id = ?", (user_id,))
        for ch in code_hashes:
            conn.execute(
                "INSERT INTO user_recovery_codes (id, tenant_id, user_id, code_hash) VALUES (?, ?, ?, ?)",
                (new_id(), tenant_id, user_id, ch),
            )
        conn.execute("COMMIT")
    except InvalidCredentialsError:
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def generate_recovery_codes(
    user_id: str,
    tenant_id: str,
    current_password: str,
    *,
    count: int = RECOVERY_CODE_COUNT,
) -> List[str]:
    """Re-authenticate user and atomically replace recovery codes with fresh per-user SHA-256 hashes."""
    try:
        row = _fetch_user_auth_row(user_id, tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to fetch user for recovery codes")
        raise PersistenceError("User store unavailable") from exc
    if row is None or not bool(row["is_active"]):
        verify_password(current_password, _DUMMY_PASSWORD_HASH)
        raise InvalidCredentialsError("Current password is invalid.")
    if not verify_password(current_password, row["password_hash"]):
        raise InvalidCredentialsError("Current password is invalid.")

    raw_codes: List[str] = []
    seen = set()
    while len(raw_codes) < count:
        norm = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(16))
        if norm not in seen:
            seen.add(norm)
            raw_codes.append(_format_recovery_code(norm))
    code_hashes = [_hash_recovery_code(user_id, _normalize_recovery_code(c)) for c in raw_codes]
    try:
        _replace_recovery_codes_db(user_id, tenant_id, row["password_hash"], code_hashes)
    except InvalidCredentialsError:
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to generate recovery codes")
        raise PersistenceError("Recovery code store unavailable") from exc
    return raw_codes


@retry_on_locked()
def _recover_with_code_db(
    tenant_key: str,
    clean_user: str,
    norm_code: str,
    new_hash: str,
    changed_at: str,
    now: float,
) -> Tuple[str, str, str, int, int]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        tenant = _resolve_tenant_row_in_conn(conn, tenant_key)
        if tenant is None or not bool(tenant["is_active"]):
            safe_rollback(conn)
            raise InvalidCredentialsError("Account recovery credentials are invalid.")
        tid = tenant["id"]
        user_row = conn.execute(
            "SELECT id, username, is_active FROM users WHERE tenant_id = ? AND lower(username) = lower(?)",
            (tid, clean_user),
        ).fetchone()
        if user_row is None or not bool(user_row["is_active"]) or not norm_code:
            safe_rollback(conn)
            raise InvalidCredentialsError("Account recovery credentials are invalid.")
        uid = user_row["id"]
        _advisory_lock_user(conn, uid)
        code_hash = _hash_recovery_code(uid, norm_code)
        claim = conn.execute(
            "UPDATE user_recovery_codes SET used_at = ? "
            "WHERE user_id = ? AND tenant_id = ? AND code_hash = ? AND used_at IS NULL",
            (now, uid, tid, code_hash),
        )
        if claim.rowcount != 1:
            safe_rollback(conn)
            raise InvalidCredentialsError("Account recovery credentials are invalid.")
        upd = conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? "
            "WHERE id = ? AND tenant_id = ? AND is_active = ?",
            (new_hash, changed_at, uid, tid, db_bool(True, conn_dialect(conn))),
        )
        if upd.rowcount != 1:
            safe_rollback(conn)
            raise InvalidCredentialsError("Account recovery credentials are invalid.")
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, uid),
        )
        revoked = _revoke_sessions_in_tx(conn, uid, tenant_id=tid)
        remaining = conn.execute(
            "SELECT COUNT(*) FROM user_recovery_codes WHERE user_id = ? AND used_at IS NULL",
            (uid,),
        ).fetchone()[0]
        conn.execute("COMMIT")
        return uid, tid, user_row["username"], int(remaining), revoked
    except InvalidCredentialsError:
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def recover_account_with_code(
    username: str,
    recovery_code: str,
    new_password: str,
    *,
    tenant_slug: Optional[str] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Validate policy, consume one recovery code atomically, rotate password, revoke sessions & clear lockouts."""
    validate_password_policy(new_password)
    # Hash unconditionally before the DB lookup so valid and invalid attempts share identical KDF cost.
    new_hash = hash_password(new_password)
    target_tenant_key = (tenant_slug or DEFAULT_TENANT_ID).strip()
    clean_user = (username or "").strip()
    norm_code = _normalize_recovery_code(recovery_code)
    ts = time.time() if now is None else float(now)
    try:
        uid, tid, resolved_user, remaining, revoked = _recover_with_code_db(
            target_tenant_key, clean_user, norm_code, new_hash, _utc_now_iso(), ts
        )
    except InvalidCredentialsError:
        raise
    except DB_ERRORS as exc:
        log.exception("Failed to recover account")
        raise PersistenceError("Recovery store unavailable") from exc
    if is_redis_enabled():
        revoked = session_store.revoke_user_sessions(uid, tenant_id=tid)
    login_rate_limiter.clear_account_lockout(tid, resolved_user, user_id=uid)
    return {
        "user_id": uid,
        "tenant_id": tid,
        "username": resolved_user,
        "remaining_recovery_codes": remaining,
        "sessions_revoked": revoked,
    }


def ensure_bootstrap_user(
    username: str,
    password: str,
    role: str = "admin",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> Optional[Dict[str, Any]]:
    """Idempotently create a bootstrap user if not already present in the tenant."""
    clean_user = (username or "").strip()
    if not clean_user or not password:
        return None
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role {role!r}; must be one of {VALID_ROLES}")
    init_db()
    tenant = get_tenant(tenant_id)
    if tenant is None:
        raise ValueError(f"Unknown tenant: {tenant_id!r}")
    resolved_tid = tenant["id"]

    def _find_existing() -> Optional[Dict[str, Any]]:
        conn = _get_read_conn(timeout=5.0)
        try:
            existing = conn.execute(
                "SELECT id, tenant_id, username, role, is_active FROM users "
                "WHERE tenant_id = ? AND lower(username) = lower(?)",
                (resolved_tid, clean_user),
            ).fetchone()
            if existing is None:
                return None
            out = dict(existing)
            out["is_active"] = bool(out["is_active"])
            return out
        finally:
            conn.close()

    found = _find_existing()
    if found is not None:
        return found
    try:
        return create_user(clean_user, password, role=role, tenant_id=resolved_tid)
    except ValueError:
        # Concurrent worker inserted the same user between check and insert.
        return _find_existing()


@retry_on_locked()
def _lookup_auth_records(target_tenant_key: str, clean_user: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], int]:
    conn = _get_read_conn(timeout=5.0)
    try:
        tenant_row = conn.execute(
            "SELECT id, slug, name, industry, is_active "
            "FROM tenants WHERE id = ? OR lower(slug) = lower(?) "
            "ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END LIMIT 1",
            (target_tenant_key, target_tenant_key, target_tenant_key),
        ).fetchone()
        if tenant_row is None:
            return None, None, 1
        tenant = dict(tenant_row)
        tid = tenant["id"]
        user_row = conn.execute(
            "SELECT id, tenant_id, username, password_hash, role, is_active "
            "FROM users WHERE tenant_id = ? AND lower(username) = lower(?)",
            (tid, clean_user),
        ).fetchone()
        default_user_count = 1
        if user_row is None and tid == DEFAULT_TENANT_ID:
            default_user_count = conn.execute(
                "SELECT COUNT(*) FROM users WHERE tenant_id = ?",
                (DEFAULT_TENANT_ID,),
            ).fetchone()[0]
        return tenant, (dict(user_row) if user_row is not None else None), default_user_count
    finally:
        conn.close()


def authenticate_user(
    username: str,
    password: str,
    *,
    tenant_slug: Optional[str] = None,
    compare_fn: Callable[[bytes, bytes], bool] = hmac.compare_digest,
) -> Optional[Dict[str, Any]]:
    """Authenticate username/password against tenant-scoped users table (salted KDF).

    Preserves constant-time fixed-length 32-byte digest comparisons on BOTH username
    and password so unknown users cannot be enumerated by response timing.
    In non-production dev/test mode when no DB users have been provisioned in the default
    tenant, falls back to settings.ADMIN_USER / settings.ADMIN_PASSWORD so unbootstrapped
    test fixtures continue to work without storing plaintext passwords in SQLite.
    """
    target_tenant_key = (tenant_slug or DEFAULT_TENANT_ID).strip()
    clean_user = (username or "").strip()

    try:
        tenant, user_row, default_user_count = _lookup_auth_records(target_tenant_key, clean_user)
    except DB_ERRORS as exc:
        log.exception("User authentication failed due to database error")
        raise PersistenceError("Authentication store unavailable") from exc

    if tenant is None or not tenant["is_active"]:
        _digest_compare(clean_user.lower(), "", compare_fn=compare_fn)
        verify_password(password, _DUMMY_PASSWORD_HASH, compare_fn=compare_fn)
        return None

    tid = tenant["id"]
    if user_row is not None:
        user_ok = _digest_compare(clean_user.lower(), user_row["username"].lower(), compare_fn=compare_fn)
        pass_ok = verify_password(password, user_row["password_hash"], compare_fn=compare_fn)
        if user_ok and pass_ok and bool(user_row["is_active"]) and user_row["role"] in VALID_ROLES:
            return {
                "user_id": user_row["id"],
                "username": user_row["username"],
                "role": user_row["role"],
                "tenant_id": tid,
                "tenant_name": tenant["name"],
                "tenant_industry": tenant["industry"],
            }
        return None

    env = (settings.ENVIRONMENT or "development").strip().lower()
    if tid == DEFAULT_TENANT_ID and env in ("development", "dev", "test", "testing") and default_user_count == 0:
        # Unbootstrapped dev/test fallback: constant-time check on both credentials (exact 2 compare calls).
        user_ok = _digest_compare(clean_user.lower(), settings.ADMIN_USER.lower(), compare_fn=compare_fn)
        pass_ok = _digest_compare(password, settings.ADMIN_PASSWORD, compare_fn=compare_fn)
        if user_ok and pass_ok:
            return {
                "user_id": f"bootstrap:{settings.ADMIN_USER.lower()}",
                "username": settings.ADMIN_USER,
                "role": "admin",
                "tenant_id": DEFAULT_TENANT_ID,
                "tenant_name": settings.TARGET_ORGANIZATION,
                "tenant_industry": settings.TARGET_INDUSTRY,
            }
        return None

    # Unknown user in production or populated tenant: pay full dummy KDF cost.
    _digest_compare(clean_user.lower(), "", compare_fn=compare_fn)
    verify_password(password, _DUMMY_PASSWORD_HASH, compare_fn=compare_fn)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage Assay tenants and RBAC users.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_tenant = sub.add_parser("create-tenant", help="Create a new isolated tenant.")
    p_tenant.add_argument("--slug", required=True)
    p_tenant.add_argument("--name", required=True)
    p_tenant.add_argument("--industry", default=settings.TARGET_INDUSTRY)

    p_user = sub.add_parser("create-user", help="Create a tenant-scoped RBAC user.")
    p_user.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_user.add_argument("--username", required=True)
    p_user.add_argument("--email", default=None)
    p_user.add_argument("--password", default=None, help="Password (or set USER_PASSWORD env var).")
    p_user.add_argument("--role", choices=VALID_ROLES, default="operator")

    p_reset = sub.add_parser("reset-password", help="Reset a user's password and revoke sessions.")
    p_reset.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_reset.add_argument("--username", required=True)
    p_reset.add_argument("--password", default=None, help="New password (or set USER_PASSWORD env var).")

    p_tok = sub.add_parser("issue-reset-token", help="Issue a single-use expiring password reset token.")
    p_tok.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_tok.add_argument("--username", required=True)
    p_tok.add_argument("--ttl", type=int, default=None, help="TTL in seconds (60..86400).")

    p_deact = sub.add_parser("deactivate-user", help="Deactivate a user and revoke sessions & reset tokens.")
    p_deact.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_deact.add_argument("--username", required=True)
    p_deact.add_argument("--force", action="store_true", help="Allow deactivating the last active admin.")

    p_react = sub.add_parser("reactivate-user", help="Reactivate a deactivated user.")
    p_react.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_react.add_argument("--username", required=True)

    p_unlock = sub.add_parser("unlock-user", help="Clear login and recovery lockouts for a user.")
    p_unlock.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_unlock.add_argument("--username", required=True)

    p_revoke = sub.add_parser("revoke-sessions", help="Revoke all active sessions for a user.")
    p_revoke.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_revoke.add_argument("--username", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "create-tenant":
            res = create_tenant(args.slug, args.name, args.industry)
            print(f"Created tenant {res['id']} ({res['name']})")
        elif args.cmd == "create-user":
            pw = args.password if args.password is not None else os.environ.get("USER_PASSWORD", "")
            if not pw:
                raise SystemExit("Provide --password or USER_PASSWORD env var.")
            res = create_user(
                args.username,
                pw,
                role=args.role,
                tenant_id=args.tenant,
                email=args.email,
                enforce_policy=True,
            )
            print(f"Created user {res['username']} (role={res['role']}, tenant={res['tenant_id']})")
        else:
            user = get_user_by_username(args.username, args.tenant)
            if user is None:
                raise SystemExit(f"User '{args.username}' not found in tenant '{args.tenant}'.")
            if args.cmd == "reset-password":
                pw = args.password if args.password is not None else os.environ.get("USER_PASSWORD", "")
                if not pw:
                    raise SystemExit("Provide --password or USER_PASSWORD env var.")
                res = admin_reset_password(user["id"], user["tenant_id"], pw)
                print(
                    f"Reset password for {res['username']} "
                    f"(tenant={res['tenant_id']}, sessions_revoked={res['sessions_revoked']})"
                )
            elif args.cmd == "issue-reset-token":
                res = create_password_reset_token(
                    user["id"],
                    user["tenant_id"],
                    ttl_seconds=args.ttl,
                    created_by="cli",
                )
                print(res["reset_token"])
            elif args.cmd == "deactivate-user":
                update_user(
                    user["id"],
                    user["tenant_id"],
                    is_active=False,
                    allow_last_admin_override=bool(args.force),
                )
                print(f"Deactivated user {user['username']} (tenant={user['tenant_id']})")
            elif args.cmd == "reactivate-user":
                update_user(user["id"], user["tenant_id"], is_active=True)
                print(f"Reactivated user {user['username']} (tenant={user['tenant_id']})")
            elif args.cmd == "unlock-user":
                login_rate_limiter.clear_account_lockout(user["tenant_id"], user["username"], user_id=user["id"])
                print(f"Unlocked user {user['username']} (tenant={user['tenant_id']})")
            elif args.cmd == "revoke-sessions":
                count = session_store.revoke_user_sessions(user["id"], tenant_id=user["tenant_id"])
                print(f"Revoked {count} session(s) for {user['username']} (tenant={user['tenant_id']})")
    except (ValueError, ConflictError, NotFoundError, PersistenceError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
