"""Audience persona profiles, social deliverable schemas, standing voice rules, verified_internal isolation, and brief pack tests."""

from contextlib import contextmanager
import sqlite3
import pytest
from pydantic import TypeAdapter, ValidationError
from app.agents.personas import PERSONA_PROFILES, render_persona_directive, resolve_persona
from app.core.auth import reset_tenant_context, set_tenant_context
from app.core.config import settings
from app.core.grounding import is_grounded_source
from app.core.social_schemas import (
    AudiencePersonaProfile,
    ContentStudioRequestSchema,
    DeliverableUnion,
    PromotionalBlogDeliverable,
    PromotionalEmailDeliverable,
    SocialPostDeliverable,
    SocialThreadDeliverable,
    TechnicalBlogDeliverable,
)
from app.db import database
from app.eval.graders import CodeGrader
from app.graph.brief_pack import build_cross_agent_brief_pack
from app.memory import store


@contextmanager
def _tenant_scope(tenant_id: str, tenant_name: str):
    tok = set_tenant_context(tenant_id=tenant_id, tenant_name=tenant_name, role="admin")
    try:
        yield
    finally:
        reset_tenant_context(tok)


def test_discriminated_deliverable_union_and_request_contracts():
    adapter = TypeAdapter(DeliverableUnion)
    payloads = [
        {
            "content_type": "blog_technical",
            "title": "Deploying H100 Clusters",
            "slug": "deploying-h100-clusters",
            "summary": "Deterministic cluster setup guide.",
            "body_markdown": "# Title\n\n## Section 1\nBody\n\n## Section 2\nMore",
            "architecture_or_code_block": "```bash\nnvidia-smi\n```",
            "cta": "Run the benchmark suite.",
            "evidence_ids": ["f1"],
        },
        {
            "content_type": "blog_promotional",
            "title": "Cut Training Latency",
            "slug": "cut-training-latency",
            "summary": "Predictable compute for AI teams.",
            "body_markdown": "# Title\n\n## Value\nDetails",
            "value_pillars": ["Predictable hourly billing", "Dedicated InfiniBand fabric"],
            "cta": "Book a capacity check.",
        },
        {
            "content_type": "email_promotional",
            "subject_line": "Dedicated H100 clusters ready this week",
            "preheader": "Transparent per-hour billing and SOC 2 controls for Q2",
            "greeting": "Hi Team,",
            "body_markdown": "Brief body grounded in verified facts.",
            "cta_label": "Review specs",
            "cta_url": "https://example.com/clusters",
            "unsubscribe_footer": "Manage preferences: {{unsubscribe_url}}",
        },
        {
            "content_type": "social_linkedin",
            "hook_before_fold": "Dedicated H100 clusters without noisy neighbors.",
            "full_post": "Full LinkedIn post body.",
            "hashtags": ["#AIInfra"],
            "cta": "Read the architecture note.",
        },
        {
            "content_type": "social_x_thread",
            "topic_hook": "How deterministic GPU clusters eliminate tail latency:",
            "posts": ["1/ Start with dedicated NVLink nodes.", "2/ Pin your image digest before scale-out."],
            "cta": "Full benchmark notes linked below.",
        },
    ]
    expected_types = (
        TechnicalBlogDeliverable,
        PromotionalBlogDeliverable,
        PromotionalEmailDeliverable,
        SocialPostDeliverable,
        SocialThreadDeliverable,
    )
    for raw, cls in zip(payloads, expected_types):
        parsed = adapter.validate_python(raw)
        assert isinstance(parsed, cls)

    # Strict request rejects unknown fields and custom persona without custom_persona profile
    with pytest.raises(ValidationError):
        ContentStudioRequestSchema(goal="Launch note", audience_persona="custom")
    with pytest.raises(ValidationError):
        ContentStudioRequestSchema(goal="Launch note", unknown_typo_field=True)

    req = ContentStudioRequestSchema(
        goal="Launch note",
        audience_persona="custom",
        custom_persona=AudiencePersonaProfile(
            persona_id="custom",
            label="Security Auditor",
            tone="Strict, factual",
            vocabulary_register="SOC 2, audit log",
            cta_style="Share compliance dossier",
        ),
    )
    assert req.audience_persona == "custom"


def test_persona_engine_profiles_and_directives():
    expected_ids = {
        "enterprise_cto",
        "ml_infra_engineer",
        "startup_founder",
        "dev_community",
        "procurement_buyer",
        "sovereign_govt_buyer",
    }
    assert set(PERSONA_PROFILES.keys()) == expected_ids
    cto = resolve_persona("enterprise_cto")
    eng = resolve_persona("ml_infra_engineer")
    assert cto.tone != eng.tone
    rendered = render_persona_directive(cto, standing_rules=["Never mention competitors in subject lines"])
    assert "Enterprise CTO" in rendered
    assert "Never mention competitors in subject lines" in rendered

    with pytest.raises(ValueError, match="Unknown audience persona"):
        resolve_persona("nonexistent_persona")


def test_standing_rules_metadata_json_migration_and_role_guard(tmp_path, monkeypatch):
    # Simulate an existing DB with memories table lacking metadata_json before init_db()
    legacy_db = tmp_path / "legacy_mem.db"
    monkeypatch.setattr(settings, "DB_PATH", legacy_db)
    database.reset_db_state()
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            """CREATE TABLE memories (
                id TEXT PRIMARY KEY,
                namespace TEXT NOT NULL,
                tier TEXT NOT NULL DEFAULT 'episodic',
                content TEXT NOT NULL,
                provenance TEXT NOT NULL DEFAULT '',
                confidence TEXT NOT NULL DEFAULT 'medium',
                source_turn_id TEXT,
                hit_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                last_used_at TEXT
            )"""
        )
    database.init_db(force=True)

    # Hard guard: agent role cannot write standing voice rules
    with pytest.raises(ValueError, match="role == 'user'"):
        store.add_standing_rule("social", "Always say guarantee", role="agent")

    secret_rule = "Never print key=" + "AQ." + "Ab8RN6L_ruleSecret12345"
    r_specific = store.add_standing_rule(
        "social",
        "Lead with architecture SLAs and cost transparency.",
        persona_id="enterprise_cto",
        content_type="blog_technical",
        role="user",
    )
    r_persona = store.add_standing_rule(
        "social",
        "Avoid exclamation marks in executive emails.",
        persona_id="enterprise_cto",
        role="user",
    )
    store.add_standing_rule(
        "social",
        "Use direct CLI examples.",
        persona_id="ml_infra_engineer",
        role="user",
    )
    store.add_standing_rule(
        "social",
        secret_rule,
        role="user",
    )

    recalled = store.recall_persona_rules(
        "social",
        persona_id="enterprise_cto",
        content_type="blog_technical",
    )
    recalled_ids = [r["id"] for r in recalled]
    assert recalled_ids[0] == r_specific
    assert r_persona in recalled_ids
    assert all(r["metadata"].get("persona_id") != "ml_infra_engineer" for r in recalled)
    assert any("REDACTED" in r["content"] and "Ab8RN6L" not in r["content"] for r in recalled)


def test_verified_internal_grounding_tenant_isolation_and_competitor_exclusion():
    assert is_grounded_source("verified_internal", "https://internal.example.com/specs") is True
    assert is_grounded_source("verified_internal", "javascript:alert(1)") is False

    with _tenant_scope(tenant_id="acme", tenant_name="Acme Cloud"):
        database.save_knowledge_unit(
            "vi-acme-1",
            "verified_internal",
            "High",
            "Acme Cloud operates 8x H100 pods at $2.20/hr in Mumbai with SOC 2 Type II.",
            organization="Acme Cloud",
            source_url="https://docs.acme.internal/pricing",
            enriched_by="verified_internal",
        )
        acme_hits = database.search_knowledge_units("Mumbai SOC 2", sourced_only=True)
        assert any(row["id"] == "vi-acme-1" for row in acme_hits)
        # Strictly excluded from get_competitor_facts even across other org filters
        comp_facts = database.get_competitor_facts(target_org="RivalCo")
        assert all(row["id"] != "vi-acme-1" for row in comp_facts)

    # Another tenant must NEVER retrieve acme's verified_internal rows
    with _tenant_scope(tenant_id="globex", tenant_name="Globex Cloud"):
        globex_hits = database.search_knowledge_units("Mumbai SOC 2", sourced_only=True)
        assert all(row["id"] != "vi-acme-1" for row in globex_hits)


def test_brief_pack_enforces_zero_private_memory_leakage():
    # Plant private secrets in non-social agent namespaces
    store.add_memory("agent:branding", "PRIVATE_BRANDING_SECRET never share with social", tier="semantic")
    store.add_memory("agent:pr", "PRIVATE_PR_EMBARGO_SECRET confidential draft", tier="semantic")
    store.add_memory("agent:product_marketing", "PRIVATE_PMM_INTERNAL_SECRET unreleased SKU", tier="semantic")
    # Joint triage note shared with social IS readable
    store.add_memory("triage:branding+social", "Shared launch theme: verifiable sovereign latency", tier="semantic")

    # Approved vs unreviewed decisions
    database.save_decision(
        decision_id="dec-approved",
        goal_statement="Launch verifiable H100 compute messaging",
        selected_option="Lead with sovereign latency and SOC 2 evidence",
        confidence="High",
        escalated=False,
        reasoning_source="langgraph:branding:test",
        rationale="Enterprise buyers verify compliance first.",
        risks="None",
        created_by="operator1",
    )
    database.review_decision("dec-approved", status="approved", reviewed_by="cmo1", reason="Ratified")

    database.save_decision(
        decision_id="dec-unreviewed",
        goal_statement="Launch unreviewed draft claim",
        selected_option="UNREVIEWED_SECRET_DRAFT",
        confidence="Low",
        escalated=True,
        reasoning_source="langgraph:branding:test",
        rationale="Pending review",
        risks="High",
        created_by="operator1",
    )

    facts = database.search_knowledge_units("H100 enterprise", limit=5, sourced_only=True)
    pack, telemetries = build_cross_agent_brief_pack(
        "Write a technical launch post for H100 clusters",
        facts,
        lenses=("branding", "product_marketing", "pr"),
        use_llm_lenses=False,
    )
    assert pack.private_memory_accessed is False
    assert telemetries == []
    dumped = pack.model_dump()
    assert any(d["id"] == "dec-approved" for d in dumped["ratified_decisions"])
    assert all(d["id"] != "dec-unreviewed" for d in dumped["ratified_decisions"])
    assert any("verifiable sovereign latency" in n["content"] for n in dumped["joint_triage_notes"])
    assert len(dumped["specialist_lenses"]) == 3

    blob = str(dumped)
    assert "PRIVATE_BRANDING_SECRET" not in blob
    assert "PRIVATE_PR_EMBARGO_SECRET" not in blob
    assert "PRIVATE_PMM_INTERNAL_SECRET" not in blob
    CodeGrader.assert_zero_namespace_leakage(
        dumped,
        ["agent:branding", "agent:pr", "agent:product_marketing", "agent:events"],
    )
