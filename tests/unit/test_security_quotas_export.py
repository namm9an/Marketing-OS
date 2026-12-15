"""Phase 2 Milestone M2.3 unit & integration tests (Items 026-031).

Covers:
- Item 026: TrustedProxyFix drops x_host; user-scoped quota identity prevents cookie-rotation
  evasion; SQLite burst throttling on POST /api/login and heavy GET routes.
- Item 027: Production ALLOWED_ORIGINS fail-fast; double-submit CSRF token enforcement;
  security headers (X-Frame-Options, Referrer-Policy, CSP, HSTS).
- Item 028: RateLimiter without process-local threading.Lock; proportional visitor fan-out
  costs (6 digest, 3 triage, 1 run/chat); pruning old quota_global_gemini_calls rows.
- Item 029: 300s reservation TTL + refresh on consume; retries acquire from global pool instead
  of stealing sibling reservations; mock mode skips global reservation; invalid chat/triage
  inputs fail 400 before consuming quota; reservation released if visitor quota raises.
- Item 030: /api/history strict ASCII pagination (rejects '²' with 400), slim payload
  (include_result=False), total/limit/offset/has_more/next_offset metadata.
- Item 031: /api/export/markdown authoritative DB lookup (tenant-scoped, ignores forged
  client fields, 400 on missing ID, 404 on unknown/cross-tenant ID).
"""

import sqlite3
import time
from unittest.mock import patch

import httpx
import pytest

from app.core.auth import create_tenant, create_user
from app.core.config import Settings, settings
from app.core.rate_limiter import RateLimiter, rate_limiter
from app.core.security import login_rate_limiter, session_store
from app.db import database
from app.main import TrustedProxyFix, app
from app.services.llm_service import LLMService


@pytest.fixture(autouse=True)
def isolated_m23_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "m23.db")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 10)
    monkeypatch.setattr(settings, "IP_DAILY_LIMIT", 50)
    monkeypatch.setattr(settings, "LOGIN_BURST_LIMIT", 30)
    monkeypatch.setattr(settings, "READ_BURST_LIMIT", 120)
    monkeypatch.setattr(settings, "ENFORCE_CSRF", None)
    database.reset_db_state()
    database.init_db(force=True)
    rate_limiter.reset()
    login_rate_limiter.reset()
    session_store.reset()
    yield
    database.reset_db_state()


def _login(client, username=None, password=None, tenant=None):
    payload = {
        "username": username or settings.ADMIN_USER,
        "password": password or settings.ADMIN_PASSWORD,
    }
    if tenant:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


# --- Item 026: ProxyFix x_host, user-keyed quotas, burst throttling ---


def test_trusted_proxy_fix_does_not_trust_x_forwarded_host():
    captured = {}

    def inner_wsgi(environ, start_response):
        captured["HTTP_HOST"] = environ.get("HTTP_HOST")
        captured["REMOTE_ADDR"] = environ.get("REMOTE_ADDR")
        start_response("200 OK", [])
        return [b"ok"]

    wrapped = TrustedProxyFix(inner_wsgi, trusted_proxies=["127.0.0.1"], num_proxies=1)
    environ = {
        "REMOTE_ADDR": "127.0.0.1",
        "HTTP_HOST": "real.assay.internal",
        "HTTP_X_FORWARDED_HOST": "evil.attacker.test",
        "HTTP_X_FORWARDED_FOR": "203.0.113.9",
        "HTTP_X_FORWARDED_PROTO": "https",
        "wsgi.url_scheme": "http",
    }
    wrapped(environ, lambda status, headers: None)
    assert captured["HTTP_HOST"] == "real.assay.internal"
    assert captured["REMOTE_ADDR"] == "203.0.113.9"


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


# --- Item 027: CORS prod fail-fast, CSRF double-submit, security headers ---


def test_production_allowed_origins_validation():
    base = dict(
        ENVIRONMENT="production",
        ADMIN_PASSWORD="SuperStrongProdPassword!2026",
        SESSION_COOKIE_SECURE=True,
        GEMINI_API_KEY="prod-test-key",
    )
    with pytest.raises(ValueError, match="ALLOWED_ORIGINS"):
        Settings(**base, ALLOWED_ORIGINS=[])
    with pytest.raises(ValueError, match="Wildcard"):
        Settings(**base, ALLOWED_ORIGINS="*")
    with pytest.raises(ValueError, match="Loopback origin"):
        Settings(**base, ALLOWED_ORIGINS="http://localhost:5173")

    ok = Settings(**base, ALLOWED_ORIGINS="https://assay.example.com")
    assert ok.get_allowed_origins() == ["https://assay.example.com"]
    assert ok.csrf_enforced() is True

    opt_in = Settings(**base, ALLOWED_ORIGINS="http://localhost:5173", ALLOW_LOCALHOST_ORIGINS_IN_PROD=True)
    assert opt_in.get_allowed_origins() == ["http://localhost:5173"]


def test_csrf_double_submit_enforcement_and_security_headers(monkeypatch):
    monkeypatch.setattr(settings, "ENFORCE_CSRF", True)
    client = app.test_client()
    login_res = _login(client)
    assert login_res.status_code == 200
    csrf_token = login_res.get_json()["csrf_token"]
    assert csrf_token

    # Missing X-CSRF-Token must be rejected with 403
    no_hdr = client.post("/api/run", json={"goal": "Launch campaign"})
    assert no_hdr.status_code == 403
    assert no_hdr.get_json()["error"] == "csrf_token_invalid"

    # Mismatched X-CSRF-Token must be rejected with 403
    bad_hdr = client.post("/api/run", json={"goal": "Launch campaign"}, headers={"X-CSRF-Token": "wrong"})
    assert bad_hdr.status_code == 403

    # Matching X-CSRF-Token + csrf_token cookie succeeds
    ok = client.post("/api/run", json={"goal": "Launch campaign"}, headers={"X-CSRF-Token": csrf_token})
    assert ok.status_code == 200
    assert ok.headers.get("X-Frame-Options") == "DENY"
    assert ok.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "frame-ancestors 'none'" in (ok.headers.get("Content-Security-Policy") or "")

    # HSTS is emitted when SESSION_COOKIE_SECURE is enabled
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", True)
    hsts_res = client.get("/healthz")
    assert "max-age=" in (hsts_res.headers.get("Strict-Transport-Security") or "")

    # Authenticated /api/logout enforces CSRF when enabled
    assert client.post("/api/logout").status_code == 403
    assert client.post("/api/logout", headers={"X-CSRF-Token": csrf_token}).status_code == 200


# --- Item 028 & 029: RateLimiter lock removal, proportional fan-out, retries, mock skip ---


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


# --- Item 030: Strict ASCII pagination & slim history ---


def test_history_pagination_ascii_validation_and_slim_payload():
    client = app.test_client()
    assert _login(client).status_code == 200

    # Non-ASCII superscript digit '²' and negative/zero limits must return 400 (never 500)
    assert client.get("/api/history?limit=²").status_code == 400
    assert client.get("/api/history?offset=²").status_code == 400
    assert client.get("/api/history?limit=0").status_code == 400
    assert client.get("/api/history?limit=-5").status_code == 400

    for i in range(3):
        assert client.post("/api/run", json={"goal": f"Goal {i}"}).status_code == 200

    page1 = client.get("/api/history?limit=2&offset=0").get_json()
    assert page1["total"] == 3
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    assert page1["has_more"] is True
    assert page1["next_offset"] == 2
    assert len(page1["history"]) == 2
    # Slim summary: result blob is not hydrated in list response, result_available is True
    assert all(item["result"] is None and item["result_available"] is True for item in page1["history"])

    page2 = client.get("/api/history?limit=2&offset=2").get_json()
    assert len(page2["history"]) == 1
    assert page2["has_more"] is False
    assert page2["next_offset"] is None


# --- Item 031: Authoritative tenant-scoped /api/export/markdown ---


def test_export_markdown_is_authoritative_and_tenant_scoped():
    create_tenant("acme", name="Acme Corp", industry="Cloud", tenant_id="acme")
    create_user("acme_admin", "AcmePass!2026", role="admin", tenant_id="acme")

    c_default = app.test_client()
    assert _login(c_default).status_code == 200
    run_data = c_default.post("/api/run", json={"goal": "Default tenant secret goal"}).get_json()
    dec_id = run_data["decision"]["id"]

    # Missing ID -> 400
    assert c_default.post("/api/export/markdown", json={}).status_code == 400
    # Unknown ID -> 404
    assert c_default.post("/api/export/markdown", json={"decision_id": "does-not-exist"}).status_code == 404

    # Forged client text is ignored; stored DB goal is exported
    res = c_default.post(
        "/api/export/markdown",
        json={
            "decision_id": dec_id,
            "goalStatement": "FORGED GOAL",
            "decision": {"selected_option": "FORGED OPTION", "rationale": "FORGED RATIONALE"},
        },
    )
    assert res.status_code == 200
    md = res.get_data(as_text=True)
    assert "Default tenant secret goal" in md
    assert "FORGED GOAL" not in md
    assert "FORGED OPTION" not in md

    # Cross-tenant export must return 404
    c_acme = app.test_client()
    assert _login(c_acme, "acme_admin", "AcmePass!2026", tenant="acme").status_code == 200
    assert c_acme.post("/api/export/markdown", json={"decision_id": dec_id}).status_code == 404
