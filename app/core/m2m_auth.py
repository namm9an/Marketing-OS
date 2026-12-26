"""Machine-to-Machine (M2M) Authentication: Scoped API Keys & JWKS OIDC JWT Verification.

Security invariants:
  - Raw API keys (`assay_k_...`) are returned once at provisioning and NEVER stored in DB or logs;
    only their SHA-256 hex digest + short display prefix are persisted.
  - Constant-time fixed-length 32-byte digest comparisons prevent timing oracles.
  - JWKS JWT verification strictly allows only asymmetric algorithms (`RS256`, `ES256`, `EdDSA`),
    rejecting `alg: none` and `HS*` algorithm confusion attacks, and completely ignoring attacker-
    controlled `jku` / `x5u` / `jwk` JWT headers.
  - Effective permissions are the strict intersection `ROLE_PERMISSIONS[role] & token_scopes`
    so scopes can never escalate beyond the assigned role ceiling.
  - Explicit `Authorization` or `X-API-Key` headers fail closed (HTTP 401) and never fall back
    to an ambient browser session cookie.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import secrets
import socket
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app.core.auth import (
    DEFAULT_TENANT_ID,
    ROLE_PERMISSIONS,
    VALID_ROLES,
    get_tenant,
)
from app.core.config import Settings, settings
from app.core.exceptions import PersistenceError
from app.core.http_client import get_http_client
from app.core.primitives import new_id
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
from app.services.llm_service import redact_credentials

log = logging.getLogger(__name__)

M2M_KEY_PREFIX = "assay_k_"
VALID_M2M_SCOPES = frozenset({"read", "execute_ai", "review_decision", "manage_users"})
ALLOWED_JWT_ALGS = frozenset({"RS256", "ES256", "EdDSA"})
_MAX_JWKS_BYTES = 256 * 1024
_MAX_JWKS_KEYS = 50
_JWKS_MIN_REFRESH_INTERVAL_SECONDS = 10.0
_DUMMY_KEY_HASH = hashlib.sha256(b"assay-m2m-dummy-timing-guard-2026").hexdigest()


@dataclass(frozen=True)
class M2MPrincipal:
    auth_method: str  # "api_key" | "jwt"
    client_id: str
    subject: str
    tenant_id: str
    tenant_name: str
    tenant_industry: str
    role: str
    scopes: frozenset[str]
    effective_permissions: frozenset[str]
    daily_limit: int
    burst_limit: int
    owner_username: Optional[str] = None
    owner_user_id: Optional[str] = None


def effective_permissions_for(role: str, scopes: Iterable[str]) -> frozenset[str]:
    """Permission lattice: ROLE_PERMISSIONS[role] ∩ scopes (never union)."""
    if role not in VALID_ROLES:
        return frozenset()
    clean_scopes = frozenset(str(s).strip() for s in scopes if str(s).strip() in VALID_M2M_SCOPES)
    return frozenset(ROLE_PERMISSIONS.get(role, frozenset())) & clean_scopes


def _is_valid_ascii_token(token: str) -> bool:
    if not isinstance(token, str) or not token or len(token) > 8192:
        return False
    return all(33 <= ord(ch) <= 126 for ch in token)


def hash_m2m_key(raw_key: str) -> str:
    if not _is_valid_ascii_token(raw_key):
        raise ValueError("Invalid M2M API key format")
    return hashlib.sha256(raw_key.encode("ascii")).hexdigest()


def _const_time_digest_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(
        hashlib.sha256(a.encode("utf-8")).digest(),
        hashlib.sha256(b.encode("utf-8")).digest(),
    )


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


def _resolve_active_tenant(tenant_id: str) -> Optional[Tuple[str, str, str]]:
    tid = (tenant_id or "").strip()
    if not tid:
        return None
    tenant = get_tenant(tid)
    if tenant is None:
        if tid == DEFAULT_TENANT_ID:
            return DEFAULT_TENANT_ID, settings.TARGET_ORGANIZATION, settings.TARGET_INDUSTRY
        return None
    if not tenant.get("is_active"):
        return None
    if tenant["id"] == DEFAULT_TENANT_ID:
        return DEFAULT_TENANT_ID, settings.TARGET_ORGANIZATION, settings.TARGET_INDUSTRY
    return tenant["id"], tenant["name"], tenant["industry"]


# --- Scoped M2M API Keys -----------------------------------------------------------


def _normalize_scopes(scopes: Iterable[str]) -> List[str]:
    clean: List[str] = []
    seen = set()
    for raw in scopes:
        s = str(raw or "").strip()
        if not s:
            continue
        if s not in VALID_M2M_SCOPES:
            raise ValueError(f"Unsupported M2M scope {s!r}; allowed: {sorted(VALID_M2M_SCOPES)}")
        if s not in seen:
            seen.add(s)
            clean.append(s)
    if not clean:
        raise ValueError("At least one valid M2M scope is required")
    return clean


@retry_on_locked()
def _insert_m2m_key_db(
    key_id: str,
    tenant_id: str,
    name: str,
    key_prefix: str,
    key_hash: str,
    role: str,
    scopes: List[str],
    daily_limit: int,
    burst_limit: int,
    expires_at: Optional[float],
    created_by: Optional[str],
    created_by_user_id: Optional[str],
) -> Dict[str, Any]:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        tenant_row = conn.execute(
            "SELECT id, is_active FROM tenants WHERE id = ? OR lower(slug) = lower(?) "
            "ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END LIMIT 1",
            (tenant_id, tenant_id, tenant_id),
        ).fetchone()
        if tenant_row is None or not bool(tenant_row["is_active"]):
            safe_rollback(conn)
            raise ValueError(f"Unknown or inactive tenant: {tenant_id!r}")
        resolved_tid = tenant_row["id"]
        scopes_payload = json.dumps(scopes)
        if conn_dialect(conn) == "postgres":
            conn.execute(
                """
                INSERT INTO m2m_api_keys (
                    id, tenant_id, name, key_prefix, key_hash, role, scopes_json,
                    daily_limit, burst_limit, created_by, created_by_user_id, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?::jsonb, ?, ?, ?, ?, ?)
                """,
                (
                    key_id,
                    resolved_tid,
                    name,
                    key_prefix,
                    key_hash,
                    role,
                    scopes_payload,
                    daily_limit,
                    burst_limit,
                    created_by,
                    created_by_user_id,
                    expires_at,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO m2m_api_keys (
                    id, tenant_id, name, key_prefix, key_hash, role, scopes_json,
                    daily_limit, burst_limit, created_by, created_by_user_id, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key_id,
                    resolved_tid,
                    name,
                    key_prefix,
                    key_hash,
                    role,
                    scopes_payload,
                    daily_limit,
                    burst_limit,
                    created_by,
                    created_by_user_id,
                    expires_at,
                ),
            )
        conn.execute("COMMIT")
        return {
            "id": key_id,
            "tenant_id": resolved_tid,
            "name": name,
            "key_prefix": key_prefix,
            "role": role,
            "scopes": scopes,
            "daily_limit": daily_limit,
            "burst_limit": burst_limit,
            "expires_at": expires_at,
        }
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def create_m2m_api_key(
    name: str,
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
    role: str = "operator",
    scopes: Iterable[str] = ("read", "execute_ai"),
    daily_limit: Optional[int] = None,
    burst_limit: Optional[int] = None,
    expires_in_seconds: Optional[float] = None,
    expires_at: Optional[float] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Provision a scoped M2M API key, persisting ONLY its SHA-256 hash."""
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > 120:
        raise ValueError("API key name must be 1..120 characters")
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role {role!r}; must be one of {VALID_ROLES}")
    clean_scopes = _normalize_scopes(scopes)
    d_limit = max(1, int(daily_limit if daily_limit is not None else settings.M2M_DEFAULT_DAILY_LIMIT))
    b_limit = max(1, int(burst_limit if burst_limit is not None else settings.M2M_DEFAULT_BURST_LIMIT))
    eff_expires = expires_at
    if eff_expires is None and expires_in_seconds is not None:
        if not math.isfinite(float(expires_in_seconds)) or float(expires_in_seconds) <= 0:
            raise ValueError("expires_in_seconds must be a finite positive number")
        eff_expires = time.time() + float(expires_in_seconds)
    if eff_expires is not None and not math.isfinite(float(eff_expires)):
        raise ValueError("expires_at must be a finite timestamp")

    raw_secret = f"{M2M_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_prefix = raw_secret[:16]
    key_hash = hash_m2m_key(raw_secret)
    key_id = new_id()
    try:
        record = _insert_m2m_key_db(
            key_id,
            tenant_id,
            clean_name,
            key_prefix,
            key_hash,
            role,
            clean_scopes,
            d_limit,
            b_limit,
            eff_expires,
            created_by,
            created_by_user_id,
        )
    except DB_INTEGRITY_ERRORS as exc:
        raise ValueError("Could not create unique M2M API key") from exc
    except DB_ERRORS as exc:
        log.exception("Failed to create M2M API key")
        raise PersistenceError("M2M key store unavailable") from exc

    return {**record, "api_key": raw_secret}


@retry_on_locked()
def _list_m2m_keys_db(tenant_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        safe_limit = max(1, min(int(limit), 500))
        rows = conn.execute(
            """
            SELECT id, tenant_id, name, key_prefix, role, scopes_json,
                   daily_limit, burst_limit, created_by, created_at,
                   expires_at, revoked_at, last_used_at
            FROM m2m_api_keys
            WHERE tenant_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (tenant_id, safe_limit),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        now = time.time()
        for row in rows:
            d = dict(row)
            scopes = safe_json_loads(d.pop("scopes_json", "[]"), default=[])
            d["scopes"] = scopes if isinstance(scopes, list) else []
            d["created_at"] = iso_str(d.get("created_at"))
            exp_val = d.get("expires_at")
            exp_ok = exp_val is None or (math.isfinite(float(exp_val)) and float(exp_val) > now)
            d["active"] = d.get("revoked_at") is None and exp_ok
            out.append(d)
        return out
    finally:
        conn.close()


def list_m2m_api_keys(tenant_id: str = DEFAULT_TENANT_ID) -> List[Dict[str, Any]]:
    try:
        return _list_m2m_keys_db(tenant_id)
    except DB_ERRORS as exc:
        log.exception("Failed to list M2M API keys")
        raise PersistenceError("M2M key store unavailable") from exc


@retry_on_locked()
def _revoke_m2m_key_db(key_id: str, tenant_id: str, now: float) -> bool:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE m2m_api_keys SET revoked_at = ? WHERE id = ? AND tenant_id = ? AND revoked_at IS NULL",
            (now, key_id, tenant_id),
        )
        changed = (cur.rowcount or 0) > 0
        conn.execute("COMMIT")
        return changed
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def revoke_m2m_api_key(key_id: str, tenant_id: str = DEFAULT_TENANT_ID) -> bool:
    if not (key_id or "").strip():
        return False
    try:
        return _revoke_m2m_key_db(key_id.strip(), tenant_id, time.time())
    except DB_ERRORS as exc:
        log.exception("Failed to revoke M2M API key")
        raise PersistenceError("M2M key store unavailable") from exc


@retry_on_locked()
def _lookup_m2m_key_by_hash(key_hash: str) -> Optional[Dict[str, Any]]:
    conn = _get_read_conn(timeout=5.0)
    try:
        row = conn.execute(
            """
            SELECT k.id, k.tenant_id, k.name, k.key_prefix, k.key_hash, k.role, k.scopes_json,
                   k.daily_limit, k.burst_limit, k.created_by, k.created_by_user_id,
                   k.expires_at, k.revoked_at,
                   t.name AS tenant_name, t.industry AS tenant_industry, t.is_active AS tenant_active
            FROM m2m_api_keys k
            JOIN tenants t ON t.id = k.tenant_id
            WHERE k.key_hash = ?
            LIMIT 1
            """,
            (key_hash,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def authenticate_m2m_api_key(raw_key: str) -> Optional[M2MPrincipal]:
    """Validate an M2M API key in constant time with a single read query (no write locks)."""
    if not _is_valid_ascii_token(raw_key):
        _const_time_digest_eq("invalid", _DUMMY_KEY_HASH)
        return None
    presented_hash = hash_m2m_key(raw_key)
    try:
        row = _lookup_m2m_key_by_hash(presented_hash)
    except DB_ERRORS as exc:
        log.exception("M2M API key lookup failed due to DB error")
        raise PersistenceError("Authentication store unavailable") from exc

    stored_hash = row["key_hash"] if row is not None else _DUMMY_KEY_HASH
    hash_ok = _const_time_digest_eq(presented_hash, stored_hash)
    if row is None or not hash_ok:
        return None
    if row.get("revoked_at") is not None:
        return None
    now = time.time()
    exp_raw = row.get("expires_at")
    if exp_raw is not None:
        try:
            exp_val = float(exp_raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(exp_val) or exp_val <= now:
            return None
    role = str(row.get("role") or "")
    if role not in VALID_ROLES:
        return None
    if not bool(row.get("tenant_active")):
        return None
    tid = str(row.get("tenant_id") or "")
    if tid == DEFAULT_TENANT_ID:
        t_name = settings.TARGET_ORGANIZATION
        t_ind = settings.TARGET_INDUSTRY
    else:
        t_name = str(row.get("tenant_name") or settings.TARGET_ORGANIZATION)
        t_ind = str(row.get("tenant_industry") or settings.TARGET_INDUSTRY)
    raw_scopes = safe_json_loads(row.get("scopes_json"), default=[])
    if not isinstance(raw_scopes, list):
        raw_scopes = []
    scopes = frozenset(str(s).strip() for s in raw_scopes if str(s).strip() in VALID_M2M_SCOPES)
    eff_perms = effective_permissions_for(role, scopes)
    return M2MPrincipal(
        auth_method="api_key",
        client_id=str(row["id"]),
        subject=f"m2m:{row['name']}",
        tenant_id=tid,
        tenant_name=t_name,
        tenant_industry=t_ind,
        role=role,
        scopes=scopes,
        effective_permissions=eff_perms,
        daily_limit=max(1, int(row.get("daily_limit") or settings.M2M_DEFAULT_DAILY_LIMIT)),
        burst_limit=max(1, int(row.get("burst_limit") or settings.M2M_DEFAULT_BURST_LIMIT)),
        owner_username=row.get("created_by"),
        owner_user_id=row.get("created_by_user_id"),
    )


# --- JWKS OIDC JWT Verification ----------------------------------------------------


def _b64url_decode(segment: str) -> bytes:
    if not segment or not _is_valid_ascii_token(segment):
        raise ValueError("Invalid base64url segment")
    if any(ch in segment for ch in ("+", "/", "=")):
        raise ValueError("Non-canonical base64url characters")
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def _strict_json_loads(raw_text: str) -> Any:
    def _reject_constant(tok: str) -> Any:
        raise ValueError(f"Non-standard JSON constant not allowed: {tok}")

    return json.loads(raw_text, parse_constant=_reject_constant)


def _public_key_from_jwk(jwk: Dict[str, Any]):
    kty = str(jwk.get("kty") or "").upper()
    if kty == "RSA":
        n_val = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
        e_val = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
        return rsa.RSAPublicNumbers(e_val, n_val).public_key()
    if kty == "EC":
        crv = str(jwk.get("crv") or "")
        if crv != "P-256":
            raise ValueError(f"Unsupported EC curve: {crv!r}")
        x_val = int.from_bytes(_b64url_decode(str(jwk["x"])), "big")
        y_val = int.from_bytes(_b64url_decode(str(jwk["y"])), "big")
        return ec.EllipticCurvePublicNumbers(x_val, y_val, ec.SECP256R1()).public_key()
    if kty == "OKP":
        crv = str(jwk.get("crv") or "")
        if crv != "Ed25519":
            raise ValueError(f"Unsupported OKP curve: {crv!r}")
        return ed25519.Ed25519PublicKey.from_public_bytes(_b64url_decode(str(jwk["x"])))
    raise ValueError(f"Unsupported JWK kty: {kty!r}")


def _verify_jwt_signature(alg: str, pub_key: Any, signing_input: bytes, signature: bytes) -> bool:
    try:
        if alg == "RS256":
            if not isinstance(pub_key, rsa.RSAPublicKey):
                return False
            pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            return True
        if alg == "ES256":
            if not isinstance(pub_key, ec.EllipticCurvePublicKey) or len(signature) != 64:
                return False
            r_int = int.from_bytes(signature[:32], "big")
            s_int = int.from_bytes(signature[32:], "big")
            der_sig = encode_dss_signature(r_int, s_int)
            pub_key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
            return True
        if alg == "EdDSA":
            if not isinstance(pub_key, ed25519.Ed25519PublicKey):
                return False
            pub_key.verify(signature, signing_input)
            return True
        return False
    except (InvalidSignature, ValueError, TypeError):
        return False


def _is_safe_jwks_url(url: str, *, resolve_dns: bool = False) -> bool:
    cleaned = (url or "").strip()
    if not cleaned:
        return False
    env = (settings.ENVIRONMENT or "development").strip().lower()
    is_prod = env not in ("development", "dev", "test", "testing")
    try:
        Settings._validate_external_https_url(cleaned, field_name="M2M_JWKS_URL", strict_prod=is_prod)
    except ValueError:
        return False
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if resolve_dns and Settings._parse_literal_or_alt_ip(host) is None:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError:
            infos = []
        for info in infos:
            ip_str = info[4][0]
            try:
                addr = ipaddress.ip_address(ip_str)
                if addr.version == 6 and addr.ipv4_mapped is not None:
                    addr = addr.ipv4_mapped
                if addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
                    return False
                if is_prod and (addr.is_private or addr.is_loopback):
                    return False
            except ValueError:
                return False
    return True


class JWKSCache:
    """Thread-safe TTL + non-blocking single-flight stale-while-revalidate JWKS cache."""

    def __init__(self, fetcher: Optional[Callable[[str], Dict[str, Any]]] = None):
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._fetcher = fetcher
        self._cached_url: str = ""
        self._keys: List[Dict[str, Any]] = []
        self._fetched_at: float = 0.0
        self._last_refresh_attempt: float = 0.0

    def reset(self) -> None:
        with self._lock:
            self._cached_url = ""
            self._keys = []
            self._fetched_at = 0.0
            self._last_refresh_attempt = 0.0

    def set_fetcher(self, fetcher: Optional[Callable[[str], Dict[str, Any]]]) -> None:
        with self._lock:
            self._fetcher = fetcher
            self._keys = []
            self._fetched_at = 0.0
            self._last_refresh_attempt = 0.0

    def _fetch_remote(self, jwks_url: str, fetcher: Optional[Callable[[str], Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
        if not _is_safe_jwks_url(jwks_url, resolve_dns=(fetcher is None)):
            log.warning("Refusing unsafe M2M_JWKS_URL")
            return None
        if fetcher is not None:
            doc = fetcher(jwks_url)
        else:
            with get_http_client().stream("GET", jwks_url, timeout=5.0, headers={"Accept": "application/json"}) as resp:
                if resp.status_code != 200:
                    log.warning("JWKS fetch failed with status=%s", resp.status_code)
                    return None
                chunks: List[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > _MAX_JWKS_BYTES:
                        log.warning("JWKS response exceeded %s byte limit", _MAX_JWKS_BYTES)
                        return None
                    chunks.append(chunk)
                doc = _strict_json_loads(b"".join(chunks).decode("utf-8"))
        keys = doc.get("keys") if isinstance(doc, dict) else None
        if not isinstance(keys, list):
            return None
        parsed = [k for k in keys[:_MAX_JWKS_KEYS] if isinstance(k, dict)]
        return parsed if parsed else None

    def get_candidate_keys(self, jwks_url: str, kid: Optional[str]) -> List[Dict[str, Any]]:
        now = time.time()
        ttl = float(settings.M2M_JWKS_CACHE_TTL_SECONDS)
        with self._lock:
            url_changed = self._cached_url != jwks_url
            cached_keys = [] if url_changed else list(self._keys)
            cache_fresh = (not url_changed) and bool(cached_keys) and ((now - self._fetched_at) < ttl)
            if cache_fresh:
                if not kid:
                    return cached_keys
                matched = [k for k in cached_keys if k.get("kid") == kid]
                if matched:
                    return matched
            # Cooldown applies uniformly across empty cache, expired TTL, and unknown kid.
            if (not url_changed) and (now - self._last_refresh_attempt) < _JWKS_MIN_REFRESH_INTERVAL_SECONDS:
                return [k for k in cached_keys if k.get("kid") == kid] if kid else cached_keys
            fetcher = self._fetcher

        # Perform HTTP I/O outside self._lock using single-flight refresh lock.
        with self._refresh_lock:
            now2 = time.time()
            with self._lock:
                url_changed2 = self._cached_url != jwks_url
                cached_keys2 = [] if url_changed2 else list(self._keys)
                if (not url_changed2) and (now2 - self._last_refresh_attempt) < _JWKS_MIN_REFRESH_INTERVAL_SECONDS:
                    return [k for k in cached_keys2 if k.get("kid") == kid] if kid else cached_keys2
                self._last_refresh_attempt = now2
                fetcher = self._fetcher

            fetched: Optional[List[Dict[str, Any]]] = None
            try:
                fetched = self._fetch_remote(jwks_url, fetcher)
            except Exception as exc:
                log.warning("JWKS refresh failed: %s", redact_credentials(str(exc)))
                fetched = None

            with self._lock:
                if fetched:
                    self._cached_url = jwks_url
                    self._keys = fetched
                    self._fetched_at = time.time()
                elif url_changed2:
                    self._cached_url = jwks_url
                    self._keys = []
                active = list(self._keys)
            return [k for k in active if k.get("kid") == kid] if kid else active


jwks_cache = JWKSCache()


def authenticate_jwks_jwt(raw_token: str, *, now: Optional[float] = None) -> Optional[M2MPrincipal]:
    """Verify an externally signed OIDC JWT against configured M2M_JWKS_URL/issuer/audience."""
    jwks_url = (settings.M2M_JWKS_URL or "").strip()
    expected_iss = (settings.M2M_JWT_ISSUER or "").strip()
    expected_aud = (settings.M2M_JWT_AUDIENCE or "").strip()
    if not jwks_url or not expected_iss or not expected_aud:
        return None
    if not _is_valid_ascii_token(raw_token):
        return None
    parts = raw_token.split(".")
    if len(parts) != 3:
        return None
    try:
        header = _strict_json_loads(_b64url_decode(parts[0]).decode("utf-8"))
        claims = _strict_json_loads(_b64url_decode(parts[1]).decode("utf-8"))
        signature = _b64url_decode(parts[2])
    except (ValueError, UnicodeError):
        return None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        return None
    # RFC 7515 §4.1.11: reject any JWT containing unsupported critical header extensions.
    if "crit" in header:
        return None

    # Strict asymmetric algorithm allowlist; completely ignore jku/x5u/jwk header injection.
    alg = str(header.get("alg") or "")
    if alg not in ALLOWED_JWT_ALGS:
        return None

    kid = header.get("kid")
    if kid is not None and not isinstance(kid, str):
        return None

    candidates = jwks_cache.get_candidate_keys(jwks_url, kid)
    if not candidates:
        return None
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    verified = False
    for jwk in candidates:
        jwk_alg = jwk.get("alg")
        if jwk_alg and str(jwk_alg) != alg:
            continue
        if jwk.get("use") and str(jwk.get("use")) != "sig":
            continue
        try:
            pub_key = _public_key_from_jwk(jwk)
        except (ValueError, KeyError, TypeError):
            continue
        if _verify_jwt_signature(alg, pub_key, signing_input, signature):
            verified = True
            break
    if not verified:
        return None

    # Standard temporal and identity claims validation.
    ts = time.time() if now is None else float(now)
    skew = float(settings.M2M_JWT_CLOCK_SKEW_SECONDS)

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or not math.isfinite(float(exp)):
        return None
    if (ts - skew) >= float(exp):
        return None

    nbf = claims.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool) or not math.isfinite(float(nbf)) or (ts + skew) < float(nbf):
            return None

    iat = claims.get("iat")
    if iat is not None:
        if not isinstance(iat, (int, float)) or isinstance(iat, bool) or not math.isfinite(float(iat)) or float(iat) > (ts + skew + 60.0):
            return None

    if str(claims.get("iss") or "") != expected_iss:
        return None

    aud_claim = claims.get("aud")
    if isinstance(aud_claim, str):
        aud_ok = aud_claim == expected_aud
    elif isinstance(aud_claim, list):
        aud_ok = expected_aud in [str(a) for a in aud_claim]
    else:
        aud_ok = False
    if not aud_ok:
        return None

    raw_sub = claims.get("sub")
    if not isinstance(raw_sub, str) or not raw_sub.strip():
        return None
    sub = raw_sub.strip()

    raw_tenant = claims.get("tenant_id") if "tenant_id" in claims else claims.get("tid")
    if not isinstance(raw_tenant, str) or not raw_tenant.strip():
        return None
    tenant_claim = raw_tenant.strip()
    resolved_tenant = _resolve_active_tenant(tenant_claim)
    if resolved_tenant is None:
        return None
    tid, t_name, t_ind = resolved_tenant

    role = str(claims.get("role") or "viewer").strip()
    if role not in VALID_ROLES:
        return None

    raw_scopes: List[str] = []
    if "scopes" in claims:
        if not isinstance(claims["scopes"], list):
            raw_scopes = []
        else:
            raw_scopes = [str(s).strip() for s in claims["scopes"] if isinstance(s, str)]
    elif "scope" in claims:
        if not isinstance(claims["scope"], str):
            raw_scopes = []
        else:
            raw_scopes = [s.strip() for s in claims["scope"].split() if s.strip()]
    else:
        raw_scopes = ["read"]
    scopes = frozenset(s for s in raw_scopes if s in VALID_M2M_SCOPES)
    eff_perms = effective_permissions_for(role, scopes)

    raw_dlimit = claims.get("daily_limit")
    d_limit = (
        max(1, min(int(raw_dlimit), 100000))
        if isinstance(raw_dlimit, int) and not isinstance(raw_dlimit, bool) and raw_dlimit > 0
        else settings.M2M_DEFAULT_DAILY_LIMIT
    )
    raw_blimit = claims.get("burst_limit")
    b_limit = (
        max(1, min(int(raw_blimit), 10000))
        if isinstance(raw_blimit, int) and not isinstance(raw_blimit, bool) and raw_blimit > 0
        else settings.M2M_DEFAULT_BURST_LIMIT
    )
    client_id = str(claims.get("azp") or claims.get("client_id") or sub).strip()

    return M2MPrincipal(
        auth_method="jwt",
        client_id=f"jwt:{client_id}",
        subject=f"jwt:{sub}",
        tenant_id=tid,
        tenant_name=t_name,
        tenant_industry=t_ind,
        role=role,
        scopes=scopes,
        effective_permissions=eff_perms,
        daily_limit=d_limit,
        burst_limit=b_limit,
    )


def extract_and_authenticate_m2m(headers: Any) -> Tuple[bool, Optional[M2MPrincipal], Optional[str]]:
    """Inspect Authorization / X-API-Key headers and authenticate fail-closed.

    Returns (credentials_supplied, principal_or_none, failure_reason_or_none).
    When credentials_supplied is True and principal is None, the caller MUST return 401
    and NEVER fall back to an ambient session cookie.
    """
    auth_hdr = headers.get("Authorization")
    api_key_hdr = headers.get("X-API-Key")
    has_auth = auth_hdr is not None and str(auth_hdr) != ""
    has_api_key = api_key_hdr is not None and str(api_key_hdr) != ""
    if not has_auth and not has_api_key:
        return False, None, None

    token: Optional[str] = None
    force_api_key = False
    if has_auth:
        raw_auth = str(auth_hdr).strip()
        scheme, sep, rest = raw_auth.partition(" ")
        if not sep or scheme.lower() != "bearer" or not rest.strip():
            return True, None, "invalid_authorization_header"
        token = rest.strip()
    elif has_api_key:
        token = str(api_key_hdr).strip()
        force_api_key = True

    if not token or not _is_valid_ascii_token(token):
        return True, None, "malformed_m2m_token"

    if not force_api_key and token.count(".") == 2 and not token.startswith(M2M_KEY_PREFIX):
        principal = authenticate_jwks_jwt(token)
        if principal is None:
            return True, None, "invalid_jwt"
        return True, principal, None

    principal = authenticate_m2m_api_key(token)
    if principal is None:
        return True, None, "invalid_api_key"
    return True, principal, None


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage Assay M2M API keys.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create-key", help="Create a scoped M2M API key (prints secret once).")
    p_create.add_argument("--name", required=True)
    p_create.add_argument("--tenant", default=DEFAULT_TENANT_ID)
    p_create.add_argument("--role", choices=VALID_ROLES, default="operator")
    p_create.add_argument("--scopes", default="read,execute_ai")
    p_create.add_argument("--daily-limit", type=int, default=settings.M2M_DEFAULT_DAILY_LIMIT)
    p_create.add_argument("--burst-limit", type=int, default=settings.M2M_DEFAULT_BURST_LIMIT)
    p_create.add_argument("--expires-days", type=float, default=None)

    p_list = sub.add_parser("list-keys", help="List M2M API keys for a tenant (redacted).")
    p_list.add_argument("--tenant", default=DEFAULT_TENANT_ID)

    p_revoke = sub.add_parser("revoke-key", help="Revoke an M2M API key by ID.")
    p_revoke.add_argument("--id", required=True)
    p_revoke.add_argument("--tenant", default=DEFAULT_TENANT_ID)

    args = parser.parse_args()
    if args.cmd == "create-key":
        scopes = [s.strip() for s in args.scopes.split(",") if s.strip()]
        exp_sec = args.expires_days * 86400.0 if args.expires_days else None
        res = create_m2m_api_key(
            args.name,
            tenant_id=args.tenant,
            role=args.role,
            scopes=scopes,
            daily_limit=args.daily_limit,
            burst_limit=args.burst_limit,
            expires_in_seconds=exp_sec,
        )
        print(json.dumps(res, indent=2))
    elif args.cmd == "list-keys":
        print(json.dumps(list_m2m_api_keys(args.tenant), indent=2))
    elif args.cmd == "revoke-key":
        ok = revoke_m2m_api_key(args.id, args.tenant)
        print(json.dumps({"revoked": ok, "id": args.id}))


if __name__ == "__main__":
    main()
