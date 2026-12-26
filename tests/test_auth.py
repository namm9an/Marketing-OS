"""Multi-tenancy, RBAC, password hashing, maker-checker, session store, and login lockout tests."""

import sqlite3
from unittest.mock import patch
import pytest
from app.agents.base import AGENT_REGISTRY
from app.core.auth import (
    create_tenant,
    create_user,
    hash_password,
    verify_password,
)
from app.core.config import settings
from app.db.database import (
    _expand_query_terms,
    get_connection,
    save_knowledge_unit,
    search_knowledge_units,
)
from app.graph import chat as chat_mod
from app.graph import digest as digest_mod
from app.graph import triage as triage_mod
from app.main import app
from app.memory import graph as mem_graph
from app.memory import store
import hashlib
from app.core.rate_limiter import RateLimiter
from app.core.security import LoginRateLimiter, SessionStore, login_rate_limiter, session_store
import json
import time
from unittest.mock import patch, MagicMock
from app.core.rate_limiter import rate_limiter, RateLimiter
from app.core.security import session_store, login_rate_limiter, validate_prompt
from app.db.database import get_all_decisions, get_connection
from app.memory.graph import rebuild_corpus_graph
from app.graph.chat import _history_block


def _login(client, username, password, tenant=None):
    payload = {"username": username, "password": password}
    if tenant is not None:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


def test_salted_password_hashing_and_rbac_enforcement(monkeypatch):
    pw = "  LongSecretPassword!2026_" + ("x" * 90)
    h1 = hash_password(pw)
    h2 = hash_password(pw)
    assert h1 != h2  # unique per-user salt
    assert pw not in h1
    assert h1.startswith(("$argon2id$", "$scrypt$"))
    assert verify_password(pw, h1) is True
    assert verify_password(pw.strip(), h1) is False
    assert verify_password(pw[:-1] + "y", h1) is False

    create_user("alice_viewer", "ViewerPass!2026", role="viewer")
    create_user("bob_operator", "OperatorPass!2026", role="operator")
    create_user("carol_cmo", "ReviewerPass!2026", role="cmo_reviewer")
    create_user("disabled_user", "DisabledPass!2026", role="admin", is_active=False)

    # Confirm plaintext password is never stored in SQLite users table
    conn = get_connection()
    try:
        hashes = [r[0] for r in conn.execute("SELECT password_hash FROM users").fetchall()]
        assert all(p not in h for h in hashes for p in ("ViewerPass!2026", "OperatorPass!2026", "ReviewerPass!2026"))
    finally:
        conn.close()

    # Inactive user rejected
    c_dis = app.test_client()
    assert _login(c_dis, "disabled_user", "DisabledPass!2026").status_code == 401

    # Once users table is populated, legacy env admin fallback is disabled
    assert _login(app.test_client(), settings.ADMIN_USER, settings.ADMIN_PASSWORD).status_code == 401

    # Viewer can read history/me, blocked (403) from mutating AI routes & review
    c_view = app.test_client()
    assert _login(c_view, "alice_viewer", "ViewerPass!2026").status_code == 200
    me = c_view.get("/api/me").get_json()
    assert me["authenticated"] is True and me["role"] == "viewer" and me["tenant_id"] == "default"
    assert c_view.get("/api/history").status_code == 200
    assert c_view.post("/api/run", json={"goal": "Launch H100"}).status_code == 403
    assert c_view.post("/api/chat", json={"agent": "branding", "message": "Hi"}).status_code == 403
    assert c_view.post("/api/triage", json={"agents": ["branding", "pr"], "message": "Hi"}).status_code == 403
    assert c_view.post("/api/digest", json={}).status_code == 403

    # Operator can run AI workflows, blocked (403) from reviewing decisions
    c_op = app.test_client()
    assert _login(c_op, "bob_operator", "OperatorPass!2026").status_code == 200
    run_res = c_op.post("/api/run", json={"goal": "Avoid a price war on H100", "agent_type": "branding"})
    assert run_res.status_code == 200
    did = run_res.get_json()["decision"]["id"]
    assert c_op.post(f"/api/decisions/{did}/review", json={"status": "approved", "reason": "op"}).status_code == 403
    assert c_view.post(f"/api/decisions/{did}/review", json={"status": "approved", "reason": "v"}).status_code == 403

    # CMO reviewer can approve operator's escalated decision
    c_cmo = app.test_client()
    assert _login(c_cmo, "carol_cmo", "ReviewerPass!2026").status_code == 200
    rev = c_cmo.post(f"/api/decisions/{did}/review", json={"status": "approved", "reason": "CMO sign-off"})
    assert rev.status_code == 200
    assert rev.get_json()["decision"]["reviewed_by"] == "carol_cmo"


def test_maker_checker_blocks_self_review_for_all_roles_and_handles_db_error():
    create_user("admin_maker", "AdminMaker!2026", role="admin")
    create_user("cmo_maker", "CmoMaker!2026", role="cmo_reviewer")

    c_admin = app.test_client()
    assert _login(c_admin, "admin_maker", "AdminMaker!2026").status_code == 200
    did_admin = c_admin.post("/api/run", json={"goal": "Avoid a price war"}).get_json()["decision"]["id"]

    # Even an admin cannot self-approve or self-reject their own decision
    r_self = c_admin.post(f"/api/decisions/{did_admin}/review", json={"status": "approved", "reason": "self"})
    assert r_self.status_code == 403
    assert r_self.get_json()["error"] == "maker_checker_violation"

    # A distinct cmo_reviewer CAN review admin_maker's decision
    c_cmo = app.test_client()
    assert _login(c_cmo, "cmo_maker", "CmoMaker!2026").status_code == 200
    assert c_cmo.post(f"/api/decisions/{did_admin}/review", json={"status": "approved", "reason": "four-eyes"}).status_code == 200

    # And cmo_maker cannot self-approve their own decision either
    did_cmo = c_cmo.post("/api/run", json={"goal": "Compliance breach risk check"}).get_json()["decision"]["id"]
    assert c_cmo.post(f"/api/decisions/{did_cmo}/review", json={"status": "approved", "reason": "self"}).status_code == 403

    # PersistenceError on DB failure during review -> HTTP 503
    with patch("app.db.database.get_connection", side_effect=sqlite3.OperationalError("disk full")):
        r_err = c_admin.post(f"/api/decisions/{did_cmo}/review", json={"status": "approved", "reason": "ok"})
        assert r_err.status_code == 503


def test_strict_multi_tenant_isolation_across_decisions_threads_memories_graph_and_ku():
    create_tenant("acme", "Acme Cloud", "Sovereign AI Cloud")
    create_tenant("globex", "Globex Compute", "Edge Inference")
    create_user("acme_op", "AcmePass!2026", role="admin", tenant_id="acme")
    create_user("globex_op", "GlobexPass!2026", role="admin", tenant_id="globex")

    c_acme = app.test_client()
    c_globex = app.test_client()
    assert _login(c_acme, "acme_op", "AcmePass!2026", tenant="acme").status_code == 200
    assert _login(c_globex, "globex_op", "GlobexPass!2026", tenant="globex").status_code == 200

    # 1. Decisions & reviews are strictly tenant-scoped
    r_acme = c_acme.post("/api/run", json={"goal": "Acme secret H100 roadmap", "agent_type": "branding"})
    assert r_acme.status_code == 200
    acme_did = r_acme.get_json()["decision"]["id"]

    assert any(d["id"] == acme_did for d in c_acme.get("/api/history").get_json()["history"])
    assert not any(d["id"] == acme_did for d in c_globex.get("/api/history").get_json()["history"])
    assert c_globex.get(f"/api/decisions/{acme_did}").status_code == 404
    assert c_globex.post(f"/api/decisions/{acme_did}/review", json={"status": "approved", "reason": "x"}).status_code == 404

    # 2. Chat threads, turns & tenant-prefixed namespaces (`tenant:<id>:agent:<name>`)
    chat_acme = c_acme.post(
        "/api/chat",
        json={"agent": "branding", "message": "Remember: never discount Acme H100 clusters against Nebius"},
    )
    assert chat_acme.status_code == 200
    chat_body = chat_acme.get_json()
    assert chat_body["namespace"] == "tenant:acme:agent:branding"
    acme_tid = chat_body["thread_id"]

    assert c_globex.get(f"/api/chat/thread/{acme_tid}").status_code == 404
    assert c_globex.post("/api/chat", json={"agent": "branding", "thread_id": acme_tid, "message": "hi"}).status_code == 400
    assert c_globex.get("/api/chat/threads?agent=branding").get_json()["threads"] == []
    assert c_globex.get("/api/memory?agent=branding").get_json()["memories"] == []
    assert len(c_acme.get("/api/memory?agent=branding").get_json()["memories"]) >= 1

    # 3. Graph traversal never leaks tenant memory anchors across tenants
    acme_mems = store.list_memories("tenant:acme:agent:branding", tenant_id="acme")
    assert acme_mems
    mem_graph.anchor_memory(acme_mems[0]["id"], "tenant:acme:agent:branding", "Acme H100 Nebius", tenant_id="acme")
    globex_hop = mem_graph.recall_by_graph(
        store.readable_namespaces("branding", tenant_id="globex"),
        "Nebius H100",
        tenant_id="globex",
    )
    assert acme_mems[0]["id"] not in globex_hop["memory_ids"]

    # 4. Tenant-specific knowledge units stay isolated while global L0 corpus remains shared
    save_knowledge_unit(
        "ku-acme-private-1", "pricing", "high",
        "Acme private internal H100 discount floor is $1.85/hr",
        organization="Acme Cloud", source_url="https://acme.internal/pricing",
        enriched_by="tenant_upload", tenant_id="acme",
    )
    acme_hits = [r["id"] for r in search_knowledge_units("discount floor", tenant_id="acme")]
    globex_hits = [r["id"] for r in search_knowledge_units("discount floor", tenant_id="globex")]
    assert "ku-acme-private-1" in acme_hits
    assert "ku-acme-private-1" not in globex_hits


def test_dynamic_target_organization_and_industry_rendering(monkeypatch):
    monkeypatch.setattr(settings, "TARGET_ORGANIZATION", "NebulaCompute")
    monkeypatch.setattr(settings, "TARGET_INDUSTRY", "Quantum Photonics Cloud")

    assert "nebulacompute" in _expand_query_terms("our H100 fleet", expand_taxonomy=True).lower()
    assert "customcorp" in _expand_query_terms("own pricing", expand_taxonomy=True, target_org="CustomCorp").lower()
    assert "NebulaCompute" in chat_mod._chat_contract()
    assert "Acme Cloud" in chat_mod._chat_contract(target_org="Acme Cloud")
    assert "NebulaCompute" in triage_mod._view_contract()
    assert "NebulaCompute" in triage_mod._merge_prompt()
    assert "quantum photonics cloud" in triage_mod._merge_prompt().lower()
    assert "NebulaCompute" in digest_mod._synth_prompt()
    assert "Acme Cloud" in digest_mod._synth_prompt(target_org="Acme Cloud", target_industry="Edge AI")
    assert "NebulaCompute" in AGENT_REGISTRY["branding"]["persona"]
    assert "Acme Cloud" in AGENT_REGISTRY.render_persona("branding", target_org="Acme Cloud")
    net = digest_mod.build_network(target_org="Acme Cloud")
    assert net["center_name"] == "Acme Cloud"


def test_active_session_reflects_live_user_disable_and_role_demotion_and_context_clears():
    from app.core.auth import get_tenant_context

    u = create_user("live_admin", "LiveAdmin!2026", role="admin")
    client = app.test_client()
    assert _login(client, "live_admin", "LiveAdmin!2026").status_code == 200
    assert client.post("/api/run", json={"goal": "Check active role"}).status_code == 200
    assert get_tenant_context() is None  # ContextVar reset on teardown

    # Demote live_admin -> viewer in DB: existing session must immediately lose execute_ai (403)
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE users SET role = 'viewer' WHERE id = ?", (u["id"],))
    finally:
        conn.close()
    assert client.post("/api/run", json={"goal": "Should be forbidden now"}).status_code == 403
    assert client.get("/api/me").get_json()["role"] == "viewer"

    # Deactivate live_admin in DB: existing session must immediately return 401
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE users SET is_active = 0 WHERE id = ?", (u["id"],))
    finally:
        conn.close()
    assert client.get("/api/history").status_code == 401
    assert get_tenant_context() is None


def test_unprefixed_namespace_rejected_for_non_default_tenant_and_ku_overwrite_blocked():
    create_tenant("acme2", "Acme Two", "AI Cloud")
    create_tenant("globex2", "Globex Two", "AI Cloud")
    with pytest.raises(ValueError, match="unprefixed private namespace"):
        store.add_memory("agent:branding", "should fail", tenant_id="acme2")

    save_knowledge_unit(
        "ku-owner-lock-1", "pricing", "high", "Acme2 secret rate",
        organization="Acme Two", enriched_by="tenant_upload", tenant_id="acme2",
    )
    with pytest.raises(ValueError, match="belongs to another tenant"):
        save_knowledge_unit(
            "ku-owner-lock-1", "pricing", "high", "Globex2 overwrite attempt",
            organization="Globex Two", enriched_by="tenant_upload", tenant_id="globex2",
        )


def test_triage_and_digest_tenant_isolation():
    create_tenant("alpha", "Alpha Cloud", "Sovereign Cloud")
    create_tenant("beta", "Beta AI", "Edge AI")
    create_user("alpha_op", "AlphaPass!2026", role="operator", tenant_id="alpha")
    create_user("beta_op", "BetaPass!2026", role="operator", tenant_id="beta")

    c_alpha = app.test_client()
    c_beta = app.test_client()
    assert _login(c_alpha, "alpha_op", "AlphaPass!2026", tenant="alpha").status_code == 200
    assert _login(c_beta, "beta_op", "BetaPass!2026", tenant="beta").status_code == 200

    tri = c_alpha.post(
        "/api/triage",
        json={"agents": ["branding", "pr"], "message": "Remember: never discount Alpha H100"},
    )
    assert tri.status_code == 200
    assert tri.get_json()["namespace"] == "tenant:alpha:triage:branding+pr"
    assert c_beta.get("/api/memory?agents=branding,pr").get_json()["memories"] == []
    assert c_beta.get("/api/digest/network").get_json()["center_name"] == "Beta AI"
    assert c_alpha.get("/api/digest/network").get_json()["center_name"] == "Alpha Cloud"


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


def test_valid_session_succeeds_and_logout_invalidates():
    client = app.test_client()
    login_res = client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )
    assert login_res.status_code == 200
    assert login_res.get_json()["success"] is True

    # Check that cookie is an opaque random session token, not static "authenticated_admin"
    cookie_header = login_res.headers.get("Set-Cookie", "")
    assert "auth_session=" in cookie_header
    assert "authenticated_admin" not in cookie_header

    # Authenticated access succeeds
    me_res = client.get("/api/me")
    assert me_res.status_code == 200
    assert me_res.get_json()["authenticated"] is True

    # Logout revokes session on server
    logout_res = client.post("/api/logout")
    assert logout_res.status_code == 200

    # Same client cannot access protected data anymore
    hist_res = client.get("/api/history")
    assert hist_res.status_code == 401


def test_repeated_failed_login_attempts_receive_429():
    client = app.test_client()
    login_rate_limiter.reset()

    # 5 failed login attempts
    for i in range(5):
        res = client.post(
            "/api/login",
            data=json.dumps({"username": "admin", "password": f"wrong_{i}"}),
            content_type="application/json",
        )
        assert res.status_code == 401
        assert res.get_json()["error"] == "Invalid credentials"

    # 6th attempt is throttled with 429
    res_blocked = client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "any_password"}),
        content_type="application/json",
    )
    assert res_blocked.status_code == 429
    assert "Retry-After" in res_blocked.headers
    assert res_blocked.get_json()["error"] == "rate_limit_exceeded"


def test_sqlite_backed_session_store_multi_process_persistence():
    import hashlib

    session_store.reset()

    # Create session
    token = session_store.create_session("admin_user_persistent")
    assert token is not None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    # Verify raw token is NOT stored plaintext, while SHA-256 hash IS persisted in SQLite
    conn = get_connection()
    try:
        raw_row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
        assert raw_row is None
        row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token_hash,)).fetchone()
        assert row is not None
        assert row["username"] == "admin_user_persistent"
        assert row["expires_at"] > time.time()
    finally:
        conn.close()

    # Verify session validates
    sess = session_store.validate_session(token)
    assert sess is not None
    assert sess["username"] == "admin_user_persistent"

    # Revoke session
    assert session_store.revoke_session(token) is True
    # Directly verify deleted in SQLite
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token_hash,)).fetchone()
        assert row is None
    finally:
        conn.close()


def test_redis_session_store_and_login_rate_limiter(monkeypatch):
    import os
    redis_url = os.environ.get("TEST_REDIS_URL", "").strip()
    if not redis_url:
        pytest.skip("TEST_REDIS_URL not configured")
    from app.core.config import settings
    from app.db.redis_client import reset_redis_client

    monkeypatch.setattr(settings, "REDIS_URL", redis_url)
    reset_redis_client()

    ss = SessionStore(default_ttl_seconds=60, max_sessions=2)
    ss.reset()
    t1 = ss.create_session("alice", user_id="u1", tenant_id="default", role="operator")
    t2 = ss.create_session("alice", user_id="u1", tenant_id="default", role="operator")
    assert ss.validate_session(t1)["username"] == "alice"
    t3 = ss.create_session("bob", user_id="u2", tenant_id="default", role="admin")
    # max_sessions=2 evicted oldest session (t1)
    assert ss.validate_session(t1) is None
    assert ss.validate_session(t2) is not None
    assert ss.validate_session(t3)["role"] == "admin"
    assert ss.revoke_user_sessions("u1") == 1
    assert ss.validate_session(t2) is None
    ss.reset()

    ll = LoginRateLimiter(max_attempts=2, window_seconds=60, max_buckets=1)
    ll.reset()
    assert ll.record_failure_if_allowed("10.0.0.1", now=100.0)[0] is True
    assert ll.record_failure_if_allowed("10.0.0.1", now=101.0)[0] is True
    assert ll.check("10.0.0.1", now=102.0)[0] is False
    # Fail closed: locked bucket must NOT be evicted by a new IP
    assert ll.record_failure_if_allowed("10.0.0.2", now=103.0)[0] is False
    assert ll.check("10.0.0.1", now=104.0)[0] is False
    ll.record_success("10.0.0.1")
    assert ll.check("10.0.0.1", now=105.0)[0] is True
    ll.reset()

    # Regression: user_id=None crossing max_sessions must not crash on cjson.null in Lua
    ss_none = SessionStore(default_ttl_seconds=60, max_sessions=1)
    ss_none.reset()
    n1 = ss_none.create_session("anon1", user_id=None, tenant_id="default", role="viewer")
    n2 = ss_none.create_session("anon2", user_id=None, tenant_id="default", role="viewer")
    assert ss_none.validate_session(n1) is None
    assert ss_none.validate_session(n2) is not None
    ss_none.reset()
    reset_redis_client()


# --- Dual-key login lockout, password policy, recovery & admin user lifecycle ---


def _login_ip(client, username, password, ip, tenant=None):
    payload = {"username": username, "password": password}
    if tenant is not None:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload, environ_overrides={"REMOTE_ADDR": ip})


def test_login_lockout_per_account_and_ip(monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "LOGIN_BURST_LIMIT", 100)
    create_tenant("acme_lk", "Acme Lockout", "Cloud")
    create_tenant("globex_lk", "Globex Lockout", "Edge")
    create_user("Alice", "AliceStrong!2026", role="operator", tenant_id="acme_lk")
    create_user("bob", "BobStrong!2026", role="operator", tenant_id="acme_lk")
    create_user("alice", "GlobexAlice!2026", role="operator", tenant_id="globex_lk")
    u_extra = [create_user(f"spray_{i}", f"SprayPass!2026_{i}", role="viewer", tenant_id="acme_lk") for i in range(6)]
    assert len(u_extra) == 6

    c = app.test_client()
    # Distributed credential stuffing across distinct IPs with mixed case variants
    variants = ["Alice", "alice", "ALICE", "Alice", "alice"]
    for idx, uname in enumerate(variants):
        res = _login_ip(c, uname, "WrongPass!2026", f"198.51.100.{idx + 1}", tenant="acme_lk")
        assert res.status_code == 401
    blocked = _login_ip(c, "ALICE", "AliceStrong!2026", "198.51.100.200", tenant="acme_lk")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1
    assert c.get("/api/me").get_json()["authenticated"] is False

    # Same username in another tenant stays completely unaffected
    ok_other_tenant = _login_ip(c, "alice", "GlobexAlice!2026", "198.51.100.201", tenant="globex_lk")
    assert ok_other_tenant.status_code == 200
    c.post("/api/logout")

    # Single-IP password spraying across distinct accounts triggers per-IP lockout
    spray_ip = "203.0.113.77"
    for i in range(5):
        r = _login_ip(c, f"spray_{i}", "BadPass!2026", spray_ip, tenant="acme_lk")
        assert r.status_code == 401
    blocked_ip = _login_ip(c, "spray_5", "SprayPass!2026_5", spray_ip, tenant="acme_lk")
    assert blocked_ip.status_code == 429
    assert int(blocked_ip.headers["Retry-After"]) >= 1
    # Clean IP can still log in to untouched spray_5 account
    ok_clean_ip = _login_ip(c, "spray_5", "SprayPass!2026_5", "203.0.113.78", tenant="acme_lk")
    assert ok_clean_ip.status_code == 200

    # Lock bob, then unlock Alice & verify success clears Alice's IP + account bucket while bob stays locked
    for i in range(5):
        _login_ip(c, "bob", "WrongBob!2026", f"192.0.2.{i + 1}", tenant="acme_lk")
    assert _login_ip(c, "bob", "BobStrong!2026", "192.0.2.99", tenant="acme_lk").status_code == 429
    login_rate_limiter.clear_account_lockout("acme_lk", "alice")
    assert _login_ip(c, "Alice", "WrongAlice!2026", "192.0.2.150", tenant="acme_lk").status_code == 401
    assert _login_ip(c, "Alice", "AliceStrong!2026", "192.0.2.150", tenant="acme_lk").status_code == 200
    # After clearing, a single wrong attempt from same IP is 401, not 429
    assert _login_ip(c, "Alice", "WrongAlice!2026", "192.0.2.150", tenant="acme_lk").status_code == 401
    assert _login_ip(c, "bob", "BobStrong!2026", "192.0.2.99", tenant="acme_lk").status_code == 429


def test_login_unknown_user_parity(monkeypatch):
    from app import main
    from app.core import auth as auth_mod

    monkeypatch.setattr(settings, "LOGIN_MAX_ATTEMPTS", 3)
    create_user("known_active", "KnownPass!2026", role="operator")
    create_user("known_inactive", "InactivePass!2026", role="operator", is_active=False)

    client = app.test_client()
    bodies = []
    for idx, (uname, tenant) in enumerate([
        ("known_active", None),
        ("known_inactive", None),
        ("secret_probe_xyz987", None),
        ("known_active", "no_such_tenant"),
    ]):
        orig_cmp = main.hmac.compare_digest
        with patch.object(main.hmac, "compare_digest", wraps=orig_cmp) as cmp_spy, \
             patch.object(auth_mod, "verify_password", wraps=auth_mod.verify_password) as kdf_spy:
            res = _login_ip(client, uname, "WrongPassword!99", f"198.51.100.{idx + 10}", tenant=tenant)
        assert res.status_code == 401
        assert cmp_spy.call_count == 2
        assert all(len(arg) == 32 for call in cmp_spy.call_args_list for arg in call.args)
        assert kdf_spy.call_count == 1
        bodies.append(res.get_data(as_text=True))
    assert len(set(bodies)) == 1

    # Unknown user locks out at identical threshold
    for i in range(2):
        assert _login_ip(client, "secret_probe_xyz987", "Wrong!1234", f"198.51.100.{50 + i}").status_code == 401
    assert _login_ip(client, "secret_probe_xyz987", "Wrong!1234", "198.51.100.55").status_code == 429

    # Namespace isolation & zero collision on ambiguous tuples and IP-shaped usernames
    k_ip_user = login_rate_limiter.account_key("default", "127.0.0.1")
    assert k_ip_user != "127.0.0.1"
    assert not k_ip_user.startswith("ip:")
    assert login_rate_limiter.account_key("a:b", "c") != login_rate_limiter.account_key("a", "b:c")
    for _ in range(3):
        login_rate_limiter.record_failure_if_allowed(k_ip_user)
    assert login_rate_limiter.check("127.0.0.1")[0] is True

    # Zero raw usernames leaked into DB lockout keys
    conn = get_connection()
    try:
        keys = [r[0] for r in conn.execute("SELECT ip FROM login_failures").fetchall()]
    finally:
        conn.close()
    assert keys
    assert all("secret_probe_xyz987" not in k and "known_active" not in k for k in keys)


def test_password_policy(monkeypatch):
    import random
    from app.core.auth import create_password_reset_token, generate_recovery_codes, validate_password_policy

    monkeypatch.setattr(settings, "RECOVERY_BURST_LIMIT", 200)
    rng = random.Random(20261226)

    # Rejects boundary, whitespace-only, control chars, single-char repeats, and weak defaults
    invalid_passwords = [
        "Ab1!xyz8901",
        "Ab1!" + ("x" * 1021),
        " " * 12,
        "\u00a0" * 12,
        "valid\x00pass123",
        "valid\npass123",
        "valid\rpass123",
        "valid\tpass123",
        "valid\x1fpass123",
        "a" * 12,
        "A" * 12,
        "1" * 12,
        "!" * 12,
        "\u00e9" * 12,
        "marketing2026",
        "Marketing2026",
        "password1234",
        "PASSWORD1234",
        "123456789012",
    ]
    for bad in invalid_passwords:
        with pytest.raises(ValueError):
            validate_password_policy(bad)

    # Property check: printable strings of length 12..1024 with >=2 distinct chars pass verbatim
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!@#$%^&*_- "
    for _ in range(40):
        length = rng.randint(12, 128)
        pw = "".join(rng.choice(alphabet) for _ in range(length))
        if len(set(pw)) >= 2 and pw.strip() and pw.lower() not in {"marketing2026", "password1234", "123456789012"}:
            assert validate_password_policy(pw) == pw

    # Exact edge acceptance & zero trimming across reset-confirm and recover without burning token/code
    create_user("pol_admin", "PolicyAdmin!2026", role="admin")
    u = create_user("pol_user", "InitialPolicy!2026", role="operator")
    rst = create_password_reset_token(u["id"], "default")["reset_token"]
    code = generate_recovery_codes(u["id"], "default", "InitialPolicy!2026")[0]
    c = app.test_client()

    # Invalid password must return 400 and MUST NOT consume reset token or recovery code
    assert c.post("/api/v1/auth/password-reset/confirm", json={"token": rst, "new_password": "short"}).status_code == 400
    assert c.post("/api/v1/auth/recover", json={"username": "pol_user", "recovery_code": code, "new_password": "short"}).status_code == 400

    # Spaced password accepted verbatim; trimmed version fails login
    spaced_pw = "  valid pass  "
    assert c.post("/api/v1/auth/password-reset/confirm", json={"token": rst, "new_password": spaced_pw}).status_code == 200
    assert _login(c, "pol_user", "valid pass").status_code == 401
    assert _login(c, "pol_user", "  valid pass").status_code == 401
    assert _login(c, "pol_user", spaced_pw).status_code == 200

    # 1024-char password accepted verbatim with zero 72-byte truncation
    long_pw = "Ab1!" + ("x" * 1019) + "Z"
    assert len(long_pw) == 1024
    assert c.post("/api/v1/auth/recover", json={"username": "pol_user", "recovery_code": code, "new_password": long_pw}).status_code == 200
    assert _login(c, "pol_user", long_pw[:-1]).status_code == 401
    assert _login(c, "pol_user", long_pw[:-1] + "Y").status_code == 401
    assert _login(c, "pol_user", long_pw).status_code == 200


def test_password_change(monkeypatch):
    from app.core.auth import create_password_reset_token
    from app.core.m2m_auth import create_m2m_api_key

    # Bootstrap dev user rejected when DB has no users
    c_boot = app.test_client()
    assert _login(c_boot, settings.ADMIN_USER, settings.ADMIN_PASSWORD).status_code == 200
    assert c_boot.post("/api/v1/account/password", json={
        "current_password": settings.ADMIN_PASSWORD,
        "new_password": "NewBootstrapPass!2026",
    }).status_code == 403

    # Setup persistent DB users
    u1 = create_user("chg_u1", "OldValidPass!2026", role="operator")
    u2 = create_user("chg_u2", "OtherValidPass!2026", role="operator")
    rst1 = create_password_reset_token(u1["id"], "default")["reset_token"]
    rst2 = create_password_reset_token(u2["id"], "default")["reset_token"]

    # M2M key rejected even with manage_users
    m2m_raw = create_m2m_api_key("admin-bot", role="admin", scopes=["read", "manage_users"])["api_key"]
    assert app.test_client().post(
        "/api/v1/account/password",
        json={"current_password": "OldValidPass!2026", "new_password": "BrandNewPass!2026"},
        headers={"Authorization": f"Bearer {m2m_raw}"},
    ).status_code == 403

    c1 = app.test_client()
    c1_other = app.test_client()
    c2 = app.test_client()
    r1 = _login(c1, "chg_u1", "OldValidPass!2026")
    old_sess = c1.get_cookie("auth_session").value
    old_csrf = r1.get_json()["csrf_token"]
    assert _login(c1_other, "chg_u1", "OldValidPass!2026").status_code == 200
    assert _login(c2, "chg_u2", "OtherValidPass!2026").status_code == 200

    # Partial login lockout on u1
    login_rate_limiter.record_failure_if_allowed(login_rate_limiter.account_key("default", "chg_u1"))

    # Bad CSRF, wrong current password, same password, extra field
    monkeypatch.setattr(settings, "ENFORCE_CSRF", True)
    assert c1.post("/api/v1/account/password", json={"current_password": "OldValidPass!2026", "new_password": "BrandNewPass!2026"}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert c1.post("/api/v1/account/password", json={"current_password": "WrongPassword!2026", "new_password": "BrandNewPass!2026"}, headers={"X-CSRF-Token": old_csrf}).status_code == 401
    assert c1.post("/api/v1/account/password", json={"current_password": "OldValidPass!2026", "new_password": "OldValidPass!2026"}, headers={"X-CSRF-Token": old_csrf}).status_code == 400
    assert c1.post("/api/v1/account/password", json={"current_password": "OldValidPass!2026", "new_password": "BrandNewPass!2026", "role": "admin"}, headers={"X-CSRF-Token": old_csrf}).status_code == 400

    # Valid change rotates session & CSRF, kills secondary session, invalidates rst1, clears lockout
    chg = c1.post(
        "/api/v1/account/password",
        json={"current_password": "OldValidPass!2026", "new_password": "  BrandNewPass!2026  "},
        headers={"X-CSRF-Token": old_csrf},
    )
    assert chg.status_code == 200
    new_csrf = chg.get_json()["csrf_token"]
    new_sess = c1.get_cookie("auth_session").value
    assert new_sess != old_sess
    assert new_csrf != old_csrf
    assert chg.get_json()["password_changed_at"]

    # Old session rejected; secondary session rejected; u2 untouched
    c_old = app.test_client()
    c_old.set_cookie("auth_session", old_sess)
    assert c_old.get("/api/history").status_code == 401
    assert c1_other.get("/api/history").status_code == 401
    assert c2.get("/api/history").status_code == 200
    assert c1.get("/api/history").status_code == 200

    # New session rejects old CSRF, accepts new CSRF
    assert c1.post("/api/v1/account/recovery-codes", json={"current_password": "  BrandNewPass!2026  "}, headers={"X-CSRF-Token": old_csrf}).status_code == 403
    assert c1.post("/api/v1/account/recovery-codes", json={"current_password": "  BrandNewPass!2026  "}, headers={"X-CSRF-Token": new_csrf}).status_code == 200

    # rst1 invalidated; rst2 untouched
    assert app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst1, "new_password": "ShouldFailReset!2026"}).status_code == 400
    assert app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst2, "new_password": "U2ResetWorked!2026"}).status_code == 200

    # Account lockout cleared
    assert login_rate_limiter.is_account_locked("default", "chg_u1")[0] is False
    assert _login(app.test_client(), "chg_u1", "OldValidPass!2026").status_code == 401
    assert _login(app.test_client(), "chg_u1", "  BrandNewPass!2026  ").status_code == 200


def test_password_reset_flow(monkeypatch):
    from app.core import auth as auth_mod
    from app.core.auth import create_password_reset_token, consume_password_reset_token, InvalidResetTokenError
    from app.core.m2m_auth import create_m2m_api_key

    monkeypatch.setattr(settings, "RECOVERY_BURST_LIMIT", 100)
    monkeypatch.setattr(settings, "LOGIN_MAX_ATTEMPTS", 5)

    create_tenant("t_rst_2", "Tenant Two", "Cloud")
    create_tenant("t_rst_off", "Inactive Tenant", "Cloud")
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE tenants SET is_active = 0 WHERE id = 't_rst_off'")
    finally:
        conn.close()

    a1 = create_user("rst_admin", "RstAdmin!2026", role="admin")
    a2 = create_user("rst_admin_2", "RstAdmin2!2026", role="admin")
    u1 = create_user("rst_u1", "RstUser1!2026", role="operator")
    u_off = create_user("rst_off", "RstOff!2026", role="operator", is_active=False)
    u_t2 = create_user("rst_t2", "RstT2!2026", role="viewer", tenant_id="t_rst_2")
    u_toff = create_user("rst_toff", "RstTOff!2026", role="viewer", tenant_id="t_rst_off")
    u_view = create_user("rst_view", "RstView!2026", role="viewer")
    m_low = create_m2m_api_key("low-mgr", role="admin", scopes=["read", "manage_users"])["api_key"]
    m_no = create_m2m_api_key("no-mgr", role="operator", scopes=["read"])["api_key"]

    c_admin = app.test_client()
    assert _login(c_admin, "rst_admin", "RstAdmin!2026").status_code == 200
    assert app.test_client().post(f"/api/v1/users/{u1['id']}/reset-token", json={}, headers={"Authorization": f"Bearer {m_no}"}).status_code == 403
    assert app.test_client().post(f"/api/v1/users/{a2['id']}/reset-token", json={}, headers={"Authorization": f"Bearer {m_low}"}).status_code == 403
    assert app.test_client().post(f"/api/v1/users/{u_view['id']}/reset-token", json={}, headers={"Authorization": f"Bearer {m_low}"}).status_code == 200
    assert c_admin.post(f"/api/v1/users/{u_t2['id']}/reset-token", json={}).status_code == 404
    assert c_admin.post(f"/api/v1/users/{u_off['id']}/reset-token", json={}).status_code == 409
    assert c_admin.post(f"/api/v1/users/{u1['id']}/reset-token", json={"ttl_seconds": 59}).status_code == 400
    assert c_admin.post(f"/api/v1/users/{u1['id']}/reset-token", json={"ttl_seconds": 86401}).status_code == 400
    assert c_admin.post(f"/api/v1/users/{u1['id']}/reset-token", json={"ttl_seconds": True}).status_code == 400

    # Superseding prior token & hashed DB storage
    t_first = c_admin.post(f"/api/v1/users/{u1['id']}/reset-token", json={"ttl_seconds": 60}).get_json()
    t_second = c_admin.post(f"/api/v1/users/{u1['id']}/reset-token", json={"ttl_seconds": 86400}).get_json()
    assert t_first["reset_token"].startswith("assay_rst_")
    assert t_second["reset_token"] != t_first["reset_token"]
    conn = get_connection()
    try:
        rows = conn.execute("SELECT token_hash, token_prefix, used_at FROM password_reset_tokens WHERE user_id = ?", (u1["id"],)).fetchall()
        assert len(rows) == 2
        assert all(t_second["reset_token"] not in r["token_hash"] and len(r["token_hash"]) == 64 for r in rows)
        assert sum(1 for r in rows if r["used_at"] is None) == 1
    finally:
        conn.close()

    # Exact clock boundary check on direct core helper (expires_at - 1 succeeds, expires_at fails)
    t_clk = create_password_reset_token(u_view["id"], "default", ttl_seconds=60, now=1000.0)
    with pytest.raises(InvalidResetTokenError):
        consume_password_reset_token(t_clk["reset_token"], "ClockExpired!2026", now=1060.0)
    ok_clk = consume_password_reset_token(t_clk["reset_token"], "ClockValid!2026", now=1059.0)
    assert ok_clk["user_id"] == u_view["id"]

    # Indistinguishable generic 400 + identical KDF call across all invalid token states
    t_exp = create_password_reset_token(u_view["id"], "default", ttl_seconds=60, now=1000.0)["reset_token"]
    t_inact_u = create_password_reset_token(u1["id"], "default", ttl_seconds=3600)["reset_token"]
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE password_reset_tokens SET tenant_id = 't_rst_off', user_id = ? WHERE token_hash = ?", (u_toff["id"], hashlib.sha256(t_inact_u.encode()).hexdigest()))
    finally:
        conn.close()
    t_inact_u2 = create_password_reset_token(u1["id"], "default", ttl_seconds=3600)["reset_token"]
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE users SET is_active = 0 WHERE id = ?", (u1["id"],))
    finally:
        conn.close()
    fake_rst = "".join(["assay_rst_", "nonexistent_", "token_000000"])
    bodies = []
    for idx, tok in enumerate([
        fake_rst,
        "not-even-a-token",
        t_first["reset_token"],
        t_exp,
        t_clk["reset_token"],
        t_inact_u,
        t_inact_u2,
    ]):
        with patch.object(auth_mod, "hash_password", wraps=auth_mod.hash_password) as h_spy:
            res = app.test_client().post(
                "/api/v1/auth/password-reset/confirm",
                json={"token": tok, "new_password": "ValidResetPass!2026"},
                environ_overrides={"REMOTE_ADDR": f"198.51.100.{100 + idx}"},
            )
        assert res.status_code == 400
        assert h_spy.call_count == 1
        bodies.append((res.get_json()["error"], res.get_json()["message"]))
    assert len(set(bodies)) == 1

    # Re-enable u1, issue fresh token, lock account, attach ambient a1 cookie -> ignored, sessions revoked, lockout cleared
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE users SET is_active = 1 WHERE id = ?", (u1["id"],))
    finally:
        conn.close()
    c_u1 = app.test_client()
    assert _login(c_u1, "rst_u1", "RstUser1!2026").status_code == 200
    for _ in range(5):
        login_rate_limiter.record_failure_if_allowed(login_rate_limiter.account_key("default", "rst_u1"))
    t_live = create_password_reset_token(u1["id"], "default", ttl_seconds=1800)["reset_token"]
    confirm = c_admin.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": t_live, "new_password": "  FinalResetPw!2026  "},
    )
    assert confirm.status_code == 200
    assert "auth_session=" not in confirm.headers.get("Set-Cookie", "")
    assert c_u1.get("/api/history").status_code == 401
    assert c_admin.get("/api/history").status_code == 200  # ambient cookie untouched
    assert login_rate_limiter.is_account_locked("default", "rst_u1")[0] is False
    assert _login(app.test_client(), "rst_u1", "  FinalResetPw!2026  ").status_code == 200


def test_account_recovery_codes(monkeypatch):
    from app.core import auth as auth_mod
    from app.core.auth import _hash_recovery_code, generate_recovery_codes

    monkeypatch.setattr(settings, "RECOVERY_BURST_LIMIT", 100)
    monkeypatch.setattr(settings, "LOGIN_MAX_ATTEMPTS", 3)

    u1 = create_user("rec_u1", "RecUser1!2026", role="operator")
    u2 = create_user("rec_u2", "RecUser2!2026", role="operator")
    assert _hash_recovery_code(u1["id"], "ABCD2345EFGH6789") != _hash_recovery_code(u2["id"], "ABCD2345EFGH6789")

    c1 = app.test_client()
    assert _login(c1, "rec_u1", "RecUser1!2026").status_code == 200
    old_codes = c1.post("/api/v1/account/recovery-codes", json={"current_password": "RecUser1!2026"}).get_json()["recovery_codes"]
    assert len(old_codes) == 8 and len(set(old_codes)) == 8
    # Wrong current_password keeps existing codes intact
    assert c1.post("/api/v1/account/recovery-codes", json={"current_password": "Wrong!2026"}).status_code == 401
    fresh_codes = c1.post("/api/v1/account/recovery-codes", json={"current_password": "RecUser1!2026"}).get_json()["recovery_codes"]
    assert len(fresh_codes) == 8 and not (set(old_codes) & set(fresh_codes))
    u2_codes = generate_recovery_codes(u2["id"], "default", "RecUser2!2026")

    # Confirm DB stores only hashes, zero raw assay_rc_ strings
    conn = get_connection()
    try:
        stored = [r[0] for r in conn.execute("SELECT code_hash FROM user_recovery_codes WHERE user_id = ?", (u1["id"],)).fetchall()]
        assert len(stored) == 8 and all("assay_rc_" not in h and len(h) == 64 for h in stored)
    finally:
        conn.close()

    # All invalid recovery paths return indistinguishable generic 401 + KDF work
    bad_rc_fmt = "".join(["assay_rc_", "XXXX-XXXX-", "XXXX-XXXX"])
    bad_rc_num = "".join(["assay_rc_", "2222-3333-", "4444-5555"])
    bodies = []
    for idx, (uname, code, tenant) in enumerate([
        ("ghost_rec", fresh_codes[0], None),
        ("rec_u1", fresh_codes[0], "no_such_tenant"),
        ("rec_u1", old_codes[0], None),
        ("rec_u1", u2_codes[0], None),
        ("rec_u1", bad_rc_fmt, None),
    ]):
        with patch.object(auth_mod, "hash_password", wraps=auth_mod.hash_password) as h_spy:
            r = app.test_client().post(
                "/api/v1/auth/recover",
                json={"username": uname, "recovery_code": code, "new_password": "RecoveredPass!2026", **({"tenant": tenant} if tenant else {})},
                environ_overrides={"REMOTE_ADDR": f"203.0.113.{10 + idx}"},
            )
        assert r.status_code == 401
        assert h_spy.call_count == 1
        bodies.append((r.get_json()["error"], r.get_json()["message"]))
    assert len(set(bodies)) == 1

    # Distributed recovery brute-force locks account after max_attempts (3 failed -> 4th is 429)
    for i in range(3):
        assert app.test_client().post(
            "/api/v1/auth/recover",
            json={"username": "rec_u2", "recovery_code": bad_rc_num, "new_password": "RecoveredPass!2026"},
            environ_overrides={"REMOTE_ADDR": f"192.0.2.{20 + i}"},
        ).status_code == 401
    assert app.test_client().post(
        "/api/v1/auth/recover",
        json={"username": "rec_u2", "recovery_code": bad_rc_num, "new_password": "RecoveredPass!2026"},
        environ_overrides={"REMOTE_ADDR": "192.0.2.25"},
    ).status_code == 429

    # Fresh user: valid recovery succeeds while login lockout is active (without clearing recovery bucket)
    u3 = create_user("rec_u3", "RecUser3!2026", role="operator")
    u3_codes = generate_recovery_codes(u3["id"], "default", "RecUser3!2026")
    c3 = app.test_client()
    assert _login(c3, "rec_u3", "RecUser3!2026").status_code == 200
    for _ in range(3):
        login_rate_limiter.record_failure_if_allowed(login_rate_limiter.account_key("default", "rec_u3"))
    ok = app.test_client().post(
        "/api/v1/auth/recover",
        json={"username": "rec_u3", "recovery_code": u3_codes[0].lower(), "new_password": "  RecoveredOk!2026  "},
        environ_overrides={"REMOTE_ADDR": "203.0.113.200"},
    )
    assert ok.status_code == 200
    assert "auth_session=" not in ok.headers.get("Set-Cookie", "")
    assert ok.get_json()["remaining_recovery_codes"] == 7
    assert c3.get("/api/history").status_code == 401
    assert login_rate_limiter.is_account_locked("default", "rec_u3")[0] is False
    assert _login(app.test_client(), "rec_u3", "  RecoveredOk!2026  ").status_code == 200
    # Replaying used code fails
    assert app.test_client().post(
        "/api/v1/auth/recover",
        json={"username": "rec_u3", "recovery_code": u3_codes[0], "new_password": "ReplayShouldFail!2026"},
        environ_overrides={"REMOTE_ADDR": "203.0.113.201"},
    ).status_code == 401


def test_admin_user_management():
    from app.core.auth import create_password_reset_token
    from app.core.m2m_auth import create_m2m_api_key

    create_tenant("t_um_2", "Tenant Two UM", "Cloud")
    a1 = create_user("um_a1", "UmAdmin1!2026", role="admin", email="a1@example.com")
    a2 = create_user("um_a2", "UmAdmin2!2026", role="admin")
    u_t2 = create_user("um_t2", "UmT2!2026", role="admin", tenant_id="t_um_2")
    m_low = create_m2m_api_key("low-mgr", role="admin", scopes=["read", "manage_users"])["api_key"]
    m_no = create_m2m_api_key("no-mgr", role="operator", scopes=["read"])["api_key"]

    c_a1 = app.test_client()
    assert _login(c_a1, "um_a1", "UmAdmin1!2026").status_code == 200

    # Non-admin M2M blocked; low-perm M2M cannot create/edit/demote/unlock/revoke admins
    assert app.test_client().get("/api/v1/users", headers={"Authorization": f"Bearer {m_no}"}).status_code == 403
    assert app.test_client().post(
        "/api/v1/users",
        json={"username": "bad_adm", "password": "BadAdminPass!2026", "role": "admin"},
        headers={"Authorization": f"Bearer {m_low}"},
    ).status_code == 403
    assert app.test_client().patch(
        f"/api/v1/users/{a2['id']}",
        json={"role": "viewer"},
        headers={"Authorization": f"Bearer {m_low}"},
    ).status_code == 403
    assert app.test_client().post(
        f"/api/v1/users/{a2['id']}/unlock",
        json={},
        headers={"Authorization": f"Bearer {m_low}"},
    ).status_code == 403
    assert app.test_client().post(
        f"/api/v1/users/{a2['id']}/revoke-sessions",
        json={},
        headers={"Authorization": f"Bearer {m_low}"},
    ).status_code == 403

    # Create user with NULL email (multiple allowed) + email uniqueness
    r_v1 = c_a1.post("/api/v1/users", json={"username": "um_v1", "password": "ViewerPassOne!2026", "role": "viewer"})
    assert r_v1.status_code == 201
    v1 = r_v1.get_json()["user"]
    assert c_a1.post("/api/v1/users", json={"username": "um_v2", "password": "ViewerPassTwo!2026", "role": "viewer"}).status_code == 201
    assert c_a1.post("/api/v1/users", json={"username": "um_dup", "password": "ViewerPassDup!2026", "role": "viewer", "email": "A1@EXAMPLE.COM"}).status_code == 409
    assert c_a1.post("/api/v1/users", json={"username": "um_a1", "password": "ViewerPassDup!2026", "role": "viewer"}).status_code == 409

    # Cross-tenant returns 404 everywhere
    assert c_a1.patch(f"/api/v1/users/{u_t2['id']}", json={"role": "viewer"}).status_code == 404
    assert c_a1.post(f"/api/v1/users/{u_t2['id']}/unlock", json={}).status_code == 404
    assert c_a1.post(f"/api/v1/users/{u_t2['id']}/revoke-sessions", json={}).status_code == 404

    # Self-demotion & self-deactivation blocked (409)
    assert c_a1.patch(f"/api/v1/users/{a1['id']}", json={"role": "viewer"}).status_code == 409
    assert c_a1.patch(f"/api/v1/users/{a1['id']}", json={"is_active": False}).status_code == 409

    # Email update & clear via explicit null
    assert c_a1.patch(f"/api/v1/users/{v1['id']}", json={"email": "v1@example.com"}).get_json()["user"]["email"] == "v1@example.com"
    assert c_a1.patch(f"/api/v1/users/{v1['id']}", json={"email": None}).get_json()["user"]["email"] is None

    # Deactivation revokes sessions & pending reset tokens; reactivation does not resurrect
    c_v1 = app.test_client()
    assert _login(c_v1, "um_v1", "ViewerPassOne!2026").status_code == 200
    rst = create_password_reset_token(v1["id"], "default")["reset_token"]
    assert c_a1.patch(f"/api/v1/users/{v1['id']}", json={"is_active": False}).status_code == 200
    assert c_v1.get("/api/history").status_code == 401
    assert app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst, "new_password": "ShouldFailDead!2026"}).status_code == 400
    assert c_a1.patch(f"/api/v1/users/{v1['id']}", json={"is_active": True}).status_code == 200
    assert c_v1.get("/api/history").status_code == 401
    assert app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst, "new_password": "ShouldFailDead!2026"}).status_code == 400

    # Unlock clears BOTH login and recovery lockouts; listing reflects locked flag with zero secrets
    login_rate_limiter.record_failure_if_allowed(login_rate_limiter.account_key("default", "um_v1"))
    for _ in range(5):
        login_rate_limiter.record_failure_if_allowed(login_rate_limiter.account_key("default", "um_v1"))
        login_rate_limiter.record_failure_if_allowed(login_rate_limiter.recovery_account_key("default", "um_v1"))
    listed = c_a1.get("/api/v1/users").get_json()["users"]
    raw_list_text = json.dumps(listed)
    for forbidden in ("password_hash", "token_hash", "code_hash", "assay_rst_", "assay_rc_"):
        assert forbidden not in raw_list_text
    assert all(u["tenant_id"] == "default" for u in listed)
    assert next(u for u in listed if u["id"] == v1["id"])["locked"] is True
    assert c_a1.post(f"/api/v1/users/{v1['id']}/unlock", json={}).status_code == 200
    assert login_rate_limiter.is_account_locked("default", "um_v1")[0] is False
    assert login_rate_limiter.check(login_rate_limiter.recovery_account_key("default", "um_v1"))[0] is True
    listed_after = c_a1.get("/api/v1/users").get_json()["users"]
    assert next(u for u in listed_after if u["id"] == v1["id"])["locked"] is False

    # Happy-path admin revoke-sessions invalidates target sessions
    c_rev = app.test_client()
    assert _login(c_rev, "um_v1", "ViewerPassOne!2026").status_code == 200
    rev_res = c_a1.post(f"/api/v1/users/{v1['id']}/revoke-sessions", json={})
    assert rev_res.status_code == 200 and rev_res.get_json()["sessions_revoked"] >= 1
    assert c_rev.get("/api/history").status_code == 401


def test_auth_cli():
    import os
    import subprocess
    import sys

    env = {**os.environ, "DB_PATH": str(settings.DB_PATH)}
    def _run_cli(*args, extra_env=None):
        e = {**env, **(extra_env or {})}
        return subprocess.run([sys.executable, "-m", "app.core.auth", *args], env=e, capture_output=True, text=True)

    # Weak password rejected with nonzero exit and no echo
    bad = _run_cli("create-user", "--username", "cli_bad", "--password", "short")
    assert bad.returncode != 0 and "short" not in bad.stdout

    ok = _run_cli("create-user", "--username", "cli_u1", "--email", "cli@example.com", "--role", "operator", extra_env={"USER_PASSWORD": "CliInitialPass!2026"})
    assert ok.returncode == 0, ok.stderr
    assert "CliInitialPass!2026" not in ok.stdout

    tok_proc = _run_cli("issue-reset-token", "--username", "cli_u1", "--ttl", "120")
    assert tok_proc.returncode == 0 and tok_proc.stdout.strip().startswith("assay_rst_")

    rst_proc = _run_cli("reset-password", "--username", "cli_u1", extra_env={"USER_PASSWORD": "CliResetPass!2026"})
    assert rst_proc.returncode == 0 and "CliResetPass!2026" not in rst_proc.stdout
    assert _login(app.test_client(), "cli_u1", "CliResetPass!2026").status_code == 200

    assert _run_cli("deactivate-user", "--username", "cli_u1").returncode == 0
    assert _login(app.test_client(), "cli_u1", "CliResetPass!2026").status_code == 401
    assert _run_cli("reactivate-user", "--username", "cli_u1").returncode == 0
    c_cli = app.test_client()
    assert _login(c_cli, "cli_u1", "CliResetPass!2026").status_code == 200
    for _ in range(5):
        login_rate_limiter.record_failure_if_allowed(login_rate_limiter.account_key("default", "cli_u1"))
    assert login_rate_limiter.is_account_locked("default", "cli_u1")[0] is True
    assert _run_cli("unlock-user", "--username", "cli_u1").returncode == 0
    assert login_rate_limiter.is_account_locked("default", "cli_u1")[0] is False
    assert _run_cli("revoke-sessions", "--username", "cli_u1").returncode == 0
    assert c_cli.get("/api/history").status_code == 401


def test_auth_concurrency(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.core.auth import create_password_reset_token, generate_recovery_codes

    monkeypatch.setattr(settings, "LOGIN_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "RECOVERY_BURST_LIMIT", 200)

    # 1. Reset token double-spend: exact 1x 200, 7x 400
    u_rst = create_user("race_rst", "RaceRst!2026", role="operator")
    rst = create_password_reset_token(u_rst["id"], "default")["reset_token"]
    b1 = threading.Barrier(8, timeout=15)
    def _do_rst(i):
        b1.wait()
        return app.test_client().post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": rst, "new_password": f"WinnerResetPass!2026_{i}"},
            environ_overrides={"REMOTE_ADDR": f"198.51.100.{i + 1}"},
        ).status_code
    with ThreadPoolExecutor(max_workers=8) as pool:
        res_rst = list(pool.map(_do_rst, range(8)))
    assert sorted(res_rst) == [200] + [400] * 7

    # 2. Recovery code double-spend: exact 1x 200, 7x 401
    u_rec = create_user("race_rec", "RaceRec!2026", role="operator")
    code = generate_recovery_codes(u_rec["id"], "default", "RaceRec!2026")[0]
    b2 = threading.Barrier(8, timeout=15)
    def _do_rec(i):
        b2.wait()
        return app.test_client().post(
            "/api/v1/auth/recover",
            json={"username": "race_rec", "recovery_code": code, "new_password": f"WinnerRecPass!2026_{i}"},
            environ_overrides={"REMOTE_ADDR": f"203.0.113.{i + 1}"},
        ).status_code
    with ThreadPoolExecutor(max_workers=8) as pool:
        res_rec = list(pool.map(_do_rec, range(8)))
    # Per-account lockout (max_attempts=5) may turn late losing threads into 429 after 401 failures.
    assert res_rec.count(200) == 1
    assert set(res_rec).issubset({200, 401, 429})
    assert all(code_status in (401, 429) for code_status in res_rec if code_status != 200)
    conn = get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM user_recovery_codes WHERE user_id = ? AND used_at IS NULL", (u_rec["id"],)).fetchone()[0] == 7
    finally:
        conn.close()

    # 3. Last active admin concurrent deactivation: DB layer guarantees exact 1 success + 1 ConflictError
    from app.core.auth import update_user
    from app.core.exceptions import ConflictError

    create_tenant("race_adm_db", "Race Admin DB", "Cloud")
    da1 = create_user("da1", "RaceDbAdmin1!2026", role="admin", tenant_id="race_adm_db")
    da2 = create_user("da2", "RaceDbAdmin2!2026", role="admin", tenant_id="race_adm_db")
    b3_db = threading.Barrier(2, timeout=15)
    def _db_deact(actor_id, target_id):
        b3_db.wait()
        try:
            update_user(target_id, "race_adm_db", actor_user_id=actor_id, is_active=False)
            return "ok"
        except ConflictError:
            return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        db_f1 = pool.submit(_db_deact, da1["id"], da2["id"])
        db_f2 = pool.submit(_db_deact, da2["id"], da1["id"])
        db_res = sorted([db_f1.result(), db_f2.result()])
    assert db_res == ["conflict", "ok"]

    # Mixed HTTP deactivate race: winner is 200, loser is 409 (or 401 if already deactivated before auth check)
    create_tenant("race_adm_t", "Race Admin Tenant", "Cloud")
    ra1 = create_user("ra1", "RaceAdmin1!2026", role="admin", tenant_id="race_adm_t")
    ra2 = create_user("ra2", "RaceAdmin2!2026", role="admin", tenant_id="race_adm_t")
    c_ra1, c_ra2 = app.test_client(), app.test_client()
    assert _login(c_ra1, "ra1", "RaceAdmin1!2026", tenant="race_adm_t").status_code == 200
    assert _login(c_ra2, "ra2", "RaceAdmin2!2026", tenant="race_adm_t").status_code == 200
    b3 = threading.Barrier(2, timeout=15)
    def _deact(client, target_id):
        b3.wait()
        return client.patch(f"/api/v1/users/{target_id}", json={"is_active": False}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_deact, c_ra1, ra2["id"])
        f2 = pool.submit(_deact, c_ra2, ra1["id"])
        res_adm = sorted([f1.result(), f2.result()])
    assert res_adm[0] == 200 and res_adm[1] in (401, 409)
    conn = get_connection()
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM users WHERE tenant_id = 'race_adm_t' AND role = 'admin' AND is_active = 1").fetchone()[0]
        assert cnt == 1
        cnt_db = conn.execute("SELECT COUNT(*) FROM users WHERE tenant_id = 'race_adm_db' AND role = 'admin' AND is_active = 1").fetchone()[0]
        assert cnt_db == 1
    finally:
        conn.close()

    # 4. Distributed lockout atomic increment across 12 distinct IPs
    create_user("race_lk", "RaceLock!2026", role="operator")
    b4 = threading.Barrier(12, timeout=15)
    def _bad_login(i):
        b4.wait()
        return _login_ip(app.test_client(), "race_lk", "WrongRace!2026", f"192.0.2.{100 + i}").status_code
    with ThreadPoolExecutor(max_workers=12) as pool:
        _ = list(pool.map(_bad_login, range(12)))
    assert _login_ip(app.test_client(), "race_lk", "RaceLock!2026", "192.0.2.250").status_code == 429

    # 5. Password change vs reset-token confirm: never both 200
    u_r5 = create_user("race_pw", "RacePw!2026_init", role="operator")
    c_r5 = app.test_client()
    assert _login(c_r5, "race_pw", "RacePw!2026_init").status_code == 200
    rst5 = create_password_reset_token(u_r5["id"], "default")["reset_token"]
    b5 = threading.Barrier(2, timeout=15)
    def _r5_chg():
        b5.wait()
        return c_r5.post("/api/v1/account/password", json={"current_password": "RacePw!2026_init", "new_password": "RacePwChanged!2026"}).status_code
    def _r5_rst():
        b5.wait()
        return app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst5, "new_password": "RacePwReset!2026"}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        f5a = pool.submit(_r5_chg)
        f5b = pool.submit(_r5_rst)
        out5 = sorted([f5a.result(), f5b.result()])
    assert out5.count(200) == 1 and all(s in (200, 400, 401) for s in out5)

    # 6. Recovery-code regen vs recover: never >8 codes or mixed generations
    u_r6 = create_user("race_rg", "RaceRg!2026_init", role="operator")
    c_r6 = app.test_client()
    assert _login(c_r6, "race_rg", "RaceRg!2026_init").status_code == 200
    old_c6 = generate_recovery_codes(u_r6["id"], "default", "RaceRg!2026_init")[0]
    b6 = threading.Barrier(2, timeout=15)
    def _r6_regen():
        b6.wait()
        return c_r6.post("/api/v1/account/recovery-codes", json={"current_password": "RaceRg!2026_init"}).status_code
    def _r6_use():
        b6.wait()
        return app.test_client().post("/api/v1/auth/recover", json={"username": "race_rg", "recovery_code": old_c6, "new_password": "RaceRgNew!2026"}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        f6a = pool.submit(_r6_regen)
        f6b = pool.submit(_r6_use)
        out6 = [f6a.result(), f6b.result()]
    assert all(s in (200, 401) for s in out6) and 200 in out6
    conn = get_connection()
    try:
        unused6 = conn.execute("SELECT COUNT(*) FROM user_recovery_codes WHERE user_id = ? AND used_at IS NULL", (u_r6["id"],)).fetchone()[0]
        assert unused6 in (7, 8)
    finally:
        conn.close()

    # 7. Concurrent reset-token issuance: at most 1 unused row
    u_r7 = create_user("race_iss", "RaceIss!2026", role="operator")
    b7 = threading.Barrier(4, timeout=15)
    def _issue(_):
        b7.wait()
        return create_password_reset_token(u_r7["id"], "default")["reset_token"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        toks = list(pool.map(_issue, range(4)))
    conn = get_connection()
    try:
        unused7 = conn.execute("SELECT COUNT(*) FROM password_reset_tokens WHERE user_id = ? AND used_at IS NULL", (u_r7["id"],)).fetchone()[0]
        assert unused7 == 1 and len(set(toks)) == 4
    finally:
        conn.close()

    # 8. Concurrent duplicate email create: exact 1x 201, 3x 409 (fresh FlaskClient per thread)
    adm8 = create_user("race_adm8", "RaceAdm8!2026", role="admin")
    assert adm8["role"] == "admin"
    c_adm8 = app.test_client()
    assert _login(c_adm8, "race_adm8", "RaceAdm8!2026").status_code == 200
    adm8_cookie = c_adm8.get_cookie("auth_session").value
    b8 = threading.Barrier(4, timeout=15)
    def _mk_email(i):
        c_t = app.test_client()
        c_t.set_cookie("auth_session", adm8_cookie)
        b8.wait()
        em = "RaceDup@example.com" if i % 2 == 0 else "racedup@EXAMPLE.COM"
        return c_t.post("/api/v1/users", json={"username": f"dupu_{i}", "password": f"DupUserPass!2026_{i}", "role": "viewer", "email": em}).status_code
    with ThreadPoolExecutor(max_workers=4) as pool:
        res8 = sorted(pool.map(_mk_email, range(4)))
    assert res8 == [201, 409, 409, 409]

    # 9. Deactivation vs confirm: log in first so session revocation is non-vacuous
    u_r9 = create_user("race_d9", "RaceD9!2026", role="operator")
    c_r9_live = app.test_client()
    assert _login(c_r9_live, "race_d9", "RaceD9!2026").status_code == 200
    rst9 = create_password_reset_token(u_r9["id"], "default")["reset_token"]
    b9 = threading.Barrier(2, timeout=15)
    def _d9_off():
        c_t = app.test_client()
        c_t.set_cookie("auth_session", adm8_cookie)
        b9.wait()
        return c_t.patch(f"/api/v1/users/{u_r9['id']}", json={"is_active": False}).status_code
    def _d9_rst():
        b9.wait()
        return app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst9, "new_password": "RaceD9New!2026"}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        f9a = pool.submit(_d9_off)
        f9b = pool.submit(_d9_rst)
        out9 = [f9a.result(), f9b.result()]
    assert out9[0] == 200 and out9[1] in (200, 400)
    conn = get_connection()
    try:
        sess9 = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (u_r9["id"],)).fetchone()[0]
        unused9 = conn.execute("SELECT COUNT(*) FROM password_reset_tokens WHERE user_id = ? AND used_at IS NULL", (u_r9["id"],)).fetchone()[0]
        active9 = conn.execute("SELECT is_active FROM users WHERE id = ?", (u_r9["id"],)).fetchone()[0]
        assert active9 == 0 and sess9 == 0 and unused9 == 0
    finally:
        conn.close()


def test_auth_rollback_and_redis_outage(monkeypatch):
    from app.core import auth as auth_mod
    from app.core.auth import create_password_reset_token, generate_recovery_codes

    u = create_user("fi_user", "FiInitialPass!2026", role="operator")
    codes = generate_recovery_codes(u["id"], "default", "FiInitialPass!2026")
    rst = create_password_reset_token(u["id"], "default")["reset_token"]
    c = app.test_client()
    assert _login(c, "fi_user", "FiInitialPass!2026").status_code == 200

    # Fault inside recovery-code replacement rolls back DELETE so all 8 prior codes survive
    with patch.object(auth_mod, "new_id", side_effect=RuntimeError("boom-mid-insert")):
        with pytest.raises(RuntimeError, match="boom-mid-insert"):
            generate_recovery_codes(u["id"], "default", "FiInitialPass!2026")
    conn = get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM user_recovery_codes WHERE user_id = ? AND used_at IS NULL", (u["id"],)).fetchone()[0] == 8
    finally:
        conn.close()

    # Fault during session revocation inside password change rolls back password update
    with patch.object(auth_mod, "_revoke_sessions_in_tx", side_effect=RuntimeError("boom-mid-revoke")):
        res_fi1 = c.post("/api/v1/account/password", json={"current_password": "FiInitialPass!2026", "new_password": "FiShouldRollback!2026"})
        assert res_fi1.status_code == 500
    assert _login(app.test_client(), "fi_user", "FiInitialPass!2026").status_code == 200
    assert _login(app.test_client(), "fi_user", "FiShouldRollback!2026").status_code == 401

    # Fault during session revocation inside reset confirm keeps token unused & old password valid
    with patch.object(auth_mod, "_revoke_sessions_in_tx", side_effect=RuntimeError("boom-mid-confirm")):
        res_fi3 = app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst, "new_password": "FiConfirmRollback!2026"})
        assert res_fi3.status_code == 500
    assert app.test_client().post("/api/v1/auth/password-reset/confirm", json={"token": rst, "new_password": "FiConfirmWorks!2026"}).status_code == 200

    # Recovery code from earlier remains usable until explicitly consumed
    assert app.test_client().post(
        "/api/v1/auth/recover",
        json={"username": "fi_user", "recovery_code": codes[0], "new_password": "FiRecoverWorks!2026"},
        environ_overrides={"REMOTE_ADDR": "198.51.100.222"},
    ).status_code == 200

    # Redis outage fails closed (HTTP 503 via PersistenceError), never bypassing lockout
    from redis.exceptions import RedisError

    with patch("app.core.security.is_redis_enabled", return_value=True), \
         patch("app.core.security.get_redis_client", side_effect=RedisError("redis down")):
        res_r503 = _login_ip(app.test_client(), "fi_user", "FiRecoverWorks!2026", "198.51.100.223")
        assert res_r503.status_code == 503
        res_rec503 = app.test_client().post(
            "/api/v1/auth/recover",
            json={"username": "fi_user", "recovery_code": codes[1], "new_password": "FiRecoverDown!2026"},
            environ_overrides={"REMOTE_ADDR": "198.51.100.224"},
        )
        assert res_rec503.status_code == 503


def test_account_lifecycle_schema():
    from pathlib import Path

    mig_path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "004_account_lifecycle.py"
    assert mig_path.is_file()
    src = mig_path.read_text(encoding="utf-8")
    assert 'revision = "004_account_lifecycle"' in src
    assert 'down_revision = "003_m2m_and_a2a"' in src
    assert "autocommit_block()" in src
    assert "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_users_tenant_email" in src
    assert "DROP INDEX CONCURRENTLY IF EXISTS {index_name}" in src
    assert '"idx_users_tenant_email", drop_first=True' in src
    assert "indisvalid" in src
    assert "SET lock_timeout" in src and "RESET lock_timeout" in src
    assert "password_reset_tokens" in src
    assert "user_recovery_codes" in src
    assert "DROP TABLE IF EXISTS user_recovery_codes" in src
    assert "DROP TABLE IF EXISTS password_reset_tokens" in src

    # Verify SessionStore no longer exposes broken duplicated lockout helpers
    assert not hasattr(session_store, "is_account_locked")
    assert not hasattr(session_store, "clear_account_lockout")

    # Verify stale session created before password_changed_at is rejected even if session row still exists
    u_st = create_user("stale_sess_u", "StalePass!2026", role="operator")
    stale_tok = session_store.create_session("stale_sess_u", user_id=u_st["id"], tenant_id="default", role="operator")
    conn = get_connection()
    try:
        with conn:
            conn.execute("UPDATE users SET password_changed_at = '2099-01-01T00:00:00Z' WHERE id = ?", (u_st["id"],))
    finally:
        conn.close()
    c_stale = app.test_client()
    c_stale.set_cookie("auth_session", stale_tok)
    assert c_stale.get("/api/history").status_code == 401

    # Verify current_password verification endpoints lock out repeated wrong guesses
    u_pwrl = create_user("pw_rl_u", "PwRateLimit!2026", role="operator")
    c_pwrl = app.test_client()
    assert _login(c_pwrl, "pw_rl_u", "PwRateLimit!2026").status_code == 200
    for _ in range(settings.LOGIN_MAX_ATTEMPTS):
        assert c_pwrl.post("/api/v1/account/recovery-codes", json={"current_password": "WrongPassword!99"}).status_code == 401
    assert c_pwrl.post("/api/v1/account/recovery-codes", json={"current_password": "PwRateLimit!2026"}).status_code == 429
    assert c_pwrl.post("/api/v1/account/password", json={"current_password": "PwRateLimit!2026", "new_password": "NewPwRateLimit!2026"}).status_code == 429
    # Unlocking with user_id clears pw_key so the user is not stranded on 429
    login_rate_limiter.clear_account_lockout("default", "pw_rl_u", user_id=u_pwrl["id"])
    assert c_pwrl.post("/api/v1/account/recovery-codes", json={"current_password": "PwRateLimit!2026"}).status_code == 200

    # Direct SQL parity check: multiple NULL emails succeed; duplicate case-insensitive email fails
    conn = get_connection()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"password_reset_tokens", "user_recovery_codes"}.issubset(tables)
        u_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        assert {"email", "password_changed_at"}.issubset(u_cols)
        idx_names = {r[1] for r in conn.execute("PRAGMA index_list(password_reset_tokens)").fetchall()} | {
            r[1] for r in conn.execute("PRAGMA index_list(user_recovery_codes)").fetchall()
        } | {r[1] for r in conn.execute("PRAGMA index_list(login_failures)").fetchall()}
        assert {"idx_pwd_reset_tenant", "idx_pwd_reset_user", "idx_recovery_codes_tenant", "idx_recovery_codes_user", "idx_login_failures_attempted_at"}.issubset(idx_names)
        with conn:
            conn.execute("INSERT INTO users (id, tenant_id, username, email, password_hash, role) VALUES ('sq1', 'default', 'sq_u1', NULL, 'h', 'viewer')")
            conn.execute("INSERT INTO users (id, tenant_id, username, email, password_hash, role) VALUES ('sq2', 'default', 'sq_u2', NULL, 'h', 'viewer')")
            conn.execute("INSERT INTO users (id, tenant_id, username, email, password_hash, role) VALUES ('sq3', 'default', 'sq_u3', 'Dup@Ex.com', 'h', 'viewer')")
        with pytest.raises(sqlite3.IntegrityError):
            with conn:
                conn.execute("INSERT INTO users (id, tenant_id, username, email, password_hash, role) VALUES ('sq4', 'default', 'sq_u4', 'dup@ex.com', 'h', 'viewer')")
    finally:
        conn.close()
