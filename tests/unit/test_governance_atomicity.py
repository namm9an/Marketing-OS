"""
Unit tests for Phase 3 · Milestone M3.3 (Items 049–054):
- 049: Atomic post-LLM persistence across run/chat/triage (zero orphan threads/turns/memories
       when LLM or DB commit fails; workflow_type + result_json persisted atomically).
- 050: Shared app.core.governance.evaluate_governance() with expanded claim/legal risks and
       preservation of model `risks` separately from `escalation_reason`.
- 051: FTS5 fail-loud on OperationalError, exact target_org exclusion in get_competitor_facts,
       busy_timeout clamping, _INIT_LOCK + _INITIALIZED_PATH path-aware init, write-time corpus
       validation in save_knowledge_unit, and observe_retrieval in chat & digest.
- 052: Expanded _SKUS (GB200, GB300, GH200, L40, L4, RTX 4090), multi-fact provenance aggregation,
       SKU-scoped rate attribution, and deduplicated shared_sku_links.
- 053: capture._write temp file cleanup on write failure; agent_eval settings.DB_PATH restoration
       on init failure.
- 054: CodeGrader table whitelist and removal of dead legacy APIs.
"""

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


# --- Item 049: Atomic post-LLM persistence ------------------------------------------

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


# --- Item 050: Shared governance & risks/escalation_reason separation ---------------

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


# --- Item 051: database.py reliability & observe_retrieval in chat/digest -----------

def test_fts5_operational_error_raises_persistence_error():
    database.init_db()
    real_conn = database.get_connection()

    class FailingFtsConn:
        def __getattr__(self, name):
            return getattr(real_conn, name)

        def execute(self, sql, params=()):
            if "knowledge_units_fts MATCH" in sql:
                raise sqlite3.OperationalError("fts5 syntax error: malformed MATCH")
            return real_conn.execute(sql, params)

        def close(self):
            real_conn.close()

    with patch("app.db.database.get_connection", return_value=FailingFtsConn()):
        with pytest.raises(PersistenceError, match="Knowledge search index unavailable"):
            database.search_knowledge_units("H100 pricing", sourced_only=True)


def test_competitor_facts_exact_target_org_match_and_timeout_clamp_and_path_switch(tmp_path):
    database.init_db()
    database.save_knowledge_unit(
        id_str="crusoe-cloud-1",
        k_class="hardware",
        confidence="high",
        content="Crusoe Cloud runs H100 and B200 clusters cleanly.",
        organization="Crusoe Cloud",
        source_url="https://crusoe.ai/gpu",
        enriched_by="grounded_crawler",
    )
    facts = database.get_competitor_facts(target_org="Cloud")
    assert any(f["organization"] == "Crusoe Cloud" for f in facts)

    conn = database.get_connection(timeout=0.0)
    try:
        busy = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert busy >= 100
    finally:
        conn.close()

    orig_path = settings.DB_PATH
    alt_path = tmp_path / "second_db.sqlite"
    try:
        settings.DB_PATH = alt_path
        # init_db must detect the path change automatically under _INIT_LOCK
        database.init_db()
        assert alt_path.exists()
    finally:
        settings.DB_PATH = orig_path
        database.reset_db_state()


def test_save_knowledge_unit_enforces_corpus_quality_and_observe_retrieval():
    database.init_db()
    with pytest.raises(ValueError):
        database.save_knowledge_unit(
            id_str="bad-junk-404",
            k_class="documentation",
            confidence="high",
            content="404 Page Not Found on this server please try again later.",
            organization="Nebius",
            source_url="https://nebius.com/missing",
            enriched_by="grounded_crawler",
        )
    with pytest.raises(ValueError):
        database.save_knowledge_unit(
            id_str="bad-url",
            k_class="pricing",
            confidence="high",
            content="Valid length pricing details for H100 clusters.",
            organization="Nebius",
            source_url="javascript:alert(1)",
            enriched_by="grounded_crawler",
        )

    database.save_knowledge_unit(
        id_str="good-obs-1",
        k_class="pricing",
        confidence="high",
        content="Nebius H100 pricing starts at $2.00/hr on-demand.",
        organization="Nebius",
        source_url="https://nebius.com/pricing",
        enriched_by="grounded_crawler",
    )
    with capture_retrievals() as chat_rec:
        chat.run_chat("branding", "What is Nebius H100 pricing?")
    assert any(r["agent"] == "branding" for r in chat_rec)

    with capture_retrievals() as digest_rec:
        digest.run_digest()
    assert any(r["agent"] == "digest" for r in digest_rec)


# --- Item 052: graph.py SKUs, provenance aggregation, SKU rates, dedupe -------------

def test_graph_expanded_skus_provenance_aggregation_scoped_rates_and_deduped_links():
    database.init_db()
    found = graph.extract_entities("Cluster offers GB200, GB300, GH200, L40, L4, and RTX 4090.")
    assert {"GB200", "GB300", "GH200", "L40", "L4", "RTX 4090"} <= set(found)

    # Clear any prior seeded corpus rows in this test DB to isolate edge aggregation & dedupe
    conn_clean = database.get_connection()
    try:
        with conn_clean:
            conn_clean.execute("DELETE FROM knowledge_units")
            conn_clean.execute("DELETE FROM edges")
    finally:
        conn_clean.close()

    # Multi-fact aggregation for Nebius H100 + multi-SKU rate attribution + ambiguous multi-SKU
    database.save_knowledge_unit(
        id_str="nb-1",
        k_class="pricing",
        confidence="high",
        content="Nebius H100 $2.00/hr; B200 $4.50/hr",
        organization="Nebius",
        source_url="https://nebius.com/p1",
        enriched_by="grounded_crawler",
    )
    database.save_knowledge_unit(
        id_str="nb-2",
        k_class="pricing",
        confidence="high",
        content="Nebius H100 reserved $1.75/hr",
        organization="Nebius",
        source_url="https://nebius.com/p2",
        enriched_by="grounded_crawler",
    )
    database.save_knowledge_unit(
        id_str="ambig-1",
        k_class="pricing",
        confidence="high",
        content="CoreWeave H100 and A100 nodes start at $2.25/hr",
        organization="CoreWeave",
        source_url="https://coreweave.com/p",
        enriched_by="grounded_crawler",
    )
    database.save_knowledge_unit(
        id_str="rp-1",
        k_class="hardware",
        confidence="high",
        content="RunPod operates H100 clusters.",
        organization="RunPod",
        source_url="https://runpod.io/hw",
        enriched_by="grounded_crawler",
    )
    database.save_knowledge_unit(
        id_str="rp-2",
        k_class="pricing",
        confidence="high",
        content="RunPod H100 $1.99/hr",
        organization="RunPod",
        source_url="https://runpod.io/p",
        enriched_by="grounded_crawler",
    )
    graph.rebuild_corpus_graph()

    conn = database.get_connection()
    try:
        nb_h100 = conn.execute(
            "SELECT provenance FROM edges WHERE src='Nebius' AND dst='H100' AND rel='prices'"
        ).fetchone()
        nb_b200 = conn.execute(
            "SELECT provenance FROM edges WHERE src='Nebius' AND dst='B200' AND rel='prices'"
        ).fetchone()
        cw_h100 = conn.execute(
            "SELECT provenance FROM edges WHERE src='CoreWeave' AND dst='H100' AND rel='prices'"
        ).fetchone()
        cw_a100 = conn.execute(
            "SELECT provenance FROM edges WHERE src='CoreWeave' AND dst='A100' AND rel='prices'"
        ).fetchone()
    finally:
        conn.close()

    p_h100 = json.loads(nb_h100["provenance"])
    assert set(p_h100["source_fact_ids"]) == {"nb-1", "nb-2"}
    assert p_h100["fact_count"] == 2
    assert "$2.00/hr" in p_h100["rates"] and "$1.75/hr" in p_h100["rates"]

    p_b200 = json.loads(nb_b200["provenance"])
    assert p_b200["amount"] == "$4.50/hr"
    assert "$2.00/hr" not in p_b200["rates"]

    assert json.loads(cw_h100["provenance"])["amount"] is None
    assert json.loads(cw_a100["provenance"])["amount"] is None

    links = graph.shared_sku_links()
    pairs = [(l["source"], l["target"]) for l in links]
    assert pairs.count(("Nebius", "RunPod")) == 1
    nb_rp = next(l for l in links if (l["source"], l["target"]) == ("Nebius", "RunPod"))
    assert nb_rp["shared"] == ["H100"]


# --- Item 053: capture._write temp cleanup & agent_eval DB_PATH restore -------------

def test_capture_write_cleans_temp_file_on_error_and_agent_eval_restores_db_path(tmp_path):
    target = tmp_path / "out.json"
    with patch("app.recordings.capture.NamedTemporaryFile") as mock_tmp:
        stream = mock_tmp.return_value.__enter__.return_value
        tmp_file = tmp_path / "orphan.tmp"
        tmp_file.write_text("partial", encoding="utf-8")
        stream.name = str(tmp_file)
        stream.write.side_effect = OSError("disk error")
        with pytest.raises(OSError, match="disk error"):
            capture._write(target, {"a": 1})
    assert not tmp_file.exists()

    orig_path = settings.DB_PATH
    ev = FrontierAgentEvaluator(k_trials=1)
    with patch("app.eval.agent_eval.database.init_db", side_effect=RuntimeError("init boom")):
        with pytest.raises(RuntimeError, match="init boom"):
            ev.run_suite()
    assert settings.DB_PATH == orig_path
    database.reset_db_state()


# --- Item 054: CodeGrader whitelist & dead code removal -----------------------------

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
