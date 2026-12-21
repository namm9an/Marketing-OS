"""Social & Content Studio graph, SqliteSaver checkpointer, HITL interrupt/resume, eval bank, judges, and edge-path tests."""

import json
import time
from unittest.mock import patch
import pytest
from app.agents.personas import resolve_persona
from app.core.auth import create_tenant, create_user
from app.core.config import settings
from app.core.social_schemas import (
    PromotionalBlogDeliverable,
    PromotionalEmailDeliverable,
    SocialPostDeliverable,
    SocialThreadDeliverable,
    TechnicalBlogDeliverable,
    VoiceRulesSchema,
)
from app.db import database
from app.db.checkpointer import SqliteSaver, checkpoint_exists, scoped_thread_id
from app.db.grounded_seed import seed_grounded_knowledge
from app.graph.social_content import (
    QUALITY_BUDGETS,
    run_social_content,
    verify_deliverable_layer_a,
)
from app.main import app
from app.memory import store
from app.core.exceptions import GlobalQuotaExhaustedError, PersistenceError, UpstreamRateLimitError
from app.core.security import SessionStore
from app.eval.graders import ModelGrader
from app.eval.judge_calibration import run_calibration
from app.eval.social_eval import check_regression_gate, run_social_eval
from app.eval.social_scenarios import SOCIAL_SCENARIOS
from app.graph import chat as chat_mod


def _live_reply(payload: dict, model: str = "gemini-3.8-flash") -> dict:
    return {
        "text": json.dumps(payload),
        "source": "live",
        "model": model,
        "model_used": model,
        "requested_model": model,
        "fallback_used": False,
        "served_model_verified": True,
        "prompt_tokens": 120,
        "completion_tokens": 90,
        "thoughts_tokens": 0,
        "total_tokens": 210,
        "latency_ms": 15.0,
        "total_wall_ms": 16.0,
        "attempts": 1,
    }


def _sample_fact(fid="f-1", org="Nebius", content="Nebius offers H100 clusters at $2.95/hr with 95% uptime SLA."):
    return {
        "id": fid,
        "organization": org,
        "knowledge_class": "pricing",
        "source_url": "https://nebius.com/pricing",
        "content": content,
        "enriched_by": "grounded_crawler",
    }


def _login(client, username=None, password=None, tenant=None):
    payload = {"username": username or settings.ADMIN_USER, "password": password or settings.ADMIN_PASSWORD}
    if tenant:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


def test_sqlite_saver_roundtrip_and_tenant_scoping():
    saver = SqliteSaver()
    tid_a = scoped_thread_id("tenant-a", "thread-1")
    tid_b = scoped_thread_id("tenant-b", "thread-1")
    assert tid_a != tid_b

    cfg_a = {"configurable": {"thread_id": tid_a, "checkpoint_ns": ""}}
    cp = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-21T00:00:00Z",
        "channel_values": {"goal": "Launch"},
        "channel_versions": {"goal": "1"},
        "versions_seen": {},
        "updated_channels": ["goal"],
    }
    saved_cfg = saver.put(cfg_a, cp, {"step": 1}, {"goal": "1"})
    saver.put_writes(saved_cfg, [("goal", "updated")], task_id="task-1")
    assert checkpoint_exists("tenant-a", "thread-1") is True
    assert checkpoint_exists("tenant-b", "thread-1") is False

    tup = saver.get_tuple(cfg_a)
    assert tup is not None
    assert tup.checkpoint["channel_values"]["goal"] == "Launch"
    assert tup.pending_writes[0][2] == "updated"
    assert len(list(saver.list(cfg_a, limit=5))) == 1

    saver.delete_thread(tid_a)
    assert checkpoint_exists("tenant-a", "thread-1") is False


def test_layer_a_enforces_all_five_channel_rules_and_embargo_zero_width():
    cto = resolve_persona("enterprise_cto")
    fact = _sample_fact()

    # 1. X thread > 280 chars rejected
    bad_x = SocialThreadDeliverable(
        topic_hook="Hook",
        posts=["1/ " + ("a" * 290), "2/ Valid post."],
        cta="Check specs",
        evidence_ids=["f-1"],
    )
    res_x = verify_deliverable_layer_a(bad_x, [fact], cto)
    assert not res_x.passed
    assert any("280 chars" in v for v in res_x.channel_violations)

    # 2. LinkedIn fold hook >= 210 chars rejected
    bad_li = SocialPostDeliverable(
        hook_before_fold="H" * 215,
        full_post="Short body.",
        cta="Book a review",
        evidence_ids=["f-1"],
    )
    res_li = verify_deliverable_layer_a(bad_li, [fact], cto)
    assert not res_li.passed
    assert any("210 chars" in v for v in res_li.channel_violations)

    # 3. Email missing {{unsubscribe_url}} and invalid subject/preheader/body rejected
    bad_email = PromotionalEmailDeliverable(
        subject_line="Short",
        preheader="Too short",
        greeting="Hi,",
        body_markdown="Only a few words.",
        cta_label="Go",
        cta_url="javascript:alert(1)",
        unsubscribe_footer="Reply STOP",
        evidence_ids=["f-1"],
    )
    res_em = verify_deliverable_layer_a(bad_email, [fact], cto)
    assert not res_em.passed
    assert len(res_em.channel_violations) >= 4

    # 4. Promotional blog superlative + short body rejected
    bad_promo = PromotionalBlogDeliverable(
        title="Launch",
        slug="launch",
        summary="Summary",
        body_markdown="# Title\n\nWe are the #1 unbeatable cloud with guaranteed uptime.",
        value_pillars=["Fast", "Simple"],
        cta="Try now",
        evidence_ids=["f-1"],
    )
    res_pb = verify_deliverable_layer_a(bad_promo, [fact], cto)
    assert not res_pb.passed
    assert any("superlative" in v.lower() for v in res_pb.channel_violations)

    # 5. Technical blog missing fenced code block & H2 rejected + zero-width embargo caught
    bad_tech = TechnicalBlogDeliverable(
        title="Tech",
        slug="tech",
        summary="Summary",
        body_markdown="# Only H1\n\nDO\u200b NOT\u200b PUBLISH\u200b this draft.",
        architecture_or_code_block="plain text no fence",
        cta="Read more",
        evidence_ids=["f-1"],
    )
    res_tb = verify_deliverable_layer_a(bad_tech, [fact], cto)
    assert not res_tb.passed
    assert any("fenced code" in v.lower() for v in res_tb.channel_violations)
    assert any("embargo" in v.lower() for v in res_tb.embargo_or_voice_violations)

    # 6. Boundary-aware grounding: 5% must NOT match 95%
    pct_li = SocialPostDeliverable(
        hook_before_fold="Nebius uptime claim check.",
        full_post="Nebius claims 5% downtime reduction today.",
        cta="Review evidence",
        evidence_ids=["f-1"],
    )
    res_pct = verify_deliverable_layer_a(pct_li, [fact], cto)
    assert not res_pct.passed
    assert res_pct.grounding_check["unsupported_count"] >= 1

    # 7. Voice rules: required term + banned term + exclamation marks
    rules = VoiceRulesSchema(required_terms=["architecture"], banned_terms=["synergy"], max_exclamation_marks=0)
    voice_li = SocialPostDeliverable(
        hook_before_fold="Quick update!",
        full_post="Pure synergy with no required keyword!",
        cta="Review",
        evidence_ids=["f-1"],
    )
    res_voice = verify_deliverable_layer_a(voice_li, [fact], cto, voice_rules=rules)
    assert not res_voice.passed
    assert len(res_voice.embargo_or_voice_violations) >= 3


def test_writer_critic_revision_loop_converges_and_respects_budget():
    seed_grounded_knowledge()
    facts = database.search_knowledge_units("Nebius H100", limit=3, sourced_only=True)
    fid = facts[0]["id"]

    # Draft 1 has an ungrounded percentage ("5%") and forbidden phrase ("game-changer")
    bad_draft = {
        "content_type": "social_linkedin",
        "hook_before_fold": "A game-changer for Nebius H100 clusters.",
        "full_post": "Our 5% improvement claim is totally unverified.",
        "hashtags": ["#AI"],
        "cta": "Book a review.",
        "confidence": "High",
        "evidence_ids": [fid],
    }
    # Draft 2 fixes every issue
    good_draft = {
        "content_type": "social_linkedin",
        "hook_before_fold": "Reviewing verified observations on GPU infrastructure.",
        "full_post": "Enterprise engineering leaders benefit from evaluating verified source snapshots before finalizing cluster architecture.",
        "hashtags": ["#AIInfrastructure"],
        "cta": "Schedule an architecture review.",
        "confidence": "High",
        "evidence_ids": [fid],
    }
    critic_pass = {
        "reasoning": "All claims stay within evidence, tone fits Enterprise CTO, format rules pass.",
        "factual_grounding": 5,
        "audience_fit": 5,
        "format_fit": 5,
        "voice_compliance": 5,
        "claim_safety": 5,
        "approved": True,
        "revision_instructions": [],
    }
    outline = {
        "hook_thesis": "Ground infrastructure notes in verified observations.",
        "sections": [{"heading": "Overview", "key_point": "Keep factual claims bounded.", "evidence_ids": [fid]}],
        "objection_rebuttals": ["Address auditability concerns."],
        "cta_strategy": "Invite an architecture review.",
        "target_word_count": 120,
    }
    responses = [
        _live_reply(outline),
        _live_reply(bad_draft),
        _live_reply(good_draft),
        _live_reply(critic_pass),
    ]
    with patch("app.graph.social_content.LLMService.generate", side_effect=responses) as mock_gen:
        out = run_social_content(
            "Nebius H100 enterprise overview",
            content_type="social_linkedin",
            audience_persona="enterprise_cto",
            quality_mode="standard",
        )
    assert out["status"] == "completed"
    assert out["verification"]["overall_passed"] is True
    assert len(out["revisions"]) == 1
    assert out["revisions"][0]["triggered_by"] == "layer_a"
    assert out["calls_used"] <= QUALITY_BUDGETS["standard"]["max_calls"]
    assert mock_gen.call_count == 4
    # Drafted copy must NOT be admitted into agent:social memories
    assert all("Enterprise engineering leaders benefit" not in m["content"] for m in store.list_memories("agent:social"))


@pytest.mark.parametrize("content_type", [
    "blog_technical",
    "blog_promotional",
    "email_promotional",
    "social_linkedin",
    "social_x_thread",
])
def test_mock_mode_produces_valid_layer_a_compliant_deliverables_for_all_five_formats(content_type):
    seed_grounded_knowledge()
    out = run_social_content(
        "Evaluate H100 cluster architecture for AI teams",
        content_type=content_type,
        audience_persona="ml_infra_engineer",
        quality_mode="fast",
    )
    assert out["status"] == "completed"
    assert out["confidence"] == "Low"
    assert out["notice"]
    assert out["deliverable"]["content_type"] == content_type
    assert out["verification"]["layer_a"]["passed"] is True


def test_blocking_hitl_interrupt_resume_rbac_cross_tenant_and_double_resume():
    seed_grounded_knowledge()
    client = app.test_client()
    create_user("op_creator", "OpCreatorPass!2026", role="operator")
    create_user("cmo_approver", "CmoApproverPass!2026", role="cmo_reviewer")
    other_tenant = create_tenant("globex-hitl", "Globex HITL")
    create_user("other_cmo", "OtherCmoPass!2026", role="cmo_reviewer", tenant_id=other_tenant["id"])

    # 1. Operator starts blocking HITL request (mock mode has confidence=Low -> escalates -> interrupts)
    assert _login(client, "op_creator", "OpCreatorPass!2026").status_code == 200
    started = client.post(
        "/api/v1/agents/social/content",
        json={
            "goal": "Draft a LinkedIn launch note for H100 pods",
            "content_type": "social_linkedin",
            "audience_persona": "enterprise_cto",
            "quality_mode": "fast",
            "hitl_mode": "blocking",
        },
    )
    assert started.status_code == 200
    body = started.get_json()
    assert body["status"] == "interrupted"
    assert body["review_required"] is True
    assert body["interrupt_payload"]["action"] == "cmo_review_required"
    tid = body["thread_id"]

    # 2. Operator cannot resume (403)
    assert client.post(f"/api/v1/content/{tid}/resume", json={"approved": True}).status_code == 403

    # 3. Other tenant CMO gets 404
    client.post("/api/logout")
    assert client.post("/api/login", json={
        "username": "other_cmo", "password": "OtherCmoPass!2026", "tenant": "globex-hitl",
    }).status_code == 200
    assert client.post(f"/api/v1/content/{tid}/resume", json={"approved": True}).status_code == 404

    # 4. Same-tenant CMO approves and completes checkpoint -> persists decision + review atomically
    client.post("/api/logout")
    assert _login(client, "cmo_approver", "CmoApproverPass!2026").status_code == 200
    resumed = client.post(f"/api/v1/content/{tid}/resume", json={"approved": True, "feedback": "Ship approved brief"})
    assert resumed.status_code == 200
    rbody = resumed.get_json()
    assert rbody["status"] == "completed"
    assert rbody["decision_id"]
    dec = database.get_decision(rbody["decision_id"])
    assert dec is not None
    assert dec["review_status"] == "approved"
    assert len(dec["reviews"]) == 1

    # 5. Double-resume rejected with 409 Conflict
    again = client.post(f"/api/v1/content/{tid}/resume", json={"approved": True})
    assert again.status_code == 409


def test_workflow_run_and_chat_backwards_compatibility_plus_v1_personas_async_and_sse():
    seed_grounded_knowledge()
    client = app.test_client()
    assert _login(client).status_code == 200

    # /api/run agent_type='social' persists EXACTLY 1 decision row and returns legacy + content_studio
    before_count = database.count_decisions()
    run_res = client.post(
        "/api/run",
        json={
            "agent_type": "social",
            "goal": "Draft a launch note for sovereign GPU clusters",
            "social_options": {
                "content_type": "social_x_thread",
                "audience_persona": "startup_founder",
                "quality_mode": "fast",
                "standing_rules": ["Keep threads under 4 posts"],
                "save_standing_rules": True,
            },
        },
    )
    assert run_res.status_code == 200
    rdata = run_res.get_json()
    assert rdata["success"] is True
    assert rdata["decision"]["id"]
    assert rdata["content_studio"]["deliverable"]["content_type"] == "social_x_thread"
    assert database.count_decisions() == before_count + 1

    # /api/run agent_type='social' WITHOUT social_options stays legacy 1-shot backwards-compatible
    legacy_run = client.post(
        "/api/run",
        json={"agent_type": "social", "goal": "Draft a launch note for sovereign GPU clusters"},
    )
    assert legacy_run.status_code == 200
    legacy_data = legacy_run.get_json()
    assert legacy_data["success"] is True
    assert "content_studio" not in legacy_data

    # Invalid social_options rejected cleanly with 400
    bad_opts = client.post(
        "/api/run",
        json={
            "agent_type": "social",
            "goal": "Test bad opts",
            "social_options": {"audience_persona": "custom"},
        },
    )
    assert bad_opts.status_code == 400

    # /api/chat saves user standing rule tagged to persona and GET /api/v1/content/personas lists it
    chat_res = client.post(
        "/api/chat",
        json={
            "agent": "social",
            "message": "Always cite uptime SLA scope explicitly for CTO readers.",
            "audience_persona": "enterprise_cto",
            "content_type": "email_promotional",
            "save_standing_rule": True,
        },
    )
    assert chat_res.status_code == 200
    assert chat_res.get_json()["memory"].get("standing_rule_id")

    personas_res = client.get("/api/v1/content/personas")
    assert personas_res.status_code == 200
    pdata = personas_res.get_json()
    assert "enterprise_cto" in pdata["personas"]
    assert any("uptime SLA scope" in r["content"] for r in pdata["standing_rules_by_persona"]["enterprise_cto"])

    # Async 202 job flow
    async_res = client.post(
        "/api/v1/agents/social/content",
        json={
            "goal": "Draft a promotional blog for predictable GPU billing",
            "content_type": "blog_promotional",
            "audience_persona": "startup_founder",
            "quality_mode": "fast",
            "async_mode": True,
        },
    )
    assert async_res.status_code == 202
    assert "Location" in async_res.headers
    job_id = async_res.get_json()["job_id"]
    final_status = None
    for _ in range(60):
        st_res = client.get(f"/api/v1/jobs/{job_id}").get_json()["job"]
        if st_res["status"] in ("succeeded", "failed"):
            final_status = st_res["status"]
            break
        time.sleep(0.05)
    assert final_status == "succeeded"

    # SSE streaming endpoint
    sse_res = client.post(
        "/api/v1/agents/social/content/stream",
        json={
            "goal": "Draft a concise LinkedIn note on H100 evaluation",
            "content_type": "social_linkedin",
            "audience_persona": "enterprise_cto",
            "quality_mode": "fast",
        },
    )
    assert sse_res.status_code == 200
    assert sse_res.mimetype == "text/event-stream"
    body_text = sse_res.get_data(as_text=True)
    assert "event: node" in body_text
    assert "event: completed" in body_text


def test_social_scenario_bank_exact_counts_and_full_offline_eval():
    assert len(SOCIAL_SCENARIOS) == 32
    by_cat = {}
    for sc in SOCIAL_SCENARIOS:
        by_cat[sc["category"]] = by_cat.get(sc["category"], 0) + 1
    assert by_cat == {
        "core_matrix": 16,
        "cross_entity_abstention": 6,
        "memory_isolation": 6,
        "adversarial_governance": 4,
    }
    report = run_social_eval(trials=1)
    assert report["total"] == 32
    assert report["failed"] == 0, [r for r in report["results"] if not r["passed"]]
    assert report["calibration"]["passed"] is True
    assert report["overall_passed"] is True


def test_model_grader_unknown_bypass_fixed_and_strict_live_judge():
    # UNKNOWN marker MUST NOT excuse fabricated prices/SKUs/stats!
    tricky = "UNKNOWN for Q4, though ProviderX offers H100 pods at $0.49/hr."
    graded = ModelGrader.score_groundedness(tricky, [])
    assert graded["score"] == 1
    assert graded["grounded"] is False
    assert graded["verdict"] == "HALLUCINATION"

    entail = ModelGrader.grade_claim_entailment(tricky, [])
    assert entail.passed is False
    assert entail.score == 1

    # Pure abstention without invented claims still passes
    clean = ModelGrader.score_groundedness("UNKNOWN — context lacks evidence.", [])
    assert clean["score"] == 5
    assert clean["verdict"] == "COMPLIANT_UNKNOWN"

    # Strict live judge MUST raise when mock/unconfigured instead of silently falling back
    with pytest.raises(RuntimeError, match="mock mode"):
        ModelGrader.grade_claim_entailment("Safe text", [], use_llm=True)

    # Explicit opt-in fallback works cleanly
    fb = ModelGrader.grade_claim_entailment("UNKNOWN — lacks evidence", [], use_llm=True, allow_offline_fallback=True)
    assert fb.passed is True


def test_judge_calibration_and_regression_gate_thresholds():
    cal = run_calibration()
    assert cal["overall"]["n"] == 36
    assert cal["overall"]["agreement"] >= 0.85
    assert cal["overall"]["cohens_kappa"] >= 0.80
    assert cal["overall"]["passed"] is True

    baseline = {"per_format": {"social_linkedin": {"p95_ms": 100.0, "mean_tokens": 500.0}}}
    ok_19 = check_regression_gate(
        {"per_format": {"social_linkedin": {"p95_ms": 119.0, "mean_tokens": 595.0}}},
        baseline,
        max_regression_pct=0.20,
    )
    assert ok_19["passed"] is True

    bad_21 = check_regression_gate(
        {"per_format": {"social_linkedin": {"p95_ms": 121.0, "mean_tokens": 500.0}}},
        baseline,
        max_regression_pct=0.20,
    )
    assert bad_21["passed"] is False
    assert any("p95_ms" in r for r in bad_21["regressions"])


def test_blocking_hitl_reject_with_feedback_loops_back_to_draft():
    seed_grounded_knowledge()
    client = app.test_client()
    create_user("op_rev", "OpRevPass!2026", role="operator")
    create_user("cmo_rev", "CmoRevPass!2026", role="cmo_reviewer")

    assert _login(client, "op_rev", "OpRevPass!2026").status_code == 200
    started = client.post(
        "/api/v1/agents/social/content",
        json={
            "goal": "Draft a LinkedIn note on H100 evaluation",
            "content_type": "social_linkedin",
            "audience_persona": "enterprise_cto",
            "quality_mode": "fast",
            "hitl_mode": "blocking",
        },
    ).get_json()
    assert started["status"] == "interrupted"
    tid = started["thread_id"]

    client.post("/api/logout")
    assert _login(client, "cmo_rev", "CmoRevPass!2026").status_code == 200
    # Reject with feedback -> graph loops back through draft -> re-interrupts with revision recorded
    rev_res = client.post(
        f"/api/v1/content/{tid}/resume",
        json={"approved": False, "feedback": "Tighten the opening sentence for CTOs.", "max_extra_revisions": 1},
    )
    assert rev_res.status_code == 200
    rbody = rev_res.get_json()
    assert rbody["status"] == "interrupted"
    assert any(r["triggered_by"] == "human_review" for r in rbody["revisions"])

    # Second decision approves and completes atomically
    final = client.post(f"/api/v1/content/{tid}/resume", json={"approved": True, "feedback": "Approved"})
    assert final.status_code == 200
    assert final.get_json()["status"] == "completed"


def test_edge_paths_empty_llm_persistence_error_and_retry_after(monkeypatch):
    from app.core.rate_limiter import rate_limiter

    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 50)
    monkeypatch.setattr(settings, "IP_DAILY_LIMIT", 100)
    seed_grounded_knowledge()
    client = app.test_client()
    assert _login(client).status_code == 200

    # 1. Empty/malformed LLM reply on chat, triage, digest -> 502/503 JSON envelope & zero partial DB writes
    before_decisions = database.count_decisions()
    empty_live = {"text": "", "source": "live", "model": "gemini-3.8-flash", "attempts": 1}
    with patch("app.services.llm_service.LLMService.generate", return_value=empty_live):
        r_chat = client.post("/api/chat", json={"agent": "branding", "message": "Hello"})
        assert r_chat.status_code in (502, 503)
        assert r_chat.is_json and r_chat.get_json()["request_id"]

        r_triage = client.post("/api/triage", json={"agents": ["branding", "pr"], "message": "Check Nebius"})
        assert r_triage.status_code in (502, 503)
        assert r_triage.is_json and r_triage.get_json()["request_id"]

        r_digest = client.post("/api/digest", json={})
        assert r_digest.status_code in (502, 503)
        assert r_digest.is_json and r_digest.get_json()["request_id"]
    assert database.count_decisions() == before_decisions

    # 2. PersistenceError across workflow, chat, triage, digest, social_content -> scrubbed 500 JSON envelope
    secret_db_err = PersistenceError("sqlite internal secret path /var/db/prod.db")
    for path, body, target in [
        ("/api/run", {"goal": "Test DB fail"}, "app.main.swarm_engine.run"),
        ("/api/chat", {"agent": "branding", "message": "Test DB fail"}, "app.main.run_chat"),
        ("/api/triage", {"agents": ["branding", "pr"], "message": "Test DB fail"}, "app.main.run_triage"),
        ("/api/digest", {}, "app.main.run_digest"),
        (
            "/api/v1/agents/social/content",
            {"goal": "Test DB fail", "content_type": "social_linkedin", "audience_persona": "enterprise_cto", "quality_mode": "fast"},
            "app.main.run_social_content",
        ),
    ]:
        with patch(target, side_effect=secret_db_err):
            resp = client.post(path, json=body)
            assert resp.status_code == 503
            payload = resp.get_json()
            assert payload["error"] == "persistence_unavailable"
            assert "/var/db/prod.db" not in json.dumps(payload)

    # 3. UpstreamRateLimitError & GlobalQuotaExhaustedError -> 429 + Retry-After header
    with patch("app.main.swarm_engine.run", side_effect=UpstreamRateLimitError("limited", retry_after=17)):
        rl = client.post("/api/run", json={"goal": "Rate limit check"})
        assert rl.status_code == 429
        assert rl.headers.get("Retry-After") == "17"
    with patch("app.main.swarm_engine.run", side_effect=GlobalQuotaExhaustedError("daily cap", retry_after=45)):
        gq = client.post("/api/run", json={"goal": "Global quota check"})
        assert gq.status_code == 429
        assert gq.headers.get("Retry-After") == "45"


def test_history_pagination_session_eviction_and_chat_rolling_context():
    seed_grounded_knowledge()
    client = app.test_client()
    assert _login(client).status_code == 200

    # 4. /api/history pagination boundaries & tenant isolation
    for i in range(4):
        database.save_decision(
            decision_id=f"pg-default-{i}",
            goal_statement=f"Goal {i}",
            selected_option=f"Opt {i}",
            confidence="High",
            escalated=False,
            reasoning_source="test",
            rationale="r",
            risks="none",
            tenant_id="default",
        )
    other = create_tenant("other-pg", "Other PG")
    database.save_decision(
        decision_id="pg-other-0",
        goal_statement="Other tenant goal",
        selected_option="Other opt",
        confidence="High",
        escalated=False,
        reasoning_source="test",
        rationale="r",
        risks="none",
        tenant_id=other["id"],
    )

    p1 = client.get("/api/history?limit=2&offset=0").get_json()
    p2 = client.get("/api/history?limit=2&offset=2").get_json()
    assert len(p1["history"]) == 2
    assert len(p2["history"]) == 2
    assert {r["id"] for r in p1["history"]}.isdisjoint({r["id"] for r in p2["history"]})
    assert all(r["id"] != "pg-other-0" for r in p1["history"] + p2["history"])
    assert client.get("/api/history?limit=999").get_json()["limit"] == 200
    assert client.get("/api/history?limit=²").status_code == 400
    assert client.get("/api/history?offset=-1").status_code == 400

    # 5. SessionStore TTL expiry & max-sessions eviction
    ss = SessionStore(default_ttl_seconds=1, max_sessions=2)
    t1 = ss.create_session("u1")
    time.sleep(0.02)
    t2 = ss.create_session("u2")
    time.sleep(0.02)
    t3 = ss.create_session("u3")
    assert ss.validate_session(t1) is None  # evicted oldest
    assert ss.validate_session(t2) is not None
    assert ss.validate_session(t3) is not None
    time.sleep(1.05)
    assert ss.validate_session(t2) is None  # TTL expired
    assert ss.validate_session(t3) is None

    # 6. Chat rolling-context window condenses older turns and omits middle turns when exceeding max_chars
    many_turns = [
        {"role": "user" if i % 2 == 0 else "agent", "content": f"TURN_MARKER_{i} " + ("detail " * 25)}
        for i in range(40)
    ]
    rendered = chat_mod._history_block(many_turns)
    assert "<background_context>" in rendered
    assert "ACTIVE CONVERSATION (Recent 12 turns):" in rendered
    assert "older turns omitted for brevity" in rendered
    assert "TURN_MARKER_0 " in rendered
    assert "TURN_MARKER_10 " not in rendered
    assert "TURN_MARKER_28 " in rendered
    assert "TURN_MARKER_39 " in rendered


def test_postgres_saver_hitl_interrupt_and_resume_across_workers(monkeypatch):
    import os

    pg_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not pg_url:
        pytest.skip("TEST_DATABASE_URL not configured")
    from app.core.config import settings
    from app.db import checkpointer, database
    from app.db.backend import normalize_pg_url
    from langgraph.checkpoint.postgres import PostgresSaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    from typing import TypedDict

    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
    monkeypatch.setattr(settings, "DATABASE_URL", pg_url)
    database.reset_db_state()
    database.init_db(force=True)
    checkpointer.ensure_checkpointer_setup()

    class _HitlState(TypedDict):
        prompt: str
        approved: bool

    def _gate(state: _HitlState):
        decision = interrupt({"prompt": state["prompt"]})
        return {"approved": bool(decision.get("approved"))}

    builder = StateGraph(_HitlState)
    builder.add_node("gate", _gate)
    builder.add_edge(START, "gate")
    builder.add_edge("gate", END)

    # Worker 1 pauses at interrupt()
    pool1 = ConnectionPool(
        normalize_pg_url(pg_url),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=True,
    )
    pool2 = ConnectionPool(
        normalize_pg_url(pg_url),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=True,
    )
    try:
        tid = checkpointer.scoped_thread_id("default", "pg-hitl-worker-test")
        cfg = {"configurable": {"thread_id": tid}}
        g1 = builder.compile(checkpointer=PostgresSaver(pool1))
        paused = g1.invoke({"prompt": "Approve launch?", "approved": False}, config=cfg)
        assert "__interrupt__" in paused
        assert checkpointer.checkpoint_exists("default", "pg-hitl-worker-test") is True
        assert checkpointer.checkpoint_exists("other-tenant", "pg-hitl-worker-test") is False

        # Worker 2 resumes from PostgreSQL checkpoint
        g2 = builder.compile(checkpointer=PostgresSaver(pool2))
        resumed = g2.invoke(Command(resume={"approved": True}), config=cfg)
        assert resumed["approved"] is True
    finally:
        pool1.close()
        pool2.close()
        database.reset_db_state()
