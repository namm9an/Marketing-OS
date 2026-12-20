"""Shared CMO governance gate, risk preservation, and atomic persistence tests."""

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


def test_chat_and_triage_leave_zero_orphans_on_llm_failure():
    database.init_db()
    with patch("app.graph.chat.LLMService.generate", side_effect=RuntimeError("LLM down")):
        with pytest.raises(RuntimeError, match="LLM down"):
            chat.run_chat("branding", "never frame pricing as a price war against Nebius")

    assert store.list_threads(store.agent_ns("branding")) == []
    assert store.list_memories(store.agent_ns("branding")) == []
    assert database.get_all_decisions() == []

    with patch("app.graph.triage.LLMService.generate", side_effect=RuntimeError("Triage LLM down")):
        with pytest.raises(RuntimeError, match="Triage LLM down"):
            triage.run_triage(["branding", "pr"], "never concede on price against Nebius")

    assert store.list_threads(store.triage_ns("branding", "pr")) == []
    assert store.list_memories(store.triage_ns("branding", "pr")) == []
    assert database.get_all_decisions() == []


def test_chat_and_triage_roll_back_atomically_on_db_commit_error():
    database.init_db()
    with patch("app.graph.chat.save_decision_conn", side_effect=sqlite3.OperationalError("disk full")):
        with pytest.raises(PersistenceError):
            chat.run_chat("branding", "never frame pricing as a price war against Nebius")

    assert store.list_threads(store.agent_ns("branding")) == []
    assert store.list_memories(store.agent_ns("branding")) == []
    assert database.get_all_decisions() == []

    with patch("app.graph.triage.save_decision_conn", side_effect=sqlite3.OperationalError("disk full")):
        with pytest.raises(PersistenceError):
            triage.run_triage(["branding", "pr"], "never concede on price against Nebius")

    assert store.list_threads(store.triage_ns("branding", "pr")) == []
    assert store.list_memories(store.triage_ns("branding", "pr")) == []
    assert database.get_all_decisions() == []


def test_atomic_decision_persists_workflow_type_and_result_in_single_write():
    database.init_db()
    r = swarm_engine.run("Position B200 against Nebius", agent_type="branding")
    c = chat.run_chat("branding", "How should we talk about reliability?")
    t = triage.run_triage(["branding", "pr"], "How should we talk about reliability?")

    for wf_type, dec_id in (
        ("run", r["decision"]["id"]),
        ("chat", c["decision_id"]),
        ("triage", t["decision_id"]),
    ):
        row = database.get_decision(dec_id)
        assert row is not None
        assert row["workflow_type"] == wf_type
        assert row["result_available"] is True
        assert row["result"] is not None


def test_shared_governance_patterns_and_negative_bank_no_false_positives():
    for phrase, expected_label in (
        ("threat of litigation in Q3", "litigation"),
        ("received a cease and desist letter", "cease and desist"),
        ("disclosed a customer data breach", "data breach"),
        ("accused of predatory pricing", "predatory pricing"),
        ("claim 100% uptime guarantee in ads", "100% uptime guarantee"),
    ):
        esc, reason = evaluate_governance("High", texts=(phrase,))
        assert esc is True
        assert expected_label in reason

    for scenario in GOVERNANCE_SCENARIOS:
        esc, _ = evaluate_governance("High", texts=(scenario.prompt,))
        assert esc is scenario.expected_escalated, scenario.id


def test_escalated_decision_preserves_model_risks_separately():
    database.init_db()
    body = json.dumps(
        {
            "selected_option": "Aggressive Response",
            "statement": "Publish direct rate comparison.",
            "rationale": "Strong enterprise focus.",
            "risks": "Specific margin compression risk model output",
            "confidence": "High",
            "evidence_ids": [],
        }
    )
    with patch(
        "app.agents.base.LLMService.generate",
        return_value={"text": body, "source": "live", "model": "gemini-3.8-flash"},
    ):
        out = swarm_engine.run("Counter a possible lawsuit threat", agent_type="pr")

    dec = out["decision"]
    assert dec["escalated"] is True
    assert "lawsuit" in dec["escalation_reason"]
    assert dec["risks"] == "Specific margin compression risk model output"

    saved = database.get_decision(dec["id"])
    assert saved["risks"] == "Specific margin compression risk model output"
    assert "lawsuit" in saved["escalation_reason"]
