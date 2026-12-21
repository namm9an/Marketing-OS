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
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from app.core.config import settings
from app.core.exceptions import PersistenceError
from app.core.primitives import new_id
from app.db.backend import DB_ERRORS, DB_INTEGRITY_ERRORS, conn_dialect, db_bool, get_pg_connection, is_postgres, iso_str
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback

log = logging.getLogger(__name__)

DEFAULT_TENANT_ID = "default"
GLOBAL_TENANT_ID = "global"
VALID_ROLES = ("viewer", "operator", "cmo_reviewer", "admin")

_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")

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
    if not eff_org or not eff_industry:
        if same_ctx and ctx is not None:
            eff_org = eff_org or ctx.tenant_name
            eff_industry = eff_industry or ctx.tenant_industry
        elif eff_tenant != DEFAULT_TENANT_ID:
            try:
                t_row = get_tenant(eff_tenant)
            except PersistenceError:
                t_row = None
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


@retry_on_locked()
def _get_user_by_id_db(user_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        row = conn.execute(
            "SELECT id, tenant_id, username, role, is_active "
            "FROM users WHERE id = ? AND tenant_id = ?",
            (user_id, tenant_id),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["is_active"] = bool(out["is_active"])
        return out
    finally:
        conn.close()


def get_user_by_id(user_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    """Fetch live user record (active flag & current role) for per-request session validation."""
    if not user_id or not tenant_id:
        return None
    try:
        return _get_user_by_id_db(user_id, tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to read user")
        raise PersistenceError("User store unavailable") from exc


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
    pw_hash: str,
    role: str,
    is_active: bool,
) -> Dict[str, Any]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        tenant_row = conn.execute(
            "SELECT id FROM tenants WHERE id = ? OR lower(slug) = lower(?) "
            "ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END LIMIT 1",
            (tenant_id, tenant_id, tenant_id),
        ).fetchone()
        if tenant_row is None:
            safe_rollback(conn)
            raise ValueError(f"Unknown tenant: {tenant_id!r}")
        resolved_tid = tenant_row["id"]
        conn.execute(
            """
            INSERT INTO users (id, tenant_id, username, password_hash, role, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, resolved_tid, clean_user, pw_hash, role, db_bool(is_active, conn_dialect(conn))),
        )
        conn.execute("COMMIT")
        return {
            "id": user_id,
            "tenant_id": resolved_tid,
            "username": clean_user,
            "role": role,
            "is_active": bool(is_active),
        }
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
) -> Dict[str, Any]:
    clean_user = (username or "").strip()
    if not clean_user:
        raise ValueError("Username must be non-empty")
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role {role!r}; must be one of {VALID_ROLES}")
    pw_hash = hash_password(password)
    user_id = new_id()
    try:
        return _create_user_db(user_id, tenant_id, clean_user, pw_hash, role, is_active)
    except DB_INTEGRITY_ERRORS as exc:
        raise ValueError(f"User '{clean_user}' already exists in tenant '{tenant_id}'") from exc
    except DB_ERRORS as exc:
        log.exception("Failed to create user")
        raise PersistenceError("User store unavailable") from exc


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
    p_user.add_argument("--password", default=None, help="Password (or set USER_PASSWORD env var).")
    p_user.add_argument("--role", choices=VALID_ROLES, default="operator")

    args = parser.parse_args()
    if args.cmd == "create-tenant":
        res = create_tenant(args.slug, args.name, args.industry)
        print(f"Created tenant {res['id']} ({res['name']})")
    elif args.cmd == "create-user":
        pw = args.password or os.environ.get("USER_PASSWORD", "")
        if not pw:
            raise SystemExit("Provide --password or USER_PASSWORD env var.")
        res = create_user(args.username, pw, role=args.role, tenant_id=args.tenant)
        print(f"Created user {res['username']} (role={res['role']}, tenant={res['tenant_id']})")


if __name__ == "__main__":
    main()
