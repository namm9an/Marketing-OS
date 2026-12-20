"""
Unit tests for the Milestone 5 CMO Weekly Digest fan-out graph.

The load-bearing guarantees here are (a) every active agent actually contributes — this is
a real fan-out, not one agent wearing several hats — and (b) the competitor filter and
citation path never leak the operator’s own records or model output into "grounded sources".
"""

import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.db.database import init_db, get_competitor_facts, save_knowledge_unit
from app.core.primitives import new_id
from app.db.grounded_seed import seed_grounded_knowledge
from app.graph.digest import run_digest, build_network, _DIGEST_GRAPH
from app.agents.base import ACTIVE_AGENTS, AGENT_REGISTRY


class TestCompetitorFilter(unittest.TestCase):
    def setUp(self):
        init_db()
        seed_grounded_knowledge()

    def test_excludes_operator_organization(self):
        save_knowledge_unit(
            id_str=new_id(), organization=settings.TARGET_ORGANIZATION,
            k_class="positioning", confidence="high", content="The operator's own positioning.",
            source_url="https://example.com/operator", enriched_by="grounded_crawler",
        )
        for f in get_competitor_facts():
            self.assertNotIn(settings.TARGET_ORGANIZATION, f["organization"])

    def test_excludes_agent_enriched_rows(self):
        # An agent's own output must not come back as a citable competitor "fact".
        save_knowledge_unit(
            id_str=new_id(), k_class="positioning", confidence="high",
            content="Synthesized claim about Nebius", organization="Nebius",
            source_url="https://example.com", enriched_by="branding_agent",
        )
        self.assertFalse(
            any("agent" in f["enriched_by"] for f in get_competitor_facts()),
            "model-generated rows must never be cited as grounded sources",
        )

    def test_every_fact_has_a_source_url(self):
        facts = get_competitor_facts()
        self.assertTrue(facts)
        for f in facts:
            self.assertTrue(f["source_url"], "grounded citation requires a source URL")


class TestDigestGraph(unittest.TestCase):
    def setUp(self):
        init_db()
        seed_grounded_knowledge()

    def test_graph_fans_out_to_active_agents_only(self):
        nodes = set(_DIGEST_GRAPH.get_graph().nodes)
        for agent in ACTIVE_AGENTS:
            self.assertIn(f"digest_{agent}", nodes)
        self.assertIn("synthesize", nodes)
        # Parked agents are still registered, but must not reach the CMO digest.
        for agent in set(AGENT_REGISTRY) - set(ACTIVE_AGENTS):
            self.assertNotIn(f"digest_{agent}", nodes)

    def test_digest_collects_a_brief_from_each_agent(self):
        out = run_digest()
        self.assertTrue(out["success"])
        self.assertEqual(
            {b["agent"] for b in out["agent_briefs"]},
            set(ACTIVE_AGENTS),
            "the aggregator must receive one brief per active agent",
        )
        self.assertTrue(out["headline"])
        self.assertTrue(out["executive_summary"])

    def test_citations_are_competitor_only(self):
        out = run_digest()
        self.assertTrue(out["citations"])
        for c in out["citations"]:
            self.assertNotIn(settings.TARGET_ORGANIZATION, c["organization"])
            self.assertTrue(c["source_url"])

    def test_digest_worker_exception_propagates_loudly(self):
        import unittest.mock
        import app.graph.digest as digest_mod

        orig_run = digest_mod.run_agent

        def fail_branding(agent_type, *args, **kwargs):
            if agent_type == "branding":
                raise RuntimeError("Simulated specialist worker timeout/failure")
            return orig_run(agent_type, *args, **kwargs)

        with unittest.mock.patch("app.graph.digest.run_agent", side_effect=fail_branding):
            with self.assertRaises(RuntimeError):
                run_digest()


class TestNetworkMap(unittest.TestCase):
    def setUp(self):
        init_db()
        seed_grounded_knowledge()

    def test_hub_and_spoke_shape(self):
        net = build_network()
        hubs = [n for n in net["nodes"] if n["group"] == "us"]
        competitors = [n for n in net["nodes"] if n["group"] == "competitor"]
        self.assertEqual(len(hubs), 1)
        self.assertEqual(hubs[0]["id"], settings.TARGET_ORGANIZATION)
        self.assertEqual(net.get("center_name"), settings.TARGET_ORGANIZATION)
        self.assertTrue(competitors)
        hub_links = [l for l in net["links"] if l["kind"] == "hub"]
        self.assertEqual(len(hub_links), len(competitors), "one hub edge per rival")
        for n in competitors:
            self.assertEqual(n["fact_count"], len(n["citations"]))

    def test_dynamic_center_node_parameterization(self):
        orig_org = settings.TARGET_ORGANIZATION
        try:
            settings.TARGET_ORGANIZATION = "Olympus Sovereign Cloud"
            net = build_network()
            self.assertEqual(net["center_name"], "Olympus Sovereign Cloud")
            hub = next(n for n in net["nodes"] if n["group"] == "us")
            self.assertEqual(hub["id"], "Olympus Sovereign Cloud")
            self.assertEqual(hub["name"], "Olympus Sovereign Cloud")
            self.assertEqual(hub["label"], "Olympus Sovereign Cloud")
            hub_links = [l for l in net["links"] if l["kind"] == "hub"]
            for link in hub_links:
                self.assertEqual(link["source"], "Olympus Sovereign Cloud")
        finally:
            settings.TARGET_ORGANIZATION = orig_org

    def test_rival_links_are_derived_and_every_endpoint_is_a_real_node(self):
        """M9.4 added rival<->rival edges. They must be evidenced (a named shared SKU)
        and drawable — a link to a node the map does not contain renders as a dangling
        edge in CompetitorNetwork.jsx."""
        net = build_network()
        ids = {n["id"] for n in net["nodes"]}
        rival = [l for l in net["links"] if l["kind"] == "shared_sku"]
        self.assertTrue(rival)
        for link in rival:
            self.assertIn(link["source"], ids)
            self.assertIn(link["target"], ids)
            self.assertTrue(link["shared"], "a rival edge must name what it is based on")


if __name__ == "__main__":
    unittest.main()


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
