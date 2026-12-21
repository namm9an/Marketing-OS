"""
Unit Tests for SQLite Persistence Layer, FTS5 BM25 Search & Grounded Knowledge Database
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.core.primitives import new_id, content_hash
from app.db import database
from app.db.database import (
    init_db,
    save_decision,
    get_all_decisions,
    save_knowledge_unit,
    search_knowledge_units,
    get_connection,
    _expand_query_terms,
    _format_fts5_token,
    _TAXONOMY_EXPANSIONS,
)
from app.db.grounded_seed import seed_grounded_knowledge


class TestDatabaseLayer(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._real_path = settings.DB_PATH
        settings.DB_PATH = Path(self._tmp.name) / "test_db.db"
        database.init_db(force=True)

    def tearDown(self):
        settings.DB_PATH = self._real_path
        database._INITIALIZED = False
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_database_seeding_and_search(self):
        seed_grounded_knowledge()
        facts = search_knowledge_units(query="B200", limit=10)
        self.assertTrue(len(facts) > 0, "Database should return grounded facts for B200 query")
        for f in facts:
            self.assertIn("organization", f)
            self.assertIn("source_url", f)
            self.assertIsNotNone(f["source_url"])

    def test_full_sentence_goal_still_retrieves(self):
        # Regression: the old whole-sentence LIKE returned nothing for realistic goals.
        # Keyword extraction should still surface B200/pricing facts from a full goal.
        seed_grounded_knowledge()
        facts = search_knowledge_units(
            query="Formulate a branding strategy for our B200 pricing against Nebius", limit=10
        )
        self.assertTrue(len(facts) > 0, "Keyword search must match facts inside a full goal sentence")

    def test_decision_record_persistence(self):
        dec_id = new_id()
        save_decision(
            decision_id=dec_id,
            goal_statement="Test GPU Positioning Goal",
            selected_option="Sovereign AI Infrastructure Strategy",
            confidence="High",
            escalated=False,
            reasoning_source="test_runner",
            rationale="Test strategic rationale",
            risks="Test risks",
        )
        decisions = get_all_decisions()
        self.assertTrue(any(d["id"] == dec_id for d in decisions), "Saved decision record should exist in SQLite database")

    def test_fts5_virtual_table_sync_triggers(self):
        """Test FTS5 triggers for INSERT, UPDATE, and DELETE on knowledge_units."""
        ku_id = new_id()
        save_knowledge_unit(
            id_str=ku_id,
            organization="Test Cloud",
            k_class="hardware",
            confidence="high",
            content="Unique H100 SXM5 supercomputing cluster available",
            source_url="https://example.com/h100",
        )
        conn = get_connection()
        try:
            fts_row = conn.execute("SELECT * FROM knowledge_units_fts WHERE id = ?", (ku_id,)).fetchone()
            self.assertIsNotNone(fts_row)
            self.assertEqual(fts_row["organization"], "Test Cloud")
            self.assertIn("SXM5", fts_row["content"])
        finally:
            conn.close()

        # Update knowledge_unit via save_knowledge_unit (INSERT OR REPLACE)
        save_knowledge_unit(
            id_str=ku_id,
            organization="Test Cloud Updated",
            k_class="hardware",
            confidence="high",
            content="Updated B200 NVL72 cluster with liquid cooling",
            source_url="https://example.com/b200",
        )
        conn = get_connection()
        try:
            fts_row_updated = conn.execute("SELECT * FROM knowledge_units_fts WHERE id = ?", (ku_id,)).fetchone()
            self.assertIsNotNone(fts_row_updated)
            self.assertEqual(fts_row_updated["organization"], "Test Cloud Updated")
            self.assertIn("NVL72", fts_row_updated["content"])

            # Direct SQL UPDATE statement to explicitly exercise trg_ku_au trigger
            conn.execute(
                "UPDATE knowledge_units SET content = ? WHERE id = ?",
                ("Direct SQL UPDATE verified cluster B200", ku_id),
            )
            conn.commit()
            fts_row_sql_updated = conn.execute("SELECT * FROM knowledge_units_fts WHERE id = ?", (ku_id,)).fetchone()
            self.assertIsNotNone(fts_row_sql_updated)
            self.assertIn("Direct SQL UPDATE verified", fts_row_sql_updated["content"])

            # Delete knowledge_unit
            conn.execute("DELETE FROM knowledge_units WHERE id = ?", (ku_id,))
            conn.commit()
            fts_row_deleted = conn.execute("SELECT * FROM knowledge_units_fts WHERE id = ?", (ku_id,)).fetchone()
            self.assertIsNone(fts_row_deleted)
        finally:
            conn.close()


    def test_fts5_bm25_ranking_accuracy(self):
        """Verify engine-level BM25 ranking prioritizes multiple/dense keyword hits."""
        save_knowledge_unit(
            id_str="fact_low",
            organization="Nebius",
            k_class="hardware",
            confidence="high",
            content="Nebius operates standard cloud instances.",
        )
        save_knowledge_unit(
            id_str="fact_high",
            organization="Nebius",
            k_class="pricing",
            confidence="high",
            content="Nebius B200 on-demand pricing and rate card for GPU clusters.",
        )
        results = search_knowledge_units(query="Nebius B200 pricing", limit=5)
        self.assertTrue(len(results) >= 2)
        self.assertEqual(results[0]["id"], "fact_high", "BM25 must rank dense multi-keyword match first")
        self.assertIn("rank", results[0])

    def test_porter_stemming_retrieval(self):
        """Verify Porter stemmer matches linguistic variants (e.g. cluster/clusters, price/pricing)."""
        save_knowledge_unit(
            id_str="stem_fact",
            organization="Hyperstack",
            k_class="hardware",
            confidence="high",
            content="Verified GPU clusters and computing nodes.",
        )
        res1 = search_knowledge_units(query="cluster", limit=5)
        self.assertTrue(any(f["id"] == "stem_fact" for f in res1), "Porter stemmer should match 'clusters' for query 'cluster'")

    def test_taxonomy_expansion_hardware(self):
        """Verify taxonomy expansion maps architectural families to specific SKUs."""
        exp_blackwell = _expand_query_terms("blackwell", expand_taxonomy=True)
        self.assertIn('"b200"', exp_blackwell)
        self.assertIn('"gb200"', exp_blackwell)

        exp_hopper = _expand_query_terms("hopper", expand_taxonomy=True)
        self.assertIn('"h100"', exp_hopper)
        self.assertIn('"h200"', exp_hopper)

        # Seed facts with H100 and B200
        save_knowledge_unit("h100_fact", "RunPod", "hardware", "high", "Fleet of NVIDIA H100 accelerators")
        save_knowledge_unit("b200_fact", "CoreWeave", "hardware", "high", "Fleet of NVIDIA B200 accelerators")

        hopper_hits = search_knowledge_units("Who offers Hopper cards?", expand_taxonomy=True)
        self.assertTrue(any(f["id"] == "h100_fact" for f in hopper_hits))

        blackwell_hits = search_knowledge_units("Which clouds have Blackwell chips?", expand_taxonomy=True)
        self.assertTrue(any(f["id"] == "b200_fact" for f in blackwell_hits))

    def test_taxonomy_expansion_indian_sovereign(self):
        """Verify Indian and sovereign market taxonomy terms expand correctly."""
        save_knowledge_unit(
            "sov_fact",
            "Yotta Data Services",
            "positioning",
            "high",
            "Sovereign digital infrastructure with MeitY empanelment in India",
        )
        hits = search_knowledge_units("Which vendors are Indian?", expand_taxonomy=True)
        self.assertTrue(any(f["id"] == "sov_fact" for f in hits))

    def test_quote_safe_tokenization_and_special_characters(self):
        """Verify special punctuation and operator injection attempts do not crash FTS5."""
        special_queries = [
            'B200: $1.99/hr (on-demand) -- "cheapest"',
            '" OR 1=1; --',
            "NOT AND OR NEAR",
            "hyphenated-term and /slash/ query",
            "??? !!! ***",
            "",
            "   ",
        ]
        for q in special_queries:
            res = search_knowledge_units(query=q, limit=5, expand_taxonomy=True)
            self.assertIsInstance(res, list)

    def test_limit_prescoring_truncation_fix(self):
        """Verify older inserted facts are not pre-truncated by SQL LIMIT before scoring."""
        # Insert target fact first (oldest created_at)
        save_knowledge_unit(
            "target_oldest",
            "Crusoe Cloud",
            "hardware",
            "high",
            "Crusoe Cloud hardware fleet with liquid cooled superclusters",
        )
        # Insert 30 filler facts (newer created_at) that only weakly match or don't match
        for i in range(30):
            save_knowledge_unit(
                f"filler_{i}",
                f"Competitor_{i}",
                "documentation",
                "medium",
                f"General cloud documentation page number {i}",
            )
        # Search specifically for the oldest fact's key terms
        results = search_knowledge_units("Crusoe Cloud hardware fleet", limit=5)
        self.assertTrue(len(results) > 0)
        self.assertEqual(results[0]["id"], "target_oldest", "Relevant fact must not be dropped by pre-scoring LIMIT")

    def test_sourced_only_isolation(self):
        """Verify agent-enriched rows are strictly excluded when sourced_only=True."""
        save_knowledge_unit(
            id_str="grounded_row", organization="Nebius", k_class="positioning",
            confidence="high", content="Empirical positioning from scraped site",
            source_url="https://example.com/research", enriched_by="grounded_crawler",
        )
        save_knowledge_unit(
            id_str="agent_row", organization="Nebius", k_class="positioning",
            confidence="high", content="Synthesized agent draft claim",
            source_url="https://example.com/research", enriched_by="branding_agent",
        )
        sourced = search_knowledge_units("Nebius", sourced_only=True)
        all_rows = search_knowledge_units("Nebius", sourced_only=False)
        self.assertTrue(any(r["id"] == "grounded_row" for r in sourced))
        self.assertFalse(any(r["id"] == "agent_row" for r in sourced))
        self.assertTrue(any(r["id"] == "agent_row" for r in all_rows))

    def test_unicode_and_currency_edge_queries(self):
        """Verify non-standard unicode currency symbols and emojis do not crash search."""
        weird_queries = [
            "€ £ ¥ ₹ ₿",
            "🚀 🤖 🔥",
            "pricing in € or £",
            "GPU pricing under $2.00",
        ]
        for q in weird_queries:
            res = search_knowledge_units(query=q, limit=5, expand_taxonomy=True)
            self.assertIsInstance(res, list)

    def test_graph_prices_provenance_schema(self):
        """Verify prices edge provenance contains valid JSON with rate metadata and both ID keys."""
        from app.memory.graph import rebuild_corpus_graph
        seed_grounded_knowledge()
        # A generic page price list does not establish a SKU/rate mapping. Use an
        # explicitly mapped observation to exercise the graph's price provenance.
        save_knowledge_unit(
            id_str="mapped-price-observation", organization="Example Cloud",
            k_class="pricing", confidence="high", content="H100 on-demand $1.20/hr",
            source_url="https://example.com/rate-card", enriched_by="grounded_crawler",
        )
        rebuild_corpus_graph()
        conn = get_connection()
        try:
            prices_edges = conn.execute("SELECT * FROM edges WHERE rel = 'prices'").fetchall()
            self.assertTrue(len(prices_edges) > 0, "Must have reconciled prices edges")
            for edge in prices_edges:
                prov = json.loads(edge["provenance"])
                self.assertIn("knowledge_unit_id", prov)
                self.assertIn("source_fact_id", prov)
                self.assertEqual(prov["knowledge_unit_id"], prov["source_fact_id"])
                self.assertIn("currency", prov)
                self.assertIn("unit", prov)
                self.assertIn("rates", prov)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()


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
import time
from unittest.mock import patch, MagicMock
from app.core.rate_limiter import rate_limiter, RateLimiter
from app.core.security import session_store, login_rate_limiter, validate_prompt
from app.db.database import get_all_decisions, get_connection
from app.memory import store
from app.memory.graph import rebuild_corpus_graph
from app.graph.chat import _history_block
from app.main import app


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


def test_targeted_sqlite_contention_and_recovery():
    import concurrent.futures

    thread_id = store.create_thread("agent:branding", title="Contention Test Thread")
    num_threads = 15
    errors = []

    def contention_worker(idx: int):
        try:
            if idx % 3 == 0:
                rebuild_corpus_graph()
            else:
                store.add_turn(
                    thread_id=thread_id,
                    role="user" if idx % 2 == 1 else "agent",
                    content=f"Contention message from worker {idx}",
                )
        except Exception as e:
            errors.append((idx, e))

    with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(contention_worker, i) for i in range(num_threads)]
        concurrent.futures.wait(futures)

    assert len(errors) == 0, f"Encountered SQLite contention errors: {errors}"
    turns = store.get_turns(thread_id)
    # 10 turn workers should have all succeeded
    assert len(turns) == 10
    # Corpus graph should be fully intact
    conn = get_connection()
    try:
        edge_count = conn.execute("SELECT COUNT(*) AS c FROM edges WHERE namespace = 'corpus:global'").fetchone()["c"]
        assert edge_count > 0
    finally:
        conn.close()


def test_backend_qmark_converter_hybrid_row_and_jsonb_helpers():
    from app.db.backend import HybridRow, _qmark_to_pyformat, db_bool, safe_json_loads

    sql = "SELECT * FROM ku WHERE note = 'why? 50%' AND org ILIKE '%(us)%' AND id = ?"
    converted = _qmark_to_pyformat(sql)
    assert "'why? 50%%'" in converted
    assert "'%%(us)%%'" in converted
    assert converted.endswith("AND id = %s")

    row = HybridRow(("id", "count"), ("abc", 3), {"id": 0, "count": 1})
    assert row["id"] == "abc"
    assert row[1] == 3
    a, b = row
    assert (a, b) == ("abc", 3)
    assert dict(row) == {"id": "abc", "count": 3}

    assert db_bool(True, "postgres") is True
    assert db_bool(False, "sqlite") == 0
    assert safe_json_loads({"already": "decoded"}, {}) == {"already": "decoded"}
    assert safe_json_loads("[1,2]", []) == [1, 2]
    assert safe_json_loads("{bad", {"fallback": 1}) == {"fallback": 1}


def test_embeddings_format_local_hash_and_reciprocal_rank_fusion(monkeypatch):
    from unittest.mock import patch
    import httpx
    from app.core.config import settings
    from app.db.embeddings import embed_text, format_pgvector, local_hash_embedding, reciprocal_rank_fusion, reset_embedding_circuit

    vec = local_hash_embedding("NVIDIA B200 Blackwell cluster pricing", dim=768)
    assert len(vec) == 768
    lit = format_pgvector(vec, expected_dim=768)
    assert lit.startswith("[") and lit.endswith("]")
    with pytest.raises(ValueError):
        format_pgvector([0.1, 0.2], expected_dim=768)
    with pytest.raises(ValueError):
        format_pgvector([float("nan")] * 768, expected_dim=768)

    fused = reciprocal_rank_fusion(["d1", "d2", "d3"], ["d3", "d1", "d4"], k=60)
    assert fused[0] in ("d1", "d3")
    assert set(fused) == {"d1", "d2", "d3", "d4"}

    # Circuit-breaker opens after first transport error so bulk seeds never stall
    reset_embedding_circuit()
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-fake-key-for-circuit-check")
    calls = {"n": 0}

    def _boom(*_a, **_kw):
        calls["n"] += 1
        raise httpx.ConnectError("offline")

    with patch.object(httpx.Client, "post", side_effect=_boom):
        assert embed_text("first query") is None
        assert embed_text("second query") is None
        assert embed_text("third query") is None
    assert calls["n"] == 1
    reset_embedding_circuit()


def test_pg_adapter_close_rolls_back_before_pool_return():
    from unittest.mock import MagicMock
    import psycopg.pq
    from app.db.backend import PgConnectionAdapter

    fake_pool = MagicMock()
    fake_conn = MagicMock()
    fake_conn.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS
    adapter = PgConnectionAdapter(fake_pool, fake_conn)
    adapter.close()
    fake_conn.rollback.assert_called_once()
    fake_pool.putconn.assert_called_once_with(fake_conn)


def test_postgres_alembic_fks_hybrid_search_and_etl(monkeypatch, tmp_path):
    import os
    pg_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not pg_url:
        pytest.skip("TEST_DATABASE_URL not configured")
    import sqlite3
    import psycopg
    from alembic import command
    from alembic.config import Config
    from app.core.config import settings
    from app.db import database
    from app.db.backend import normalize_pg_url, sqlalchemy_pg_url
    from app.db.grounded_seed import seed_grounded_knowledge
    from tools.migrate_sqlite_to_pg import migrate_sqlite_to_pg

    monkeypatch.setattr(settings, "DATABASE_URL", pg_url)
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "local_hash")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    database.reset_db_state()

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["skip_logging_config"] = True
    cfg.attributes["database_url"] = sqlalchemy_pg_url(pg_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    database.init_db(force=True)
    seed_grounded_knowledge()

    # Foreign key constraint rejects orphan decision_reviews
    with psycopg.connect(normalize_pg_url(pg_url)) as raw:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            raw.execute(
                "INSERT INTO decision_reviews (id, tenant_id, decision_id, status, reviewed_by, reason, reviewed_at) "
                "VALUES ('orphan-rev', 'default', 'no-such-decision', 'approved', 'cmo', 'ok', NOW())"
            )
            raw.commit()

    # Hostile tsquery punctuation must not error
    res = database.search_knowledge_units("H100's & !(|):*", limit=5, sourced_only=True, expand_taxonomy=True)
    assert isinstance(res, list)

    # Hybrid RRF returns grounded facts and keeps ungrounded rows excluded
    database.save_knowledge_unit(
        id_str="ungrounded-pg-test",
        k_class="pricing",
        confidence="low",
        content="Unverified H100 $0.01/hr rumor",
        organization="RumorCorp",
        source_url=None,
        enriched_by="agent_note",
    )
    grounded_hits = database.search_knowledge_units("H100 pricing", limit=10, sourced_only=True, expand_taxonomy=True)
    assert all(h["id"] != "ungrounded-pg-test" for h in grounded_hits)

    # JSONB roundtrip preserves nested dicts & lists (unique ID across repeated runs)
    from app.core.primitives import new_id
    pg_dec_id = f"pg-jsonb-{new_id()}"
    database.save_decision(
        decision_id=pg_dec_id,
        goal_statement="Verify JSONB roundtrip",
        selected_option="Option A",
        confidence="High",
        escalated=False,
        reasoning_source="test",
        rationale="Solid",
        risks="None",
        workflow_type="run",
        result={"nested": {"unicode": "café ₹99"}, "items": [1, 2]},
        evidence_ids=["ev-1"],
    )
    fetched = database.get_decision(pg_dec_id)
    assert fetched is not None
    assert fetched["result"]["nested"]["unicode"] == "café ₹99"
    assert fetched["evidence_ids"] == ["ev-1"]

    # Cross-tenant ON CONFLICT guard rejects overwriting another tenant's knowledge_unit ID
    from app.core.auth import create_tenant
    try:
        create_tenant("pg-other", "PG Other", "Cloud")
    except ValueError:
        pass
    ku_id = f"ku-tenant-guard-{new_id()}"
    database.save_knowledge_unit(
        id_str=ku_id,
        k_class="verified_internal",
        confidence="high",
        content="Tenant default confidential pricing roadmap details.",
        organization="DefaultOrg",
        source_url="https://default.example.com/internal",
        enriched_by="verified_internal",
        tenant_id="default",
    )
    with pytest.raises(ValueError, match="belongs to another tenant"):
        database.save_knowledge_unit(
            id_str=ku_id,
            k_class="verified_internal",
            confidence="high",
            content="Attacker cross-tenant overwrite attempt content.",
            organization="OtherOrg",
            source_url="https://other.example.com/internal",
            enriched_by="verified_internal",
            tenant_id="pg-other",
        )
    with psycopg.connect(normalize_pg_url(pg_url)) as raw:
        owner, body = raw.execute("SELECT tenant_id, content FROM knowledge_units WHERE id = %s", (ku_id,)).fetchone()
        assert owner == "default"
        assert "DefaultOrg" not in body or "confidential" in body

    # ETL filters polluted rows, preserves historical created_at, and is idempotent on re-run
    src_db = tmp_path / "etl_src.db"
    sc = sqlite3.connect(str(src_db))
    sc.executescript(
        """
        CREATE TABLE tenants (id TEXT PRIMARY KEY, slug TEXT, name TEXT, industry TEXT, is_active INTEGER);
        CREATE TABLE knowledge_units (id TEXT PRIMARY KEY, tenant_id TEXT, organization TEXT, knowledge_class TEXT, confidence TEXT, content TEXT, source_url TEXT, enriched_by TEXT, created_at TEXT);
        INSERT INTO tenants VALUES ('acme-etl', 'acme-etl', 'Acme ETL', 'Cloud', 1);
        INSERT INTO tenants VALUES ('test-tenant-pytest', 'test-tenant-pytest', 'Pytest Junk', 'Cloud', 1);
        INSERT INTO knowledge_units VALUES ('ku-clean-etl', 'global', 'Acme ETL', 'pricing', 'high', 'Acme ETL offers H100 clusters at $2.50 per hour with InfiniBand networking.', 'https://acme.example.com/pricing', 'grounded_crawler', '2025-01-15T10:00:00+00:00');
        INSERT INTO knowledge_units VALUES ('ku-junk-etl', 'global', 'Junk', 'pricing', 'low', '404 page not found', 'https://acme.example.com/404', 'grounded_crawler', '2025-01-15T10:00:00+00:00');
        """
    )
    sc.commit()
    sc.close()

    s1 = migrate_sqlite_to_pg(src_db, pg_url, compute_embeddings=True)
    assert s1["filtered_out"]["tenants"] == 1
    assert s1["filtered_out"]["knowledge_units"] == 1
    assert s1["loaded_counts"]["knowledge_units"] == 1

    s2 = migrate_sqlite_to_pg(src_db, pg_url, compute_embeddings=False)
    assert s2["loaded_counts"] == s1["loaded_counts"]
    with psycopg.connect(normalize_pg_url(pg_url)) as raw:
        assert raw.execute("SELECT COUNT(*) FROM knowledge_units WHERE id = 'ku-clean-etl'").fetchone()[0] == 1
        ts = raw.execute("SELECT created_at FROM knowledge_units WHERE id = 'ku-clean-etl'").fetchone()[0]
        assert ts.year == 2025 and ts.month == 1 and ts.day == 15
        assert raw.execute("SELECT COUNT(*) FROM knowledge_units WHERE id = 'ku-junk-etl'").fetchone()[0] == 0
        assert raw.execute("SELECT COUNT(*) FROM tenants WHERE id = 'test-tenant-pytest'").fetchone()[0] == 0
    database.reset_db_state()
