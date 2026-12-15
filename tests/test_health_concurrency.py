"""Unit tests for Phase 2 Milestone M2.1 (Items 017-021):
health/readiness 503 probes, safe RateLimiter rollback/retry, SessionStore read-lock
removal + SHA-256 hashing + 503 error propagation, and LoginRateLimiter hardening.
"""

import hashlib
import sqlite3
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.core.rate_limiter import RateLimiter
from app.core.security import LoginRateLimiter, SessionStore, login_rate_limiter, session_store
from app.main import app


# --- Item 017: /healthz, /readyz, /api/health -----------------------------------------


def test_healthz_is_always_200_without_database(tmp_path, monkeypatch):
    missing_db = tmp_path / "does_not_exist.db"
    monkeypatch.setattr(settings, "DB_PATH", missing_db)
    client = app.test_client()
    res = client.get("/healthz")
    assert res.status_code == 200
    assert res.get_json()["status"] == "alive"
    assert res.headers.get("Cache-Control") == "no-store"
    assert not missing_db.exists()


def test_readyz_and_api_health_return_503_when_db_missing_or_broken(tmp_path, monkeypatch):
    client = app.test_client()

    # Healthy baseline
    r_ready_ok = client.get("/readyz")
    r_api_ok = client.get("/api/health")
    assert r_ready_ok.status_code == 200
    assert r_api_ok.status_code == 200
    assert r_ready_ok.headers.get("Cache-Control") == "no-store"
    assert "no-store" in r_api_ok.headers.get("Cache-Control", "")

    # Missing DB file -> 503 without auto-creating a blank file (even if forged cookie hits /api/me)
    missing_db = tmp_path / "missing.db"
    monkeypatch.setattr(settings, "DB_PATH", missing_db)
    client.set_cookie("auth_session", "forged-pre-bootstrap-token")
    assert client.get("/api/me").status_code == 503
    assert not missing_db.exists()

    r_ready = client.get("/readyz")
    r_api = client.get("/api/health")
    assert r_ready.status_code == 503
    assert r_ready.get_json()["database"] == "unavailable"
    assert r_api.status_code == 503
    assert r_api.get_json()["status"] == "degraded"
    assert r_api.get_json()["database"] == "unavailable"
    assert not missing_db.exists()

    # Empty uninitialized SQLite file (missing core tables) -> 503 and stays 0 bytes (read-only probe)
    empty_db = tmp_path / "empty.db"
    empty_db.write_bytes(b"")
    monkeypatch.setattr(settings, "DB_PATH", empty_db)
    assert client.get("/readyz").status_code == 503
    assert client.get("/api/health").status_code == 503
    assert empty_db.stat().st_size == 0

    # Exception in sqlite3.connect -> 503 with zero raw exception string leaked
    with patch("app.main.sqlite3.connect", side_effect=sqlite3.OperationalError("secret_internal_db_path_leak")):
        r_err = client.get("/api/health")
        assert r_err.status_code == 503
        assert "secret_internal_db_path_leak" not in r_err.get_data(as_text=True)


# --- Item 018: RateLimiter safe rollback preserves @retry_on_locked() -----------------


def test_rate_limiter_retries_when_begin_immediate_hits_database_is_locked():
    limiter = RateLimiter(host_daily_limit=10)
    real_get_conn = limiter._get_conn
    attempts = {"count": 0}

    class LockedOnceConn:
        def __init__(self, inner):
            self._inner = inner

        @property
        def in_transaction(self):
            return self._inner.in_transaction

        def execute(self, sql, *args, **kwargs):
            if sql == "BEGIN IMMEDIATE" and attempts["count"] == 0:
                attempts["count"] += 1
                raise sqlite3.OperationalError("database is locked")
            return self._inner.execute(sql, *args, **kwargs)

        def close(self):
            return self._inner.close()

    with patch.object(limiter, "_get_conn", side_effect=lambda *a, **kw: LockedOnceConn(real_get_conn(*a, **kw))):
        allowed, res_id, _ = limiter.reserve_capacity(units=1)
        assert allowed is True
        assert res_id is not None
        assert attempts["count"] == 1


# --- Items 019 & 020: SessionStore SHA-256 hashing, no read write-locks, 503 on outage -


def test_session_store_hashes_tokens_and_validates_without_begin_immediate():
    store = SessionStore()
    raw_token = store.create_session("operator_1")
    expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    # Raw token is absent; SHA-256 digest is stored
    conn = sqlite3.connect(str(store.db_path))
    try:
        assert conn.execute("SELECT token FROM sessions WHERE token = ?", (raw_token,)).fetchone() is None
        assert conn.execute("SELECT token FROM sessions WHERE token = ?", (expected_hash,)).fetchone() is not None
    finally:
        conn.close()

    # Active session validation must NOT execute BEGIN IMMEDIATE
    executed_sql = []
    real_get_conn = store._get_conn

    class SpyConn:
        def __init__(self, inner):
            self._inner = inner

        @property
        def in_transaction(self):
            return self._inner.in_transaction

        def execute(self, sql, *args, **kwargs):
            executed_sql.append(sql)
            return self._inner.execute(sql, *args, **kwargs)

        def close(self):
            return self._inner.close()

    with patch.object(store, "_get_conn", side_effect=lambda *a, **kw: SpyConn(real_get_conn(*a, **kw))):
        sess = store.validate_session(raw_token)
        assert sess is not None
        assert sess["username"] == "operator_1"
    assert not any("BEGIN IMMEDIATE" in q for q in executed_sql)


def test_session_store_expired_cleanup_and_503_on_db_outage():
    store = SessionStore()
    expired_token = store.create_session("expired_user", ttl_seconds=-1)
    expired_hash = SessionStore.hash_token(expired_token)
    assert store.validate_session(expired_token) is None

    # Confirm expired row was actually deleted from SQLite
    conn = sqlite3.connect(str(store.db_path))
    try:
        assert conn.execute("SELECT token FROM sessions WHERE token = ?", (expired_hash,)).fetchone() is None
    finally:
        conn.close()

    # DB error in validate_session / revoke_session / login_rate_limiter raises PersistenceError -> HTTP 503
    client = app.test_client()
    token = session_store.create_session("admin")
    client.set_cookie("auth_session", token)

    with patch.object(session_store, "_validate_session_db", side_effect=sqlite3.OperationalError("disk I/O error")):
        res = client.get("/api/history")
        assert res.status_code == 503

    with patch.object(session_store, "_revoke_session_db", side_effect=sqlite3.OperationalError("disk I/O error")):
        res = client.post("/api/logout")
        assert res.status_code == 503
        # Cookie must not be cleared when server-side revocation fails
        assert "auth_session=;" not in res.headers.get("Set-Cookie", "")

    with patch.object(login_rate_limiter, "_check_db", side_effect=sqlite3.OperationalError("disk I/O error")):
        res = client.post("/api/login", json={"username": settings.ADMIN_USER, "password": settings.ADMIN_PASSWORD})
        assert res.status_code == 503


def test_quota_visitor_actions_hashes_session_token():
    client = app.test_client()
    token = session_store.create_session("admin", role="admin")
    client.set_cookie("auth_session", token)

    with patch("app.main.swarm_engine.run", return_value={"success": True, "decision": {"id": "d1"}}):
        res = client.post("/api/run", json={"goal": "Launch GPU positioning brief", "agent_type": "branding"})
        assert res.status_code == 200

    conn = sqlite3.connect(str(settings.DB_PATH))
    try:
        identities = [r[0] for r in conn.execute("SELECT identity FROM quota_visitor_actions").fetchall()]
        assert "user:default:admin" in identities
        assert all(token not in ident for ident in identities)
    finally:
        conn.close()


# --- Item 021: LoginRateLimiter read-only check, read-only _failures, lockout safety ---


def test_login_limiter_check_is_read_only_and_failures_is_read_only():
    limiter = LoginRateLimiter(max_attempts=3, window_seconds=300, max_buckets=2)
    executed_sql = []
    real_get_conn = limiter._get_conn

    class SpyConn:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, *args, **kwargs):
            executed_sql.append(sql)
            return self._inner.execute(sql, *args, **kwargs)

        def close(self):
            return self._inner.close()

    with patch.object(limiter, "_get_conn", side_effect=lambda *a, **kw: SpyConn(real_get_conn(*a, **kw))):
        allowed, retry = limiter.check("10.0.0.1")
        assert allowed is True
        assert retry == 0
    assert not any("BEGIN IMMEDIATE" in q or "DELETE" in q for q in executed_sql)

    with pytest.raises(AttributeError):
        limiter._failures = {}

    with patch.object(limiter, "_get_conn", side_effect=sqlite3.OperationalError("boom")):
        with pytest.raises(sqlite3.OperationalError):
            _ = limiter._failures


def test_login_limiter_never_evicts_active_lockouts_when_max_buckets_reached():
    limiter = LoginRateLimiter(max_attempts=2, window_seconds=300, max_buckets=2)
    t0 = 1_700_000_000.0

    # Mixed buckets: IP-1 locked (2 failures), IP-2 unlocked (1 failure) -> IP-3 evicts IP-2, NOT IP-1
    assert limiter.record_failure_if_allowed("10.0.0.1", now=t0)[0] is True
    assert limiter.record_failure_if_allowed("10.0.0.1", now=t0 + 1)[0] is True
    assert limiter.record_failure_if_allowed("10.0.0.2", now=t0 + 2)[0] is True
    assert limiter.record_failure_if_allowed("10.0.0.3", now=t0 + 3)[0] is True
    assert limiter.check("10.0.0.1", now=t0 + 4)[0] is False  # IP-1 lockout preserved

    # Lock out IP-3 as well -> now all max_buckets=2 slots hold active lockouts
    assert limiter.record_failure_if_allowed("10.0.0.3", now=t0 + 5)[0] is True
    assert limiter.check("10.0.0.3", now=t0 + 6)[0] is False

    # Flood from new IP-4 must fail closed in BOTH check() and record_failure_if_allowed()
    check_ok, check_retry = limiter.check("10.0.0.4", now=t0 + 7)
    assert check_ok is False
    assert check_retry == 300

    admitted, retry_after = limiter.record_failure_if_allowed("10.0.0.4", now=t0 + 8)
    assert admitted is False
    assert retry_after == 300
    assert limiter.check("10.0.0.1", now=t0 + 9)[0] is False
    assert limiter.check("10.0.0.3", now=t0 + 9)[0] is False
