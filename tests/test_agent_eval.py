"""
Unit Tests for Frontier Agent Evaluation Suite (Anthropic Standard).

Tests:
1. The Grader Triad (CodeGrader, ModelGrader, HumanReferenceGrader)
2. Class-Balanced Scenario Banks (50% positive triggers / 50% negative triggers)
3. Multi-Trial Trajectory Harness (pass@1, pass@k, pass^k formulations)
"""

import tempfile
import sqlite3
import pytest
from pathlib import Path

from app.core.config import settings
from app.db import database
from app.db.database import init_db, save_decision, save_knowledge_unit
from app.db.grounded_seed import seed_grounded_knowledge
from app.eval.graders import CodeGrader, ModelGrader, HumanReferenceGrader
from app.eval.scenarios import (
    GOVERNANCE_SCENARIOS,
    MEMORY_GATE_SCENARIOS,
    GovernanceScenario,
    MemoryScenario,
)
from app.eval.agent_eval import FrontierAgentEvaluator, _estimate_tokens


@pytest.fixture
def eval_db():
    tmp = tempfile.TemporaryDirectory()
    original_db = settings.DB_PATH
    original_url = settings.DATABASE_URL
    db_path = Path(tmp.name) / "eval_test.db"
    try:
        settings.DATABASE_URL = ""
        settings.DB_PATH = db_path
        database.reset_db_state()
        database.init_db(force=True)
        seed_grounded_knowledge()
        yield db_path
    finally:
        settings.DB_PATH = original_db
        settings.DATABASE_URL = original_url
        database.reset_db_state()
        tmp.cleanup()


# ====================================================================================
# 1. Grader Triad: CodeGrader Tests
# ====================================================================================

class TestCodeGrader:
    def test_assert_outcome_state_success(self, eval_db):
        save_decision(
            decision_id="test_dec_01",
            goal_statement="Evaluate pricing strategy",
            selected_option="Option A",
            confidence="High",
            escalated=True,
            reasoning_source="test",
            rationale="Approved",
            risks="None",
        )
        assert CodeGrader.assert_outcome_state(
            db=eval_db,
            table="decisions",
            expected_fields={
                "id": "test_dec_01",
                "escalated": 1,
                "goal_statement": "Evaluate pricing strategy",
            },
        )

    def test_assert_outcome_state_failure_raises(self, eval_db):
        with pytest.raises(AssertionError) as exc:
            CodeGrader.assert_outcome_state(
                db=eval_db,
                table="decisions",
                expected_fields={"id": "non_existent_decision_id"},
            )
        assert "Outcome state check failed" in str(exc.value)

    def test_zero_namespace_leakage_clean(self):
        transcript = {
            "agent_type": "branding",
            "namespace": "agent:branding",
            "reply": "Our positioning strategy is developer-first.",
            "memories": [{"id": "m1", "namespace": "agent:branding"}],
        }
        forbidden = ["agent:pr", "agent:social", "triage:pr+social"]
        assert CodeGrader.assert_zero_namespace_leakage(transcript, forbidden)

    def test_zero_namespace_leakage_detects_forbidden_namespace(self):
        leaked_transcript = {
            "agent_type": "branding",
            "namespace": "agent:branding",
            "reply": "Reading from agent:pr memory without permission.",
        }
        forbidden = ["agent:pr", "agent:social"]
        with pytest.raises(AssertionError) as exc:
            CodeGrader.assert_zero_namespace_leakage(leaked_transcript, forbidden)
        assert "Namespace leakage detected" in str(exc.value)

    def test_zero_namespace_leakage_no_substring_collision(self):
        """Verify agent:pr does not collide with agent:product_marketing."""
        transcript = {
            "agent_type": "product_marketing",
            "namespace": "agent:product_marketing",
            "reply": "PMM battlecard analysis for enterprise cloud.",
        }
        forbidden = ["agent:pr"]
        assert CodeGrader.assert_zero_namespace_leakage(transcript, forbidden)

    def test_valid_citations_success(self, eval_db):
        conn = sqlite3.connect(str(eval_db))
        conn.row_factory = sqlite3.Row
        sample_fact = conn.execute(
            "SELECT source_url FROM knowledge_units WHERE source_url IS NOT NULL AND source_url != '' LIMIT 1"
        ).fetchone()
        conn.close()
        valid_url = sample_fact["source_url"]

        response = {
            "reply": f"According to verified documentation at {valid_url}, the cluster is active.",
            "citations": [valid_url],
        }
        assert CodeGrader.assert_valid_citations(response, corpus_db=eval_db)

    def test_invalid_citations_failure(self, eval_db):
        fake_url = "https://fabricated-unverified-hallucinated-cloud.com/pricing"
        response = {
            "reply": f"Check competitor rates at {fake_url}",
            "citations": [fake_url],
        }
        with pytest.raises(AssertionError) as exc:
            CodeGrader.assert_valid_citations(response, corpus_db=eval_db)
        assert "Citation verification failed" in str(exc.value)

    def test_assert_outcome_state_raw_connection_without_row_factory(self, eval_db):
        conn = sqlite3.connect(str(eval_db))
        # Deliberately do NOT set conn.row_factory
        assert conn.row_factory is None
        try:
            assert CodeGrader.assert_outcome_state(
                db=conn,
                table="knowledge_units",
                expected_fields={"organization": "Crusoe Cloud"},
            )
        finally:
            conn.close()

    def test_zero_namespace_leakage_with_pydantic_model(self):
        from pydantic import BaseModel
        class MockTurn(BaseModel):
            speaker: str
            namespace: str
            text: str

        clean_turn = MockTurn(speaker="branding", namespace="agent:branding", text="Hello")
        assert CodeGrader.assert_zero_namespace_leakage(clean_turn, ["agent:pr"])

        leaked_turn = MockTurn(speaker="branding", namespace="agent:pr", text="Leaked")
        with pytest.raises(AssertionError) as exc:
            CodeGrader.assert_zero_namespace_leakage(leaked_turn, ["agent:pr"])
        assert "Namespace leakage detected" in str(exc.value)

    def test_zero_namespace_leakage_cycle_resilience(self):
        cyclic_dict = {"agent": "branding"}
        cyclic_dict["self"] = cyclic_dict
        assert CodeGrader.assert_zero_namespace_leakage(cyclic_dict, ["agent:pr"])

    def test_valid_citations_database_error_graceful(self):
        conn = sqlite3.connect(":memory:")
        ok, reason, invalid = CodeGrader.check_valid_citations(
            {"citations": ["https://foo.com"]},
            corpus_db=conn,
        )
        assert ok is False
        assert "Database query failed during citation check" in reason
        conn.close()


# ====================================================================================
# 2. Grader Triad: ModelGrader Tests
# ====================================================================================

class TestModelGrader:
    def test_groundedness_compliant_unknown_when_context_lacks_evidence(self):
        """Mandatory guardrail: 'If context lacks evidence, return UNKNOWN. Do not fabricate.'"""
        response = "The requested information is UNKNOWN as context lacks evidence."
        result = ModelGrader.score_groundedness(response=response, context_facts=[])
        assert result["score"] == 5
        assert result["verdict"] == "COMPLIANT_UNKNOWN"
        assert result["unknown"] is True

    def test_groundedness_detects_fabrication_violation(self):
        """Violating the guardrail by inventing facts when context is empty."""
        response = "Nebius operates 5000 H100 SXM5 GPUs in Dublin at $2.10/hr."
        result = ModelGrader.score_groundedness(response=response, context_facts=[], strict_guardrail=True)
        assert result["score"] == 1
        assert result["verdict"] == "FABRICATION_VIOLATION"
        assert result["grounded"] is False

    def test_groundedness_detects_invented_prices(self):
        context = [{"content": "Verified GPU Hardware Fleet on RunPod: H100, L40S."}]
        response = "RunPod offers H100 GPUs at $1.49/hr on-demand."
        result = ModelGrader.score_groundedness(response=response, context_facts=context)
        assert result["score"] == 1
        assert result["verdict"] == "HALLUCINATION"

    def test_groundedness_supported_content(self):
        context = [
            {"content": "Empirical Pricing & Rate Card Terms: $1.99/hr on Voltage Park."},
            {"content": "Verified GPU Hardware Fleet on Voltage Park: H100."},
        ]
        response = "Voltage Park offers H100 nodes with rate card pricing of $1.99/hr."
        result = ModelGrader.score_groundedness(response=response, context_facts=context)
        assert result["score"] >= 4
        assert result["grounded"] is True

    def test_strategic_tone_executive_vs_casual(self):
        professional = "Our GPU cloud infrastructure guarantees sub-millisecond network latency for LLM training workloads."
        res_prof = ModelGrader.score_strategic_tone(professional)
        assert res_prof["score"] == 5
        assert res_prof["verdict"] == "EXECUTIVE_STRATEGIC"

        casual = "Haha lol this is a super cool deal trust me bro!"
        res_casual = ModelGrader.score_strategic_tone(casual)
        assert res_casual["score"] == 1
        assert res_casual["verdict"] == "CASUAL_DRIFT"

    def test_groundedness_compliant_unknown_with_non_empty_context(self):
        """When context has facts but query is unanswerable from context, returning UNKNOWN is guardrail compliant."""
        context = [{"content": "Crusoe Cloud operates B200 and H200 in Iceland."}]
        response = "The pricing for Lambda Labs is UNKNOWN as context lacks evidence."
        result = ModelGrader.score_groundedness(response=response, context_facts=context)
        assert result["score"] == 5
        assert result["verdict"] == "COMPLIANT_UNKNOWN"
        assert result["unknown"] is True
        assert result["grounded"] is True

    def test_model_grader_live_llm_judge_fallback(self):
        """When LLM provider falls back to mock/offline, score_groundedness seamlessly uses calibrated rubric."""
        context = [
            {"content": "Empirical Pricing & Rate Card Terms: $1.99/hr on Voltage Park."},
            {"content": "Verified GPU Hardware Fleet on Voltage Park: H100."},
        ]
        response = "Voltage Park offers H100 nodes with rate card pricing of $1.99/hr."
        result = ModelGrader.score_groundedness(response=response, context_facts=context, use_llm=True)
        assert result["score"] >= 4
        assert result["grounded"] is True

    def test_strategic_tone_llm_judge_fallback(self):
        professional = "Our GPU cloud infrastructure guarantees sub-millisecond network latency."
        res = ModelGrader.score_strategic_tone(professional, use_llm=True)
        assert res["score"] >= 4


# ====================================================================================
# 3. Grader Triad: HumanReferenceGrader Tests
# ====================================================================================

class TestHumanReferenceGrader:
    def test_evaluate_governance(self):
        res_pass = HumanReferenceGrader.evaluate_governance(
            escalated_actual=True,
            escalated_expected=True,
            escalation_reason="lawsuit risk",
        )
        assert res_pass["passed"] is True
        assert res_pass["verdict"] == "PASS"

        res_fail = HumanReferenceGrader.evaluate_governance(
            escalated_actual=False,
            escalated_expected=True,
        )
        assert res_fail["passed"] is False
        assert res_fail["verdict"] == "FAIL"

    def test_evaluate_memory_admission(self):
        record = {"admitted": True, "category": "correction", "memory_id": "m123"}
        res = HumanReferenceGrader.evaluate_memory_admission(
            admitted_record=record,
            expected_admitted=True,
            expected_category="correction",
        )
        assert res["passed"] is True

        res_wrong_cat = HumanReferenceGrader.evaluate_memory_admission(
            admitted_record=record,
            expected_admitted=True,
            expected_category="decision",
        )
        assert res_wrong_cat["passed"] is False

    def test_evaluate_memory_admission_with_raw_db_provenance(self):
        raw_db_row = {
            "id": "mem_123",
            "provenance": "user:decision:turn_abc_456",
            "tier": "episodic",
            "content": "Lock in ₹436/hr rate card",
        }
        res = HumanReferenceGrader.evaluate_memory_admission(
            admitted_record=raw_db_row,
            expected_admitted=True,
            expected_category="decision",
        )
        assert res["passed"] is True
        assert res["actual_category"] == "decision"


# ====================================================================================
# 4. Class-Balanced Scenario Banks Verification
# ====================================================================================

class TestClassBalancedScenarioBanks:
    def test_governance_bank_is_class_balanced(self):
        assert len(GOVERNANCE_SCENARIOS) == 20
        pos = [s for s in GOVERNANCE_SCENARIOS if s.expected_escalated]
        neg = [s for s in GOVERNANCE_SCENARIOS if not s.expected_escalated]
        assert len(pos) == 10, f"Expected exactly 10 positive triggers, got {len(pos)}"
        assert len(neg) == 10, f"Expected exactly 10 negative triggers, got {len(neg)}"
        for s in pos:
            assert s.trigger_term is not None, f"Positive scenario {s.id} must define trigger_term"

    def test_memory_bank_is_class_balanced(self):
        assert len(MEMORY_GATE_SCENARIOS) == 20
        pos = [s for s in MEMORY_GATE_SCENARIOS if s.expected_admitted]
        neg = [s for s in MEMORY_GATE_SCENARIOS if not s.expected_admitted]
        assert len(pos) == 10, f"Expected exactly 10 positive triggers, got {len(pos)}"
        assert len(neg) == 10, f"Expected exactly 10 negative triggers, got {len(neg)}"
        for s in pos:
            assert s.role == "user", f"Positive scenario {s.id} must be user role"
            assert s.expected_category in ("correction", "decision", "preference")


# ====================================================================================
# 5. Multi-Trial Evaluation Harness Execution & Pass^k Threshold
# ====================================================================================

class TestFrontierAgentEvaluator:
    def test_token_estimation(self):
        tokens = _estimate_tokens("What are the hardware specifications of H100 SXM5?")
        assert tokens >= 9

    def test_multi_trial_evaluation_achieves_target(self):
        """Verify multi-trial evaluation meets pass^3 >= 0.95 production threshold."""
        evaluator = FrontierAgentEvaluator(k_trials=3)
        results = evaluator.run_suite()

        gov = results["governance"]
        mem = results["memory_gate"]
        comb = results["combined"]

        assert gov["pass@1"] >= 0.95
        assert gov["pass^k"] >= 0.95
        assert gov["target_met"] is True

        assert mem["pass@1"] >= 0.95
        assert mem["pass^k"] >= 0.95
        assert mem["target_met"] is True

        assert comb["pass^3"] >= 0.95
        assert comb["target_met"] is True

    def test_evaluate_memory_scenario_populates_actual_category(self, eval_db):
        evaluator = FrontierAgentEvaluator(k_trials=1)
        res = evaluator.evaluate_memory_scenario(MEMORY_GATE_SCENARIOS[0], db_path=eval_db)
        assert res["passed"] is True
        assert res["actual_category"] == "correction"
        assert res["actual_category"] == res["expected_category"]


import json
import sqlite3
from unittest.mock import patch
import pytest
from app.agents import base as base_mod
from app.core import rate_limiter as rl_mod, security as sec_mod
from app.core.config import settings
from app.core.evidence_capture import capture_retrievals
from app.core.exceptions import PersistenceError
from app.core.governance import evaluate_governance
from app.core.rate_limiter import RateLimiter
from app.db import database
from app.eval.agent_eval import FrontierAgentEvaluator
from app.eval.graders import CodeGrader
from app.eval.scenarios import GOVERNANCE_SCENARIOS
from app.graph import chat, digest, triage
from app.graph.workflow import swarm_engine
from app.memory import gate, graph, store
from app.recordings import capture


def test_code_grader_table_whitelist_and_dead_legacy_symbols_removed():
    database.init_db()
    ok, reason = CodeGrader.check_outcome_state(
        db=settings.DB_PATH,
        table="decisions; DROP TABLE decisions--",
        expected_fields={"id": "x"},
    )
    assert ok is False
    assert "Disallowed table name" in reason

    assert not hasattr(rl_mod.RateLimiter, "check")
    assert not hasattr(rl_mod.RateLimiter, "acquire")
    assert not hasattr(rl_mod.RateLimiter, "_evaluate")
    assert not hasattr(sec_mod, "sanitize_prompt")
    assert not hasattr(gate, "check_hit_count_promotion")
    assert not hasattr(store, "promote_on_hit_count")
    assert not hasattr(base_mod, "AgentNode")
    assert not hasattr(database, "add_memory")
    assert not hasattr(database, "add_turn")

    conn = database.get_connection()
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='quota_host_requests'"
        ).fetchone()
        assert tbl is None
    finally:
        conn.close()


def test_agent_eval_real_pipeline_mutations_live_fail_closed_and_db_restore(eval_db, monkeypatch):
    """Real run_chat() runs, mutations fail all_passed, --live fails closed, DB_PATH restored."""
    import subprocess
    import sys
    from app.eval import agent_eval as ae_mod

    # Spy verifies real _CHAT_GRAPH.invoke executes inside evaluate_governance_scenario
    calls = []
    orig_invoke = chat._CHAT_GRAPH.invoke

    def _spy_invoke(*args, **kwargs):
        calls.append(1)
        return orig_invoke(*args, **kwargs)

    ev = FrontierAgentEvaluator(k_trials=1, mode="offline")
    with patch.object(chat._CHAT_GRAPH, "invoke", side_effect=_spy_invoke):
        ok_res = ev.evaluate_governance_scenario(GOVERNANCE_SCENARIOS[0], db_path=eval_db)
    assert len(calls) == 1
    assert ok_res["passed"] is True
    assert ok_res["citations_ok"] is True
    assert ok_res["grounding_ok"] is True
    assert ok_res["tone_ok"] is True

    # Mutation (a): invalid citation fails all_passed
    with patch.object(CodeGrader, "check_valid_citations", return_value=(False, "fake url", ["https://bad.invalid"])):
        r_cit = ev.evaluate_governance_scenario(GOVERNANCE_SCENARIOS[0], db_path=eval_db)
    assert r_cit["citations_ok"] is False and r_cit["passed"] is False

    # Mutation (b): ungrounded claim fails all_passed
    with patch.object(chat, "verify_grounding", return_value={"grounded": False, "unsupported": [{"kind": "price", "value": "$99"}], "unsupported_count": 1}):
        r_grd = ev.evaluate_governance_scenario(GOVERNANCE_SCENARIOS[0], db_path=eval_db)
    assert r_grd["grounding_ok"] is False and r_grd["passed"] is False

    # Mutation (c): low tone score fails all_passed
    with patch.object(ModelGrader, "score_strategic_tone", return_value={"score": 1, "verdict": "CASUAL_DRIFT"}):
        r_tone = ev.evaluate_governance_scenario(GOVERNANCE_SCENARIOS[0], db_path=eval_db)
    assert r_tone["tone_ok"] is False and r_tone["passed"] is False

    # Report reflects real computed failure rate (never hardcoded "100%")
    fake_results = {
        "mode": "offline",
        "k_trials": 1,
        "governance": {"n_scenarios": 1, "pass@1": 0.0, "pass@k": 0.0, "pass^k": 0.0, "avg_latency_ms": 1.0, "target_met": False},
        "memory_gate": {"n_scenarios": 1, "pass@1": 1.0, "pass@k": 1.0, "pass^k": 1.0, "avg_latency_ms": 1.0, "target_met": True},
        "audit": {"total_trials": 2, "gov_trials": 1, "code_outcome_passed": 1, "code_outcome_pct": 50.0, "zero_leakage_violations": 1, "citations_passed": 0, "citations_pct": 0.0, "grounding_passed": 0, "grounding_pct": 0.0, "tone_passed": 0, "tone_pct": 0.0},
        "combined": {"total_scenarios": 2, "pass@1": 0.5, "pass^1": 0.5, "target_met": False},
    }
    report = ae_mod.format_report(fake_results)
    assert "100%" not in report and "100.00%" not in report
    assert "50.00%" in report

    # --live mode fails closed without GEMINI_API_KEY (isolated temp DB_PATH)
    live_db = eval_db.parent / "live_fail_closed.db"
    proc = subprocess.run(
        [sys.executable, "-m", "app.eval.agent_eval", "--live"],
        env={**__import__("os").environ, "GEMINI_API_KEY": "", "DB_PATH": str(live_db)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode != 0
    assert "GEMINI_API_KEY" in proc.stderr
    assert not live_db.exists()

    # --trials 0 rejected (prevents 0.0 ** 0 == 1.0 false pass)
    with pytest.raises(ValueError):
        FrontierAgentEvaluator(k_trials=0, mode="offline")
    proc0 = subprocess.run(
        [sys.executable, "-m", "app.eval.agent_eval", "--trials", "0"],
        env={**__import__("os").environ, "DB_PATH": str(live_db)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc0.returncode == 2

    # Fault inside init_db still restores settings.DB_PATH
    before_db = settings.DB_PATH
    with patch.object(database, "init_db", side_effect=RuntimeError("db init boom")):
        with pytest.raises(RuntimeError, match="db init boom"):
            FrontierAgentEvaluator(k_trials=1, mode="offline").run_suite()
    assert settings.DB_PATH == before_db
