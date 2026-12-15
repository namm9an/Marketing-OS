"""
Unit tests for Phase 3 · Milestone M3.2 (Items 042–048):
- 042: Single-line code fence stripping & exact extra_context bullet counting.
- 043: Digest starter:<sha256> IDs, round-robin >40 balancing, [id: ...] in _facts_block,
       single get_competitor_facts() query per run_digest().
- 044: Triage multi-turn history loading & single shared corpus retrieval per turn.
- 045: Scoped memory recall wired into SwarmWorkflowEngine.run() (/api/run).
- 046: store.search_memories() stopword/empty non-inflation, word-boundary matching,
       and BEGIN IMMEDIATE write safety.
- 047: gate.classify() rejects '?' questions with correction keywords, removes 200-row
       duplicate cap, and runs admit() + anchor_memory_conn() atomically.
- 048: app.core.grounding_verifier boundary-aware matching, expanded patterns,
       per-cited-fact verification, cross-entity attribution checks, and runtime escalation.
"""

import json
from unittest.mock import patch

import pytest

from app.agents.base import _strip_code_fence, run_agent
from app.core.grounding_verifier import verify_grounding
from app.core.primitives import new_id
from app.db.database import init_db, save_knowledge_unit
from app.graph import chat, digest, triage
from app.graph.workflow import swarm_engine
from app.memory import gate, graph, store


# --- Item 042: _strip_code_fence & extra_context count ------------------------------

def test_strip_code_fence_single_line_and_multiline_and_bare():
    assert _strip_code_fence('```{"a": 1}```') == '{"a": 1}'
    assert _strip_code_fence('```json {"a": 1}```') == '{"a": 1}'
    assert _strip_code_fence('```json{"a": 1}```') == '{"a": 1}'
    assert _strip_code_fence('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert _strip_code_fence('```\n{"a": 1}\n```') == '{"a": 1}'
    assert _strip_code_fence("```") == ""
    assert _strip_code_fence("not JSON") == "not JSON"


def test_extra_context_counts_exact_bullet_lines():
    ctx_1 = "- [id: starter:abc123] [Nebius / pricing] (URL: https://nebius.com): H100 $2.00/hr"
    ctx_3 = "\n".join(
        [
            "- [id: starter:1] [Nebius / pricing] (URL: https://nebius.com): H100 $2.00/hr",
            "- [id: starter:2] [RunPod / pricing] (URL: https://runpod.io): H100 $1.99/hr",
            "- [id: starter:3] [Crusoe Cloud / hardware] (URL: https://crusoe.ai): B200 fleet",
        ]
    )
    out_1 = run_agent("branding", "Position against Nebius", extra_context=ctx_1)
    out_3 = run_agent("branding", "Position against Nebius", extra_context=ctx_3)
    assert out_1["facts_retrieved"] == 1
    assert out_3["facts_retrieved"] == 3


# --- Item 043: Digest IDs, balancing, and single query ------------------------------

def test_starter_colon_ids_survive_extra_context_citation_check():
    ctx = "- [id: starter:deadbeef0123] [Nebius / pricing] (URL: https://nebius.com): H100 $2.00/hr"
    live_body = json.dumps(
        {
            "selected_option": "Nebius Counter",
            "statement": "Nebius lists H100 at $2.00/hr.",
            "rationale": "Grounded directly in starter pricing fact.",
            "risks": "Spot pricing volatility.",
            "confidence": "High",
            "evidence_ids": ["starter:deadbeef0123"],
        }
    )
    with patch(
        "app.agents.base.LLMService.generate",
        return_value={"text": live_body, "source": "live", "model": "gemini-3.8-flash"},
    ):
        out = run_agent("branding", "Counter Nebius", extra_context=ctx)
    assert out["evidence_ids"] == ["starter:deadbeef0123"]
    assert out["invalid_evidence_ids_count"] == 0
    assert out["unsupported_claims_count"] == 0


def test_digest_balance_facts_round_robin_and_includes_ids():
    facts = [
        {
            "id": f"starter:alpha_{i}",
            "organization": "AlphaCloud",
            "knowledge_class": "pricing",
            "source_url": "https://alpha.example",
            "content": f"AlphaCloud fact {i}",
        }
        for i in range(45)
    ] + [
        {
            "id": f"starter:zeta_{i}",
            "organization": "ZetaCloud",
            "knowledge_class": "pricing",
            "source_url": "https://zeta.example",
            "content": f"ZetaCloud fact {i}",
        }
        for i in range(5)
    ]
    balanced = digest._balance_facts(facts, limit=40)
    assert len(balanced) == 40
    orgs = {f["organization"] for f in balanced}
    assert orgs == {"AlphaCloud", "ZetaCloud"}
    assert sum(1 for f in balanced if f["organization"] == "ZetaCloud") == 5

    block = digest._facts_block(facts, limit=40)
    assert "[id: starter:alpha_0]" in block
    assert "[id: starter:zeta_0]" in block


def test_run_digest_queries_competitor_facts_once():
    init_db()
    save_knowledge_unit(
        id_str="starter:digest_once_1",
        k_class="pricing",
        confidence="high",
        content="Nebius lists H100 at $2.00/hr.",
        organization="Nebius",
        source_url="https://nebius.com/pricing",
        enriched_by="grounded_crawler",
    )
    real_fn = digest.get_competitor_facts
    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        return real_fn(*args, **kwargs)

    with patch("app.graph.digest.get_competitor_facts", side_effect=counting_get):
        out = digest.run_digest()
    assert out["success"] is True
    assert len(calls) == 1


# --- Item 044: Triage multi-turn history & single shared corpus retrieval -----------

def test_triage_loads_prior_history_and_queries_corpus_once():
    init_db()
    save_knowledge_unit(
        id_str="starter:triage_h100",
        k_class="pricing",
        confidence="high",
        content="Nebius lists H100 at $2.00/hr.",
        organization="Nebius",
        source_url="https://nebius.com/prices",
        enriched_by="grounded_crawler",
    )
    first = triage.run_triage(["branding", "pr"], "Initial positioning on Nebius H100")

    captured_prompts = []
    real_search = triage.search_knowledge_units
    search_calls = []

    def count_search(*args, **kwargs):
        search_calls.append(1)
        return real_search(*args, **kwargs)

    def fake_gen(*args, **kwargs):
        captured_prompts.append(kwargs.get("user_prompt", ""))
        if kwargs.get("response_schema") is not None:
            return {
                "text": json.dumps(
                    {
                        "answer": "Branding and PR align on enterprise reliability.",
                        "agreements": ["Focus on reliability"],
                        "tensions": [],
                        "recommended_action": "Publish brief",
                    }
                ),
                "source": "live",
                "model": "gemini-3.8-flash",
            }
        return {
            "text": "Lead with enterprise reliability.",
            "source": "live",
            "model": "gemini-3.8-flash",
        }

    with (
        patch("app.graph.triage.search_knowledge_units", side_effect=count_search),
        patch("app.graph.chat.search_knowledge_units", side_effect=AssertionError("workers must not re-query corpus")),
        patch("app.graph.triage.LLMService.generate", side_effect=fake_gen),
    ):
        second = triage.run_triage(
            ["branding", "pr"],
            "Follow-up on Nebius H100",
            thread_id=first["thread_id"],
        )

    assert second["success"] is True
    assert len(search_calls) == 1
    assert len(captured_prompts) == 3  # 2 views + 1 merge
    for prompt in captured_prompts:
        assert "Initial positioning on Nebius H100" in prompt


# --- Item 045: Scoped memory recall in SwarmWorkflowEngine.run() --------------------

def test_workflow_run_recalls_own_scoped_memories_only():
    init_db()
    chat.run_chat("branding", "always lead our Nebius positioning with sovereign reliability")

    seen_prompts = {}

    def capture_gen(agent_label):
        def _fake(*args, **kwargs):
            seen_prompts[agent_label] = kwargs.get("user_prompt", "")
            return {
                "text": json.dumps(
                    {
                        "selected_option": "Sovereign Positioning",
                        "statement": "Lead with sovereign reliability.",
                        "rationale": "Aligned with CMO standing guidance.",
                        "risks": "Standard market risk.",
                        "confidence": "High",
                        "evidence_ids": [],
                    }
                ),
                "source": "live",
                "model": "gemini-3.8-flash",
            }
        return _fake

    with patch("app.agents.base.LLMService.generate", side_effect=capture_gen("branding")):
        swarm_engine.run("How should we position against Nebius?", agent_type="branding")
    with patch("app.agents.base.LLMService.generate", side_effect=capture_gen("pr")):
        swarm_engine.run("How should we position against Nebius?", agent_type="pr")

    assert "sovereign reliability" in seen_prompts["branding"]
    assert "sovereign reliability" not in seen_prompts["pr"]


# --- Item 046: store.search_memories() stopword & word-boundary fixes ---------------

def test_search_memories_stopword_and_empty_queries_do_not_inflate_hits():
    init_db()
    ns = store.agent_ns("branding")
    mem_id = store.add_memory(ns, "Keep Nebius positioning sovereign and calm", tier="episodic")

    for _ in range(4):
        store.search_memories([ns], "the and of to is")
        store.search_memories([ns], "")

    row = next(m for m in store.list_memories(ns) if m["id"] == mem_id)
    assert row["hit_count"] == 0
    assert row["tier"] == "episodic"


def test_search_memories_uses_word_boundaries():
    init_db()
    ns = store.agent_ns("product_marketing")
    m_program = store.add_memory(ns, "Partner program incentives for enterprise buyers")
    m_ram = store.add_memory(ns, "Highlight 80GB RAM capacity on H100 nodes")

    hits = store.search_memories([ns], "ram", limit=5)
    hit_ids = [h["id"] for h in hits]
    assert m_ram in hit_ids
    assert m_program not in hit_ids


# --- Item 047: gate.classify questions, >200 cap removal, atomic rollback -----------

def test_gate_rejects_questions_with_correction_words():
    init_db()
    ns = store.agent_ns("branding")
    for q in (
        "Should we never do a price war?",
        "Why did they stop offering H100?",
        "Can we avoid GPU discounting?",
    ):
        verdict = gate.admit(ns, "user", q)
        assert verdict["admitted"] is False
    assert store.list_memories(ns) == []


def test_gate_detects_duplicates_beyond_200_rows():
    init_db()
    ns = store.agent_ns("social")
    first = gate.admit(ns, "user", "always keep sovereign latency benchmarks crisp")
    assert first["admitted"] is True

    # Insert 205 unrelated memories so the original falls past row 200.
    for i in range(205):
        store.add_memory(ns, f"unrelated filler standing note number {i}")

    again = gate.admit(ns, "user", "always keep sovereign latency benchmarks crisp")
    assert again["admitted"] is True
    assert again["memory_id"] == first["memory_id"]
    assert again["tier"] == "semantic"


def test_gate_admit_rolls_back_atomically_if_anchoring_fails():
    init_db()
    ns = store.agent_ns("events")
    with patch("app.memory.gate.graph.anchor_memory_conn", side_effect=RuntimeError("anchor boom")):
        with pytest.raises(RuntimeError, match="anchor boom"):
            gate.admit(ns, "user", "never schedule a summit against Nebius H100 week")
    assert store.list_memories(ns) == []


# --- Item 048: grounding_verifier & runtime escalation ------------------------------

def test_grounding_verifier_boundary_matching_and_expanded_patterns():
    facts = [
        {
            "id": "f1",
            "organization": "Nebius",
            "content": "Nebius offers GB200 with 192GB HBM, 95% uptime SLA, $100/mo credit, L40S nodes, 12x throughput, SOC 2 Type II.",
            "source_url": "https://nebius.com/specs",
        }
    ]
    # False-substring traps MUST fail:
    assert not verify_grounding("Nebius offers 5% discount.", facts)["grounded"]
    assert not verify_grounding("Nebius charges $10 credit.", facts)["grounded"]
    assert not verify_grounding("Nebius runs B200 hardware.", facts)["grounded"]
    assert not verify_grounding("Nebius offers L4 instances.", facts)["grounded"]
    assert not verify_grounding("Nebius delivers 2x throughput.", facts)["grounded"]

    # Expanded patterns (memory_spec, compliance_cert, comparative_multiplier) caught when invented:
    res_mem = verify_grounding("Nebius includes 256GB HBM.", facts)
    assert not res_mem["grounded"] and any(c["kind"] == "memory_spec" for c in res_mem["unsupported"])

    res_cert = verify_grounding("Nebius holds HIPAA and ISO 27001 certification.", facts)
    assert not res_cert["grounded"] and any(c["kind"] == "compliance_cert" for c in res_cert["unsupported"])

    res_mult = verify_grounding("Nebius is 3x faster.", facts)
    assert not res_mult["grounded"] and any(
        c["kind"] == "comparative_multiplier" for c in res_mult["unsupported"]
    )

    # Exact matches pass:
    ok = verify_grounding(
        "Nebius lists GB200 with 192GB, 95% uptime, $100 credit, L40S, 12x throughput, and SOC 2 Type II.",
        facts,
    )
    assert ok["grounded"] is True


def test_grounding_verifier_cross_entity_and_per_cited_fact():
    facts = [
        {
            "id": "f_nebius",
            "organization": "Nebius",
            "content": "Nebius lists H100 at $2.00/hr.",
            "source_url": "https://nebius.com/prices",
        },
        {
            "id": "f_runpod",
            "organization": "RunPod",
            "content": "RunPod lists H100 at $1.99/hr.",
            "source_url": "https://runpod.io/prices",
        },
    ]
    # Cross-entity recombination: attaching RunPod's $1.99/hr to Nebius MUST fail.
    recomb = verify_grounding("Nebius lists H100 at $1.99/hr.", facts)
    assert not recomb["grounded"]
    assert any("Nebius" in c.get("reason", "") for c in recomb["unsupported"])

    # Per-cited-fact check: citing only f_nebius while stating $1.99/hr MUST fail.
    miscited = verify_grounding("H100 is listed at $1.99/hr.", facts, cited_ids=["f_nebius"])
    assert not miscited["grounded"]

    # Correctly attributed & cited passes.
    good = verify_grounding("Nebius lists H100 at $2.00/hr.", facts, cited_ids=["f_nebius"])
    assert good["grounded"] is True


def test_runtime_escalation_on_unsupported_claims_and_stripped_citations():
    init_db()
    save_knowledge_unit(
        id_str="starter:live_ground_1",
        k_class="pricing",
        confidence="high",
        content="Nebius lists H100 at $2.00/hr for zenith987 clusters.",
        organization="Nebius",
        source_url="https://nebius.com/pricing",
        enriched_by="grounded_crawler",
    )

    # 1. Workflow escalates on unsupported claim in live output
    bad_claim_json = json.dumps(
        {
            "selected_option": "Counter Nebius",
            "statement": "Nebius charges $0.99/hr for H100.",
            "rationale": "Based on observed pricing.",
            "risks": "Normal competition.",
            "confidence": "High",
            "evidence_ids": ["starter:live_ground_1"],
        }
    )
    with patch(
        "app.agents.base.LLMService.generate",
        return_value={"text": bad_claim_json, "source": "live", "model": "gemini-3.8-flash"},
    ):
        wf_out = swarm_engine.run("zenith987", agent_type="branding")
    assert wf_out["decision"]["invalid_evidence_ids_count"] == 0
    assert wf_out["decision"]["escalated"] is True
    assert "Unverified factual claims" in wf_out["decision"]["escalation_reason"]
    assert wf_out["decision"]["unsupported_claims_count"] >= 1

    # 2. Workflow escalates on stripped invalid citation IDs even if prose is vacuous
    bad_cite_json = json.dumps(
        {
            "selected_option": "Counter Nebius",
            "statement": "Lead with sovereign enterprise reliability.",
            "rationale": "Strong positioning angle.",
            "risks": "Normal competition.",
            "confidence": "High",
            "evidence_ids": ["fabricated_id_999"],
        }
    )
    with patch(
        "app.agents.base.LLMService.generate",
        return_value={"text": bad_cite_json, "source": "live", "model": "gemini-3.8-flash"},
    ):
        wf_cite = swarm_engine.run("Nebius H100 pricing strategy", agent_type="branding")
    assert wf_cite["decision"]["escalated"] is True
    assert "Invalid evidence citations stripped" in wf_cite["decision"]["escalation_reason"]

    # 3. Chat escalates on live unsupported claim
    with patch(
        "app.graph.chat.LLMService.generate",
        return_value={
            "text": "Nebius offers H100 at $0.49/hr with HIPAA certification.",
            "source": "live",
            "model": "gemini-3.8-flash",
        },
    ):
        chat_out = chat.run_chat("branding", "What is Nebius charging for H100?")
    assert chat_out["escalated"] is True
    assert "Unverified factual claims" in chat_out["escalation_reason"]

    # 4. Triage escalates on live unsupported claim in merged output
    def fake_triage_gen(*args, **kwargs):
        if kwargs.get("response_schema") is not None:
            return {
                "text": json.dumps(
                    {
                        "answer": "Nebius charges $0.49/hr for H100.",
                        "agreements": ["Verify pricing"],
                        "tensions": [],
                        "recommended_action": "Publish response",
                    }
                ),
                "source": "live",
                "model": "gemini-3.8-flash",
            }
        return {"text": "Monitor Nebius pricing.", "source": "live", "model": "gemini-3.8-flash"}

    with patch("app.graph.triage.LLMService.generate", side_effect=fake_triage_gen):
        triage_out = triage.run_triage(["branding", "pr"], "What is Nebius charging for H100?")
    assert triage_out["escalated"] is True
    assert "Unverified factual claims" in triage_out["escalation_reason"]
