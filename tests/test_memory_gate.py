"""
Unit tests for the promotion gate (Phase 9, M9.2).

The gate is what stops an agent's own prose becoming its own "memory" next session.
M5 already needed the equivalent guard on the corpus (`enriched_by NOT LIKE '%agent%'`),
so this failure mode is not hypothetical here.
"""

import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.db import database
from app.memory import gate, store


class TestPromotionGate(unittest.TestCase):
    # Per-test DB, not per-class: several of these assert a namespace is *empty*, which is
    # only meaningful if no sibling test has written to it first.
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._real_path = settings.DB_PATH
        settings.DB_PATH = Path(self._tmp.name) / "gate_test.db"
        database.init_db(force=True)

    def tearDown(self):
        settings.DB_PATH = self._real_path
        database._INITIALIZED = False
        self._tmp.cleanup()

    # --- rule 1: only user-sourced signal ---

    def test_agent_prose_is_never_admitted(self):
        """The contamination defence. Agent output phrased exactly like a strong user
        preference must still be rejected — the rule is the speaker, not the wording."""
        ns = store.agent_ns("branding")
        verdict = gate.admit(ns, "agent", "Always position E2E on sovereignty, never on price.")
        self.assertFalse(verdict["admitted"])
        self.assertIsNone(verdict["memory_id"])
        self.assertEqual(store.list_memories(ns), [])

    def test_chatter_and_questions_are_discarded(self):
        ns = store.agent_ns("events")
        for content in ("ok thanks", "yes", "what tone should we use for the launch?",
                        "can you always include a benchmark?"):
            self.assertFalse(gate.admit(ns, "user", content)["admitted"], content)
        self.assertEqual(store.list_memories(ns), [])

    # --- rule 2: the three admitted categories ---

    def test_correction_is_admitted_with_high_confidence(self):
        ns = store.agent_ns("pr")
        verdict = gate.admit(ns, "user", "no, never frame this as a price war", turn_id="t1")
        self.assertTrue(verdict["admitted"])
        self.assertEqual(verdict["category"], "correction")
        self.assertEqual(verdict["tier"], "episodic")

        row = store.list_memories(ns)[0]
        self.assertEqual(row["confidence"], "high")
        self.assertEqual(row["provenance"], "user:correction:t1")

    def test_stated_preference_is_admitted(self):
        ns = store.agent_ns("social")
        verdict = gate.admit(ns, "user", "from now on our tone stays developer-first")
        self.assertEqual(verdict["category"], "preference")
        self.assertEqual(store.list_memories(ns)[0]["confidence"], "medium")

    def test_ratified_decision_is_admitted(self):
        ns = store.agent_ns("product_marketing")
        verdict = gate.admit(ns, "user", "approved — go with the sovereign-cloud battlecard")
        self.assertEqual(verdict["category"], "decision")
        self.assertTrue(verdict["admitted"])

    def test_questions_containing_correction_words_are_discarded(self):
        """Questions ending in '?' ask rather than assert standing corrections."""
        ns = store.agent_ns("branding")
        for question in (
            "don't we already avoid the price-war framing?",
            "Should we never frame this as a price war?",
            "Why did they stop offering H100?",
            "Can we avoid GPU discounting?",
        ):
            self.assertFalse(gate.admit(ns, "user", question)["admitted"], question)
        self.assertEqual(store.list_memories(ns), [])

    # --- repetition -> semantic ---

    def test_third_occurrence_is_promoted_to_semantic(self):
        ns = store.agent_ns("pr")
        first = gate.admit(ns, "user", "always lead the Nebius response with sovereignty (a)")
        second = gate.admit(ns, "user", "always lead the Nebius response with sovereignty (b)")
        third = gate.admit(ns, "user", "always lead the Nebius response with sovereignty (c)")
        self.assertEqual([first["tier"], second["tier"], third["tier"]],
                         ["episodic", "episodic", "semantic"])

    def test_verbatim_restatement_promotes_in_place_without_duplicating(self):
        ns = store.agent_ns("events")
        first = gate.admit(ns, "user", "never schedule a summit during Diwali week")
        before = len(store.list_memories(ns))
        again = gate.admit(ns, "user", "Never schedule a summit during Diwali week.")

        self.assertEqual(again["memory_id"], first["memory_id"])
        self.assertEqual(again["tier"], "semantic")
        self.assertEqual(len(store.list_memories(ns)), before)

    # --- the gate respects the isolation boundary ---

    def test_gate_writes_only_to_the_namespace_it_was_given(self):
        gate.admit(store.agent_ns("branding"), "user", "never use the phrase 'cheapest GPUs'")
        self.assertEqual(
            store.search_memories(store.readable_namespaces("social"), "cheapest GPUs"), []
        )

    # --- hardened admission & promotion tests (Commit 13) ---

    def test_mandatory_user_role_blocks_model_and_system_prose(self):
        """Rule 1: Only role == 'user' is admitted. All model/agent/system prose is blocked."""
        ns = store.agent_ns("pr")
        prose_candidates = [
            ("agent", "Always position our GPUs on sovereignty, never on price."),
            ("assistant", "We have decided to ship the new battlecard immediately."),
            ("model", "No, do not mention competitor benchmarks in press releases."),
            ("system", "Our tone should always be developer-first and authoritative."),
            ("bot", "Approved — go with the sovereign cloud messaging."),
            ("", "Always position our GPUs on sovereignty, never on price."),
            (None, "Always position our GPUs on sovereignty, never on price."),
        ]
        for role, text in prose_candidates:
            verdict = gate.admit(ns, role, text)
            self.assertFalse(verdict["admitted"], f"Role '{role}' must be blocked")
            self.assertIsNone(verdict["memory_id"])
            self.assertIn("blocked", verdict["reason"].lower())
        self.assertEqual(store.list_memories(ns), [])

    def test_regex_intent_classifiers_verification(self):
        """Verify regex patterns for correction, decision, and preference categories."""
        ns = store.agent_ns("product_marketing")
        
        # Corrections (high confidence)
        corrections = [
            "no, never compare our nodes on raw price",
            "don't highlight competitor benchmarks",
            "avoid mentioning spot pricing",
            "wrong architecture cited in the copy",
            "not cheap but sovereign and resilient",
        ]
        for text in corrections:
            verdict = gate.admit(ns, "user", text)
            self.assertTrue(verdict["admitted"], f"Failed to admit correction: {text}")
            self.assertEqual(verdict["category"], "correction")

        # Decisions (high confidence)
        decisions = [
            "approved — go with the hybrid cloud battlecard",
            "ratified the enterprise messaging strategy",
            "we have decided on the multi-cloud approach",
            "ship it without the price comparison",
            "lock in the sovereign cloud positioning",
        ]
        for text in decisions:
            verdict = gate.admit(ns, "user", text)
            self.assertTrue(verdict["admitted"], f"Failed to admit decision: {text}")
            self.assertEqual(verdict["category"], "decision")

        # Preferences (medium confidence)
        preferences = [
            "our tone should be assertive and technical",
            "developer-first messaging on B200 hardware",
            "from now on prioritize data sovereignty in India",
            "remember that our brand voice is engineering-centric",
            "we prefer long-term stability over spot discounts",
        ]
        for text in preferences:
            verdict = gate.admit(ns, "user", text)
            self.assertTrue(verdict["admitted"], f"Failed to admit preference: {text}")
            self.assertEqual(verdict["category"], "preference")

    def test_episodic_to_semantic_promotion_on_hit_count_threshold(self):
        """Validate episodic -> semantic promotion when hit_count >= 3."""
        ns = store.agent_ns("social")
        verdict = gate.admit(ns, "user", "remember that latency is our key differentiator")
        self.assertTrue(verdict["admitted"])
        mem_id = verdict["memory_id"]
        self.assertEqual(verdict["tier"], "episodic")

        # Initial check
        row = next(m for m in store.list_memories(ns) if m["id"] == mem_id)
        self.assertEqual(row["tier"], "episodic")
        self.assertEqual(row["hit_count"], 0)

        # Hit 1
        res1 = store.search_memories([ns], "latency")
        self.assertEqual(len(res1), 1)
        self.assertEqual(res1[0]["hit_count"], 1)
        self.assertEqual(res1[0]["tier"], "episodic")

        # Hit 2
        res2 = store.search_memories([ns], "latency")
        self.assertEqual(len(res2), 1)
        self.assertEqual(res2[0]["hit_count"], 2)
        self.assertEqual(res2[0]["tier"], "episodic")

        # Hit 3: must promote to semantic!
        res3 = store.search_memories([ns], "latency")
        self.assertEqual(len(res3), 1)
        self.assertEqual(res3[0]["hit_count"], 3)
        self.assertEqual(res3[0]["tier"], "semantic")

        # Verify persisted state in SQLite WAL
        row_final = next(m for m in store.list_memories(ns) if m["id"] == mem_id)
        self.assertEqual(row_final["tier"], "semantic")
        self.assertEqual(row_final["hit_count"], 3)

    def test_admit_validates_namespace_upfront(self):
        """Namespace validation must trigger immediately regardless of role or text."""
        bad_namespaces = ("invalid with spaces", "bad:prefix", "agent:'; DROP TABLE memories;--", "")
        for bad in bad_namespaces:
            with self.assertRaises(ValueError):
                gate.admit(bad, "agent", "Some prose")
            with self.assertRaises(ValueError):
                gate.admit(bad, "user", "ok thanks")
            with self.assertRaises(ValueError):
                gate.admit(bad, "user", "never frame this as a price war")

    def test_intent_classifiers_extended_punctuation_and_morphology(self):
        """Verify robust handling of punctuation (commas), multi-word phrases, and morphology."""
        ns = store.agent_ns("product_marketing")

        # Corrections with comma and multi-word phrase
        v1 = gate.admit(ns, "user", "not cheap, but sovereign and reliable")
        self.assertTrue(v1["admitted"])
        self.assertEqual(v1["category"], "correction")

        v2 = gate.admit(ns, "user", "not on raw price, but on data residency")
        self.assertTrue(v2["admitted"])
        self.assertEqual(v2["category"], "correction")

        # Preference with 3rd-person singular 'prefers'
        v3 = gate.admit(ns, "user", "the CMO prefers sovereign cloud infrastructure")
        self.assertTrue(v3["admitted"])
        self.assertEqual(v3["category"], "preference")

        # Decision with 'lock that in'
        v4 = gate.admit(ns, "user", "lock that in for the Q4 launch")
        self.assertTrue(v4["admitted"])
        self.assertEqual(v4["category"], "decision")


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
