"""
Unit Tests for Transactional Rate Limiter, Quotas & Reservations
"""

from flask import Flask

from app.core.rate_limiter import RateLimiter


def test_endpoint_burst_limit_and_window_reset():
    limiter = RateLimiter()
    ip = "192.168.1.100"
    t0 = 1000.0

    for i in range(3):
        res = limiter.check_endpoint_burst("login", ip, limit=3, window_seconds=60, now=t0 + i)
        assert res.allowed is True

    blocked = limiter.check_endpoint_burst("login", ip, limit=3, window_seconds=60, now=t0 + 5)
    assert blocked.allowed is False
    assert blocked.notice == "Quota reached"
    assert blocked.limit_type == "burst:login"
    assert blocked.retry_after > 0

    after_window = limiter.check_endpoint_burst("login", ip, limit=3, window_seconds=60, now=t0 + 65)
    assert after_window.allowed is True


def test_visitor_and_ip_daily_limits():
    limiter = RateLimiter(host_daily_limit=200, visitor_daily_limit=5, ip_daily_limit=8)
    ip = "192.168.1.101"

    for _ in range(5):
        assert limiter.acquire_visitor_action("user:default:u1", client_ip=ip).allowed is True

    visitor_blocked = limiter.acquire_visitor_action("user:default:u1", client_ip=ip)
    assert visitor_blocked.allowed is False
    assert visitor_blocked.limit_type == "visitor_action"
    assert visitor_blocked.retry_after > 0

    for i in range(3):
        assert limiter.acquire_visitor_action(f"user:default:alt_{i}", client_ip=ip).allowed is True

    ip_blocked = limiter.acquire_visitor_action("user:default:alt_final", client_ip=ip)
    assert ip_blocked.allowed is False
    assert ip_blocked.limit_type == "ip_daily"
    assert ip_blocked.retry_after > 0


def test_global_gemini_ceiling_and_reservations():
    limiter = RateLimiter(host_daily_limit=5, visitor_daily_limit=100, ip_daily_limit=100)

    ok, res_id, _ = limiter.reserve_capacity(units=3)
    assert ok is True and res_id is not None

    assert limiter.acquire_global_gemini(units=2).allowed is True
    overflow = limiter.acquire_global_gemini(units=1)
    assert overflow.allowed is False
    assert overflow.limit_type == "host_daily"

    assert limiter.consume_reservation(res_id) is True
    released = limiter.release_reservation(res_id)
    assert released == 2
    assert limiter.acquire_global_gemini(units=2).allowed is True


def test_rate_limiter_reset():
    limiter = RateLimiter(host_daily_limit=1, visitor_daily_limit=1, ip_daily_limit=1)
    assert limiter.acquire_visitor_action("u1", client_ip="1.2.3.4").allowed is True
    assert limiter.acquire_visitor_action("u1", client_ip="1.2.3.4").allowed is False

    limiter.reset()
    assert limiter.acquire_visitor_action("u1", client_ip="1.2.3.4").allowed is True


def test_make_429_response():
    flask_app = Flask(__name__)
    with flask_app.app_context():
        resp, code = RateLimiter.make_429_response(retry_after=15, message="Custom limit reached")
        assert code == 429
        assert resp.status_code == 429
        assert resp.headers.get("Retry-After") == "15"
        json_data = resp.get_json()
        assert json_data["error"] == "rate_limit_exceeded"
        assert json_data["notice"] == "Quota reached"
        assert json_data["retry_after"] == 15


import hashlib
import sqlite3
from unittest.mock import patch
import pytest
from app.core.config import settings
from app.core.rate_limiter import RateLimiter
from app.core.security import LoginRateLimiter, SessionStore, login_rate_limiter, session_store
from app.main import app
import time
import httpx
from app.core.auth import create_tenant, create_user
from app.core.config import Settings, settings
from app.core.rate_limiter import RateLimiter, rate_limiter
from app.core.security import login_rate_limiter, session_store
from app.db import database
from app.main import TrustedProxyFix, app
from app.services.llm_service import LLMService
import json
from unittest.mock import patch, MagicMock
from app.core.rate_limiter import rate_limiter, RateLimiter
from app.core.security import session_store, login_rate_limiter, validate_prompt
from app.db.database import get_all_decisions, get_connection
from app.memory import store
from app.memory.graph import rebuild_corpus_graph
from app.graph.chat import _history_block


def _login(client, username=None, password=None, tenant=None):
    payload = {
        "username": username or settings.ADMIN_USER,
        "password": password or settings.ADMIN_PASSWORD,
    }
    if tenant:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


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


def test_authenticated_quota_cannot_be_evaded_by_relogin_cookie_rotation(monkeypatch):
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 2)
    c1 = app.test_client()
    assert _login(c1).status_code == 200
    assert c1.post("/api/run", json={"goal": "Launch B200 campaign 1"}).status_code == 200
    assert c1.post("/api/run", json={"goal": "Launch B200 campaign 2"}).status_code == 200

    # New browser session for the same user must share the same user:<tenant>:<uid> quota bucket.
    c2 = app.test_client()
    assert _login(c2).status_code == 200
    res = c2.post("/api/run", json={"goal": "Launch B200 campaign 3"})
    assert res.status_code == 429


def test_login_and_heavy_read_burst_throttling(monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_BURST_LIMIT", 2)
    monkeypatch.setattr(settings, "READ_BURST_LIMIT", 2)
    client = app.test_client()

    assert _login(client).status_code == 200
    assert _login(client).status_code == 200
    burst_login = _login(client)
    assert burst_login.status_code == 429
    assert "Retry-After" in burst_login.headers

    assert client.get("/api/history").status_code == 200
    assert client.get("/api/history").status_code == 200
    burst_read = client.get("/api/history")
    assert burst_read.status_code == 429
    assert "Retry-After" in burst_read.headers


def test_rate_limiter_has_no_process_lock_and_prunes_old_global_calls():
    assert not hasattr(rate_limiter, "_lock")
    now = time.time()
    old_day = now - 3 * 86400
    conn = sqlite3.connect(str(settings.DB_PATH))
    try:
        conn.execute(
            "INSERT INTO quota_global_gemini_calls (quota_day, created_at) VALUES (?, ?)",
            (old_day, old_day),
        )
        conn.commit()
    finally:
        conn.close()

    ok, _ = rate_limiter.has_global_gemini_capacity(1, now=now)
    assert ok is True
    conn = sqlite3.connect(str(settings.DB_PATH))
    try:
        old_rows = conn.execute(
            "SELECT COUNT(*) FROM quota_global_gemini_calls WHERE quota_day = ?", (old_day,)
        ).fetchone()[0]
        assert old_rows == 0
    finally:
        conn.close()


def test_proportional_visitor_quota_costs_and_mock_mode_skips_global_reservation(monkeypatch):
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 8)
    client = app.test_client()
    assert _login(client).status_code == 200

    # Mock mode (GEMINI_API_KEY="") should NOT consume global reservations even if global pool is full.
    rate_limiter.acquire_global_gemini(units=rate_limiter.host_daily_limit)

    # Digest costs 6 visitor units -> succeeds (6/8)
    d_res = client.post("/api/digest", json={})
    assert d_res.status_code == 200

    # Triage costs 3 visitor units -> 6 + 3 = 9 > 8 -> rejected 429
    t_res = client.post("/api/triage", json={"agents": ["branding", "pr"], "message": "Compare pricing"})
    assert t_res.status_code == 429

    # Single run costs 1 visitor unit -> 6 + 1 = 7 <= 8 -> succeeds
    r_res = client.post("/api/run", json={"goal": "Launch brief"})
    assert r_res.status_code == 200


def test_consume_reservation_refreshes_expiry_and_retries_do_not_steal_sibling_units(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-live-key")
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "")
    limiter = RateLimiter(host_daily_limit=10, db_path=settings.DB_PATH)
    now = 1_700_000_000.0
    ok, res_id, _ = limiter.reserve_capacity(units=2, ttl_seconds=300, now=now)
    assert ok and res_id

    # Consuming at now + 200 refreshes expires_at to now + 500
    assert limiter.consume_reservation(res_id, now=now + 200) is True
    conn = sqlite3.connect(str(settings.DB_PATH))
    try:
        exp = conn.execute(
            "SELECT expires_at FROM quota_reservations WHERE reservation_id = ?", (res_id,)
        ).fetchone()[0]
        assert exp >= now + 500
    finally:
        conn.close()

    # Now test LLMService retry behavior: reserve 2 units (agent A + agent B).
    # Agent A fails attempt 0 with 503 and succeeds on attempt 1.
    # Attempt 0 consumes 1 unit from reservation; attempt 1 must acquire from global pool,
    # leaving 1 reservation unit intact for agent B!
    rate_limiter.reset()
    ok2, wf_res_id, _ = rate_limiter.reserve_capacity(units=2)
    assert ok2 and wf_res_id

    calls = {"n": 0}

    def fake_post(url, payload, *, headers=None, timeout=30.0, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="Overloaded")
        return httpx.Response(200, json={
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "ok"}]}}],
            "modelVersion": "gemini-3.8-flash",
        })

    with patch("app.services.llm_service.post_json", side_effect=fake_post), patch("time.sleep"):
        out = LLMService.generate("sys", "user", reservation_id=wf_res_id)
    assert out["text"] == "ok"
    assert out["attempts"] == 2
    # 1 unit of the 2-unit reservation must still be available for sibling agent B
    active = rate_limiter._active_reservations
    assert wf_res_id in active
    assert active[wf_res_id]["units_reserved"] - active[wf_res_id]["units_consumed"] == 1
    rate_limiter.release_reservation(wf_res_id)


def test_invalid_chat_or_triage_thread_rejects_400_before_consuming_quota():
    client = app.test_client()
    assert _login(client).status_code == 200

    res_chat = client.post("/api/chat", json={"agent": "branding", "message": "Hello", "thread_id": "nonexistent-thread"})
    assert res_chat.status_code == 400
    res_triage = client.post(
        "/api/triage",
        json={"agents": ["branding", "pr"], "message": "Hello", "thread_id": "nonexistent-thread"},
    )
    assert res_triage.status_code == 400
    assert sum(len(v) for v in rate_limiter._visitor_daily_actions.values()) == 0


def test_eleven_valid_ai_actions_yield_ten_accepted_and_then_429():
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # 10 accepted AI actions
    for i in range(10):
        res = client.post(
            "/api/run",
            data=json.dumps({"goal": f"Position Vanguard for enterprise workload {i}"}),
            content_type="application/json",
        )
        assert res.status_code == 200, f"Request {i+1} failed with status {res.status_code}: {res.data}"

    # 11th request must receive 429
    res11 = client.post(
        "/api/run",
        data=json.dumps({"goal": "Position Vanguard for enterprise workload 11"}),
        content_type="application/json",
    )
    assert res11.status_code == 429
    assert res11.headers.get("Retry-After") is not None
    assert res11.get_json()["error"] == "rate_limit_exceeded"
    assert "Daily visitor AI action limit reached" in res11.get_json()["message"]


def test_multi_agent_action_uses_one_visitor_credit_and_correct_global_credits(monkeypatch):
    rate_limiter.reset()
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # 1. Local mock execution: consumes 1 visitor action, debits ZERO global units
    res = client.post(
        "/api/triage",
        data=json.dumps({"agents": ["branding", "pr"], "message": "How do we position against Nebius?"}),
        content_type="application/json",
    )
    assert res.status_code == 200
    # Local mock MUST NOT charge the global 200 Gemini budget
    assert len(rate_limiter._global_gemini_calls) == 0

    # Triage fan-out=3 consumes 3 proportional visitor credits
    total_visitor_actions = sum(len(acts) for acts in rate_limiter._visitor_daily_actions.values())
    assert total_visitor_actions == 3

    # 2. Live outbound requests: mock post_json to verify debiting immediately before real request
    import httpx
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-live-key")
    mock_resp = httpx.Response(200, json={
        "modelVersion": "gemini-3.8-flash",
        "candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": json.dumps({"selected_option": "Opt", "statement": "Stmt", "rationale": "Rat", "risks": "Risk", "confidence": "High"})}]}
        }]
    })

    with patch("app.services.llm_service.post_json", return_value=mock_resp):
        res_live = client.post(
            "/api/run",
            data=json.dumps({"goal": "Real outbound live request"}),
            content_type="application/json",
        )
        assert res_live.status_code == 200
        # Exactly 1 real outbound Gemini call debited; visitor credits now 3 + 1 = 4
        assert len(rate_limiter._global_gemini_calls) == 1
        total_visitor_actions = sum(len(acts) for acts in rate_limiter._visitor_daily_actions.values())
        assert total_visitor_actions == 4


def test_forged_forwarded_ip_cannot_evade_limiter_in_default_config():
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # In default config (TRUST_FORWARDED_FOR is False), spoofed headers are ignored
    assert settings.TRUST_FORWARDED_FOR is False

    for i in range(10):
        res = client.post(
            "/api/run",
            data=json.dumps({"goal": f"Evaluate market competitor {i}"}),
            headers={"X-Forwarded-For": f"203.0.113.{i}"},
            content_type="application/json",
        )
        assert res.status_code == 200

    # 11th request with a new spoofed IP header must still be blocked
    res_blocked = client.post(
        "/api/run",
        data=json.dumps({"goal": "Evaluate market competitor 11"}),
        headers={"X-Forwarded-For": "198.51.100.99"},
        content_type="application/json",
    )
    assert res_blocked.status_code == 429


def test_rate_limited_action_creates_no_turn_memory_decision_or_llm_call():
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # Exhaust visitor quota
    for i in range(10):
        client.post(
            "/api/run",
            data=json.dumps({"goal": f"Legitimate action {i}"}),
            content_type="application/json",
        )

    # Baseline counts
    decisions_before = len(get_all_decisions())
    memories_before = len(store.list_memories("agent:branding"))
    global_calls_before = len(rate_limiter._global_gemini_calls)

    # 11th action rejected with 429
    res = client.post(
        "/api/chat",
        data=json.dumps({"agent": "branding", "message": "Never price war against Nebius"}),
        content_type="application/json",
    )
    assert res.status_code == 429

    # Assert no side-effects in DB or LLM service
    assert len(get_all_decisions()) == decisions_before
    assert len(store.list_memories("agent:branding")) == memories_before
    assert len(rate_limiter._global_gemini_calls) == global_calls_before


def test_inactive_and_excess_identity_buckets_evicted_or_bounded():
    limiter = RateLimiter(max_buckets=3)

    # Add 5 distinct identities
    for i in range(5):
        limiter.acquire_visitor_action(f"identity_{i}")

    # Maximum cardinality ensures <= max_buckets
    assert len(limiter._visitor_daily_actions) <= 3


def test_insufficient_global_quota_rejects_workflow_without_consuming_visitor_action(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-quota-key")
    rate_limiter.reset()
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # Consume 198 of 200 global units (only 2 units remain)
    rate_limiter.acquire_global_gemini(units=rate_limiter.host_daily_limit - 2)
    assert len(rate_limiter._global_gemini_calls) == rate_limiter.host_daily_limit - 2

    # Baseline DB counts
    decisions_before = len(get_all_decisions())
    memories_before = len(store.list_memories("triage:branding+pr"))

    # Triage needs fan-out=3. Because only 2 remain, it must be rejected before starting
    res = client.post(
        "/api/triage",
        data=json.dumps({"agents": ["branding", "pr"], "message": "Positioning query"}),
        content_type="application/json",
    )
    assert res.status_code == 429
    assert "Insufficient global daily Gemini API quota remaining" in res.get_json()["message"]
    assert "needs 3 calls" in res.get_json()["message"]

    # CRITICAL: Verify NO visitor action credit was consumed for this rejected request!
    total_visitor_actions = sum(len(acts) for acts in rate_limiter._visitor_daily_actions.values())
    assert total_visitor_actions == 0

    # Verify no turns, decisions, or memories created, and no additional Gemini calls made
    assert len(get_all_decisions()) == decisions_before
    assert len(store.list_memories("triage:branding+pr")) == memories_before
    assert len(rate_limiter._global_gemini_calls) == rate_limiter.host_daily_limit - 2


def test_rotating_sessions_cannot_evade_ip_abuse_limit(monkeypatch):
    rate_limiter.reset()
    # Configure IP abuse ceiling to 10 for this test scenario
    monkeypatch.setattr(rate_limiter, "ip_daily_limit", 10)
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # Perform 10 accepted AI actions under Session 1
    for i in range(10):
        res = client.post(
            "/api/run",
            data=json.dumps({"goal": f"Position Vanguard for enterprise workload {i}"}),
            content_type="application/json",
        )
        assert res.status_code == 200

    # Logout Session 1 and login again to establish Session 2 from the same IP
    client.post("/api/logout")
    login_res2 = client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )
    assert login_res2.status_code == 200

    # Request 11 under Session 2 from the SAME IP must be throttled by the IP abuse limit
    res11 = client.post(
        "/api/run",
        data=json.dumps({"goal": "Attempt to bypass limit using new session"}),
        content_type="application/json",
    )
    assert res11.status_code == 429
    assert res11.headers.get("Retry-After") is not None
    assert "limit reached" in res11.get_json()["message"]


def test_identity_semantics_disassociates_admin_username_from_visitor_quota():
    from app.core.auth import create_user

    rate_limiter.reset()
    create_user("operator_a", "OperatorAPass!2026", role="operator")
    create_user("operator_b", "OperatorBPass!2026", role="operator")

    # User A logs in
    client_a = app.test_client()
    res_a = client_a.post(
        "/api/login",
        data=json.dumps({"username": "operator_a", "password": "OperatorAPass!2026"}),
        content_type="application/json",
    )
    assert res_a.status_code == 200

    # Distinct operator user on another client has its own independent user-scoped quota
    client_b = app.test_client()
    res_b = client_b.post(
        "/api/login",
        data=json.dumps({"username": "operator_b", "password": "OperatorBPass!2026"}),
        content_type="application/json",
    )
    assert res_b.status_code == 200

    # Client A consumes 10 visitor actions (with spoofed IP disabled, from 127.0.0.1)
    # Using client A session token
    for i in range(10):
        r = client_a.post(
            "/api/run",
            data=json.dumps({"goal": f"Session A Goal {i}"}),
            content_type="application/json",
        )
        assert r.status_code == 200

    # 11th request from Client A is blocked by visitor quota
    r11_a = client_a.post(
        "/api/run",
        data=json.dumps({"goal": "Session A Goal 11"}),
        content_type="application/json",
    )
    assert r11_a.status_code == 429
    assert "Daily visitor AI action limit reached" in r11_a.get_json()["message"]

    # Client B on a separate session has its OWN independent visitor quota
    # (Client B runs from 127.0.0.2 to not hit IP abuse ceiling)
    r1_b = client_b.post(
        "/api/run",
        environ_base={"REMOTE_ADDR": "198.51.100.22"},
        data=json.dumps({"goal": "Session B Goal 1"}),
        content_type="application/json",
    )
    assert r1_b.status_code == 200


def test_atomic_capacity_reservation_and_release():
    rate_limiter.reset()
    assert rate_limiter.host_daily_limit == 200

    # 1. Reserve 5 units
    allowed, res_id, retry_after = rate_limiter.reserve_capacity(units=5)
    assert allowed is True
    assert res_id is not None
    assert retry_after == 0

    # Verify that capacity available is now 195
    has_cap, _ = rate_limiter.has_global_gemini_capacity(required_units=196)
    assert has_cap is False
    has_cap, _ = rate_limiter.has_global_gemini_capacity(required_units=195)
    assert has_cap is True

    # 2. Consume 2 units from reservation
    assert rate_limiter.consume_reservation(res_id) is True
    assert rate_limiter.consume_reservation(res_id) is True
    assert len(rate_limiter._global_gemini_calls) == 2

    # 3. Release unconsumed units (should return 3)
    released = rate_limiter.release_reservation(res_id)
    assert released == 3

    # Available capacity is now 198 (200 - 2 committed calls)
    has_cap, _ = rate_limiter.has_global_gemini_capacity(required_units=198)
    assert has_cap is True


def test_redis_rate_limiter_lua_atomicity_and_idempotency(monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor

    redis_url = os.environ.get("TEST_REDIS_URL", "").strip()
    if not redis_url:
        pytest.skip("TEST_REDIS_URL not configured")
    from app.core.config import settings
    from app.core.exceptions import ConflictError
    from app.core.idempotency import idempotency_store
    from app.db.redis_client import reset_redis_client

    monkeypatch.setattr(settings, "REDIS_URL", redis_url)
    reset_redis_client()

    lim = RateLimiter(host_daily_limit=5, visitor_daily_limit=2, ip_daily_limit=4)
    lim.reset()

    assert lim.check_endpoint_burst("login", "1.2.3.4", limit=2, window_seconds=60, now=100.0).allowed is True
    assert lim.check_endpoint_burst("login", "1.2.3.4", limit=2, window_seconds=60, now=101.0).allowed is True
    assert lim.check_endpoint_burst("login", "1.2.3.4", limit=2, window_seconds=60, now=102.0).allowed is False

    assert lim.acquire_visitor_action("u-redis", client_ip="5.6.7.8", units=2).allowed is True
    assert lim.acquire_visitor_action("u-redis", client_ip="5.6.7.8", units=1).allowed is False

    # 16 concurrent callers racing for 5 global units -> exactly 5 succeed
    def _try_res(_i):
        ok, rid, _ = lim.reserve_capacity(units=1)
        return rid if ok else None

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(_try_res, range(16)))
    won = [r for r in results if r is not None]
    assert len(won) == 5
    assert lim.consume_reservation(won[0]) is True
    assert lim.release_reservation(won[1]) == 1
    assert lim.has_global_gemini_capacity(required_units=1)[0] is True
    lim.reset()

    # Redis IdempotencyStore replay / mismatch / abort
    idempotency_store.reset()
    act, cached = idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-1", "hashA")
    assert (act, cached) == ("execute", None)
    with pytest.raises(ConflictError):
        idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-1", "hashB")
    with pytest.raises(ConflictError):
        idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-1", "hashA")
    idempotency_store.complete("default", "u1", "POST:/api/v1/runs", "rk-1", 200, {"ok": True}, request_hash="hashA")
    act2, cached2 = idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-1", "hashA")
    assert (act2, cached2) == ("replay", (200, {"ok": True}))

    # Regression: stale complete() after 300s lock expiry must NOT create a request_hash='' zombie
    from app.db.redis_client import get_redis_client
    rc = get_redis_client()
    idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-stale", "hashOld")
    rc.delete(idempotency_store._redis_key("default", "u1", "POST:/api/v1/runs", "rk-stale"))
    idempotency_store.complete("default", "u1", "POST:/api/v1/runs", "rk-stale", 200, {"stale": True}, request_hash="hashOld")
    assert rc.get(idempotency_store._redis_key("default", "u1", "POST:/api/v1/runs", "rk-stale")) is None

    # Regression: complete() with mismatched owner hash cannot overwrite another caller's in_progress lock
    idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-owner", "hashNew")
    idempotency_store.complete("default", "u1", "POST:/api/v1/runs", "rk-owner", 200, {"stale": True}, request_hash="hashOld")
    with pytest.raises(ConflictError):
        idempotency_store.begin("default", "u1", "POST:/api/v1/runs", "rk-owner", "hashNew")

    idempotency_store.reset()
    reset_redis_client()


def test_postgres_only_quota_advisory_lock_atomicity(monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor

    pg_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not pg_url:
        pytest.skip("TEST_DATABASE_URL not configured")
    from app.core.config import settings
    from app.db import database

    monkeypatch.setattr(settings, "DATABASE_URL", pg_url)
    monkeypatch.setattr(settings, "REDIS_URL", "")
    database.reset_db_state()
    database.init_db(force=True)

    lim = RateLimiter(host_daily_limit=3, visitor_daily_limit=10, ip_daily_limit=10)
    lim.reset()
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _i: lim.reserve_capacity(units=1), range(12)))
    won = [rid for ok, rid, _ in results if ok and rid]
    assert len(won) == 3
    lim.reset()
    database.reset_db_state()
