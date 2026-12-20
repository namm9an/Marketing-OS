"""Runtime grounding verifier, citation extraction, fence stripping, and escalation tests."""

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
