"""Unit & integration tests for Phase 2 Milestone M2.2 (Items 022-025):
tenants/users salted password hashing & RBAC, maker-checker separation,
tenant_id table & memory/graph namespace isolation, and dynamic TARGET_ORGANIZATION.
"""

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


def _login(client, username, password, tenant=None):
    payload = {"username": username, "password": password}
    if tenant is not None:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


# --- Item 022: Tenants, Users, Salted Hashing & RBAC ----------------------------------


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


# --- Item 023: Maker-Checker Separation & PersistenceError ----------------------------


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


# --- Item 024: Multi-Tenant Table, Memory & Graph Isolation ---------------------------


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


# --- Item 025: Zero Import-Time TARGET_ORGANIZATION / TARGET_INDUSTRY Freeze ----------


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

