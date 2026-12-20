"""
Integration Tests for Flask REST API Routers
"""

import sys
import json
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.db import database
from app.main import app
from app.agents.base import ACTIVE_AGENTS

class TestAPIRoutes(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        # Protected routes now require the session cookie; the test client persists it.
        self.client.post(
            '/api/login',
            data=json.dumps({"username": "admin", "password": "marketing2026"}),
            content_type='application/json',
        )

    def test_run_requires_auth(self):
        anon = app.test_client()
        res = anon.post('/api/run', data=json.dumps({"goal": "x"}), content_type='application/json')
        self.assertEqual(res.status_code, 401)

    def test_health_check(self):
        res = self.client.get('/api/health')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertEqual(data.get("status"), "healthy")

    def test_run_agent_pipeline(self):
        payload = {
            "goal": f"Position {settings.TARGET_ORGANIZATION} B200 GPU infrastructure for AI enterprises",
            "provider": "gemini-3.8-flash",
            "agent_type": "branding"
        }
        res = self.client.post('/api/run', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(data.get("success"))
        self.assertIn("decision", data)
        self.assertIn("positioning", data)
        self.assertIn(settings.TARGET_ORGANIZATION, data["positioning"]["statement"])

    def test_decision_history_endpoint(self):
        res = self.client.get('/api/history')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertIn("history", data)

    def test_digest_network_endpoint(self):
        """Shape must match what CompetitorNetwork.jsx reads — a contract break here
        renders an empty graph silently (the B3/B4 failure mode)."""
        res = self.client.get('/api/digest/network')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertIn("nodes", data)
        self.assertIn("links", data)
        self.assertIn("total_facts", data)
        hub = next(n for n in data["nodes"] if n["group"] == "us")
        self.assertEqual(hub["id"], settings.TARGET_ORGANIZATION)
        competitor = next(n for n in data["nodes"] if n["group"] == "competitor")
        for key in ("id", "fact_count", "classes", "citations"):
            self.assertIn(key, competitor)
        for key in ("content", "source_url"):
            self.assertIn(key, competitor["citations"][0])

    def test_digest_endpoint(self):
        res = self.client.post(
            '/api/digest', data=json.dumps({"provider": "gemini-3.8-flash"}),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        # Every field the Weekly Digest tab renders.
        for key in ("headline", "executive_summary", "competitor_movements",
                    "recommended_actions", "agent_briefs", "network", "citations",
                    "generated_at"):
            self.assertIn(key, data)
        self.assertEqual(len(data["agent_briefs"]), len(ACTIVE_AGENTS))
        for key in ("agent", "headline", "finding", "confidence"):
            self.assertIn(key, data["agent_briefs"][0])

    def test_digest_requires_auth(self):
        anon = app.test_client()
        self.assertEqual(anon.get('/api/digest/network').status_code, 401)
        self.assertEqual(
            anon.post('/api/digest', data=json.dumps({}), content_type='application/json').status_code,
            401,
        )

class TestChatRoutes(unittest.TestCase):
    """Phase 9 M9.3. Runs on a throwaway DB — these routes write real conversations and
    real memories, which have no business landing in the CMO's actual knowledge base."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._real_path = settings.DB_PATH
        settings.DB_PATH = Path(self._tmp.name) / "api_chat_test.db"
        database.init_db(force=True)
        self.client = app.test_client()
        self.client.post(
            '/api/login',
            data=json.dumps({"username": "admin", "password": "marketing2026"}),
            content_type='application/json',
        )

    def tearDown(self):
        settings.DB_PATH = self._real_path
        database._INITIALIZED = False
        self._tmp.cleanup()

    def _chat(self, **payload):
        return self.client.post('/api/chat', data=json.dumps(payload), content_type='application/json')

    def test_chat_requires_auth(self):
        anon = app.test_client()
        for path in ('/api/chat/threads', '/api/memory'):
            self.assertEqual(anon.get(path).status_code, 401, path)
        self.assertEqual(
            anon.post('/api/chat', data=json.dumps({}), content_type='application/json').status_code,
            401,
        )

    def test_chat_response_shape(self):
        """Every field the chat panel renders — a break here empties the UI silently."""
        res = self._chat(agent="branding", message="How do we position B200 against Nebius?")
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        for key in ("success", "agent", "namespace", "thread_id", "reply", "recall", "memory"):
            self.assertIn(key, data)
        self.assertEqual(data["namespace"], "agent:branding")
        self.assertIn("memories", data["recall"])
        self.assertIn("facts", data["recall"])

    def test_bad_request_is_400_not_500(self):
        self.assertEqual(self._chat(agent="finance", message="hi there").status_code, 400)
        self.assertEqual(self._chat(agent="branding", message="").status_code, 400)
        self.assertEqual(self.client.get('/api/chat/threads?agent=finance').status_code, 400)
        self.assertEqual(self.client.get('/api/chat/thread/nope').status_code, 404)

    def test_threads_and_transcript_are_listed_per_agent(self):
        thread_id = json.loads(self._chat(agent="pr", message="Draft our Yotta line").data)["thread_id"]

        listed = json.loads(self.client.get('/api/chat/threads?agent=pr').data)
        self.assertEqual([t["id"] for t in listed["threads"]], [thread_id])
        self.assertEqual(json.loads(self.client.get('/api/chat/threads?agent=events').data)["threads"], [])

        transcript = json.loads(self.client.get(f'/api/chat/thread/{thread_id}').data)
        self.assertEqual([t["role"] for t in transcript["turns"]], ["user", "agent"])

    def test_memory_endpoint_shows_only_that_agents_memory(self):
        self._chat(agent="branding", message="never frame our pricing as a price war")

        mine = json.loads(self.client.get('/api/memory?agent=branding').data)
        self.assertEqual(mine["namespace"], "agent:branding")
        self.assertTrue(any("price war" in m["content"] for m in mine["memories"]))

        theirs = json.loads(self.client.get('/api/memory?agent=pr').data)
        self.assertEqual(theirs["memories"], [])


class TestTriageRoutes(unittest.TestCase):
    """Phase 9 M9.5. Throwaway DB — same reason as TestChatRoutes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._real_path = settings.DB_PATH
        settings.DB_PATH = Path(self._tmp.name) / "api_triage_test.db"
        database.init_db(force=True)
        self.client = app.test_client()
        self.client.post(
            '/api/login',
            data=json.dumps({"username": "admin", "password": "marketing2026"}),
            content_type='application/json',
        )

    def tearDown(self):
        settings.DB_PATH = self._real_path
        database._INITIALIZED = False
        self._tmp.cleanup()

    def _triage(self, **payload):
        return self.client.post('/api/triage', data=json.dumps(payload),
                                content_type='application/json')

    def test_triage_requires_auth(self):
        anon = app.test_client()
        res = anon.post('/api/triage', data=json.dumps({}), content_type='application/json')
        self.assertEqual(res.status_code, 401)

    def test_triage_response_shape(self):
        res = self._triage(agents=["branding", "pr"], message="How do we answer the Nebius cut?")
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        for key in ("success", "agents", "namespace", "thread_id", "answer",
                    "agreements", "tensions", "recommended_action", "views", "memory"):
            self.assertIn(key, data)
        self.assertEqual(data["namespace"], "triage:branding+pr")
        self.assertEqual([v["agent"] for v in data["views"]], ["branding", "pr"])

    def test_bad_pair_is_400_not_500(self):
        for agents in (["branding"], ["branding", "finance"], ["branding", "branding"]):
            self.assertEqual(self._triage(agents=agents, message="hi there").status_code, 400, agents)
        self.assertEqual(self._triage(agents=["branding", "pr"], message="").status_code, 400)
        self.assertEqual(self.client.get('/api/memory?agents=branding').status_code, 400)

    def test_joint_memory_is_inspectable_without_exposing_either_private_side(self):
        self._triage(agents=["branding", "pr"], message="always cite sovereignty against Nebius")

        joint = json.loads(self.client.get('/api/memory?agents=pr,branding').data)
        self.assertEqual(joint["namespace"], "triage:branding+pr")
        self.assertTrue(any("sovereignty" in m["content"] for m in joint["memories"]))

        for agent in ("branding", "pr"):
            private = json.loads(self.client.get(f'/api/memory?agent={agent}').data)
            self.assertEqual(private["memories"], [], agent)

    def test_triage_threads_are_listed_under_the_pair_not_either_agent(self):
        thread_id = json.loads(
            self._triage(agents=["branding", "pr"], message="How do we answer Nebius?").data
        )["thread_id"]

        joint = json.loads(self.client.get('/api/chat/threads?agents=branding,pr').data)
        self.assertEqual([t["id"] for t in joint["threads"]], [thread_id])
        self.assertEqual(json.loads(self.client.get('/api/chat/threads?agent=branding').data)["threads"], [])


if __name__ == "__main__":
    unittest.main()


import importlib.util
import time
from pathlib import Path
from unittest.mock import patch
import httpx
import pytest
from app.core.auth import create_tenant, create_user
from app.core.config import settings
from app.core.deadlines import ensure_budget, request_deadline
from app.core.exceptions import RequestTimeoutError
from app.core.http_client import post_json
from app.core.idempotency import idempotency_store
from app.core.jobs import job_manager
from app.core.rate_limiter import rate_limiter
from app.core.schemas import (
    ChatOutputSchema,
    ChatTurnSchema,
    DigestResponseSchema,
    ErrorEnvelopeSchema,
    RunResponseSchema,
    TriageOutputSchema,
)
from app.core.security import login_rate_limiter, session_store
from app.db import database
from app.main import app
from app.services.llm_service import LLMService
import sqlite3
from app.core.config import Settings, settings
from app.core.rate_limiter import RateLimiter, rate_limiter
from app.main import TrustedProxyFix, app
import json
from app.db.grounded_seed import seed_grounded_knowledge
from app.memory import store
from app.core.exceptions import UpstreamProviderError, UpstreamRateLimitError
from unittest.mock import patch, MagicMock
from app.core.rate_limiter import rate_limiter, RateLimiter
from app.core.security import session_store, login_rate_limiter, validate_prompt
from app.db.database import get_all_decisions, get_connection
from app.memory.graph import rebuild_corpus_graph
from app.graph.chat import _history_block


def _login(client, username=None, password=None, tenant=None):
    payload = {
        "username": username or settings.ADMIN_USER,
        "password": password or settings.ADMIN_PASSWORD,
    }
    if tenant:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


@pytest.fixture
def workflow_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "repairs.db")
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 25)
    database.reset_db_state()
    database.init_db(force=True)
    seed_grounded_knowledge()
    client = app.test_client()
    assert client.post("/api/login", json={
        "username": settings.ADMIN_USER, "password": settings.ADMIN_PASSWORD,
    }).status_code == 200
    yield client
    database.reset_db_state()


def test_unified_error_envelope_request_id_and_http_status_boundaries():
    client = app.test_client()

    # 401 anonymous
    r401 = client.get("/api/history", headers={"X-Request-Id": "req-trace-123"})
    assert r401.status_code == 401
    assert r401.headers.get("X-Request-Id") == "req-trace-123"
    env401 = ErrorEnvelopeSchema.model_validate(r401.get_json())
    assert env401.status == 401 and env401.request_id == "req-trace-123"

    assert _login(client).status_code == 200

    # 404 on unknown /api/* route must be JSON (never Werkzeug HTML)
    r404 = client.get("/api/does-not-exist")
    assert r404.status_code == 404
    assert r404.is_json
    env404 = ErrorEnvelopeSchema.model_validate(r404.get_json())
    assert env404.error == "not_found" and env404.status == 404 and env404.request_id

    # 405 on wrong method for /api/* must be JSON
    r405 = client.delete("/api/history")
    assert r405.status_code == 405
    assert r405.is_json
    env405 = ErrorEnvelopeSchema.model_validate(r405.get_json())
    assert env405.error == "method_not_allowed" and env405.status == 405

    # 415 on non-JSON body
    r415 = client.post("/api/run", data="goal=hello", content_type="text/plain")
    assert r415.status_code == 415
    env415 = ErrorEnvelopeSchema.model_validate(r415.get_json())
    assert env415.error == "unsupported_media_type" and env415.status == 415

    # 500 must NEVER leak raw internal exception text
    with patch("app.main.swarm_engine.run", side_effect=RuntimeError("SECRET_INTERNAL_DB_PATH_LEAK")):
        r500 = client.post("/api/run", json={"goal": "Trigger unexpected error"})
    assert r500.status_code == 500
    body500 = r500.get_json()
    env500 = ErrorEnvelopeSchema.model_validate(body500)
    assert env500.error == "internal_error"
    assert "SECRET_INTERNAL_DB_PATH_LEAK" not in str(body500)


def test_idempotency_key_replays_without_double_quota_and_rejects_mismatch():
    client = app.test_client()
    assert _login(client).status_code == 200

    headers = {"Idempotency-Key": "idem-run-001"}
    first = client.post("/api/v1/runs", json={"goal": "Position B200 fleet"}, headers=headers)
    assert first.status_code == 200
    assert first.headers.get("X-Idempotent-Replayed") is None
    dec_id_1 = first.get_json()["decision"]["id"]
    actions_after_1 = sum(len(v) for v in rate_limiter._visitor_daily_actions.values())
    assert actions_after_1 == 1

    # Exact replay: same decision ID, zero additional visitor quota consumed
    replay = client.post("/api/v1/runs", json={"goal": "Position B200 fleet"}, headers=headers)
    assert replay.status_code == 200
    assert replay.headers.get("X-Idempotent-Replayed") == "true"
    assert replay.get_json()["decision"]["id"] == dec_id_1
    actions_after_2 = sum(len(v) for v in rate_limiter._visitor_daily_actions.values())
    assert actions_after_2 == 1

    # Same key with different payload -> 409 Conflict
    mismatch = client.post("/api/v1/runs", json={"goal": "Different goal"}, headers=headers)
    assert mismatch.status_code == 409
    assert mismatch.get_json()["error"] == "conflict"

    # Failed execution aborts key so subsequent retry with same key succeeds
    retry_headers = {"Idempotency-Key": "idem-retry-002"}
    with patch("app.main.swarm_engine.run", side_effect=RuntimeError("transient")):
        failed = client.post("/api/v1/runs", json={"goal": "Retryable goal"}, headers=retry_headers)
        assert failed.status_code == 500
    succeeded = client.post("/api/v1/runs", json={"goal": "Retryable goal"}, headers=retry_headers)
    assert succeeded.status_code == 200


def test_v1_strict_request_schemas_forbid_unknown_fields_and_validate_outputs(monkeypatch):
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 20)
    monkeypatch.setattr(settings, "IP_DAILY_LIMIT", 50)
    monkeypatch.setattr(settings, "ENFORCE_CSRF", None)
    client = app.test_client()
    assert _login(client).status_code == 200

    # Typo 'agent' instead of 'agent_type' on /api/v1/runs must fail 400 (never silently run branding)
    bad = client.post("/api/v1/runs", json={"agent": "pr", "goal": "Launch campaign", "secret_field": "TOP_SECRET_123"})
    assert bad.status_code == 400
    err = bad.get_json()
    assert err["error"] == "invalid_request"
    assert isinstance(err.get("details"), list) and len(err["details"]) >= 1
    assert "TOP_SECRET_123" not in str(err)

    # Valid v1 responses match their outgoing schemas cleanly
    run_res = client.post("/api/v1/runs", json={"agent_type": "pr", "goal": "Launch campaign"})
    assert run_res.status_code == 200
    RunResponseSchema.model_validate(run_res.get_json())

    chat_res = client.post("/api/v1/chat", json={"agent": "branding", "message": "How do we frame reliability?"})
    assert chat_res.status_code == 200
    ChatOutputSchema.model_validate(chat_res.get_json())

    triage_res = client.post("/api/v1/triage", json={"agents": ["branding", "pr"], "message": "Align launch"})
    assert triage_res.status_code == 200
    TriageOutputSchema.model_validate(triage_res.get_json())

    digest_res = client.post("/api/v1/digest", json={})
    assert digest_res.status_code == 200
    DigestResponseSchema.model_validate(digest_res.get_json())

    # ChatTurnSchema aligns with store.get_turns() shape
    tid = chat_res.get_json()["thread_id"]
    turns = client.get(f"/api/chat/thread/{tid}").get_json()["turns"]
    assert len(turns) >= 2
    for t in turns:
        ChatTurnSchema.model_validate(t)


def test_history_pagination_ascii_validation_and_slim_payload():
    client = app.test_client()
    assert _login(client).status_code == 200

    # Non-ASCII superscript digit '²' and negative/zero limits must return 400 (never 500)
    assert client.get("/api/history?limit=²").status_code == 400
    assert client.get("/api/history?offset=²").status_code == 400
    assert client.get("/api/history?limit=0").status_code == 400
    assert client.get("/api/history?limit=-5").status_code == 400

    for i in range(3):
        assert client.post("/api/run", json={"goal": f"Goal {i}"}).status_code == 200

    page1 = client.get("/api/history?limit=2&offset=0").get_json()
    assert page1["total"] == 3
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    assert page1["has_more"] is True
    assert page1["next_offset"] == 2
    assert len(page1["history"]) == 2
    # Slim summary: result blob is not hydrated in list response, result_available is True
    assert all(item["result"] is None and item["result_available"] is True for item in page1["history"])

    page2 = client.get("/api/history?limit=2&offset=2").get_json()
    assert len(page2["history"]) == 1
    assert page2["has_more"] is False
    assert page2["next_offset"] is None


def test_export_markdown_is_authoritative_and_tenant_scoped():
    create_tenant("acme", name="Acme Corp", industry="Cloud", tenant_id="acme")
    create_user("acme_admin", "AcmePass!2026", role="admin", tenant_id="acme")

    c_default = app.test_client()
    assert _login(c_default).status_code == 200
    run_data = c_default.post("/api/run", json={"goal": "Default tenant secret goal"}).get_json()
    dec_id = run_data["decision"]["id"]

    # Missing ID -> 400
    assert c_default.post("/api/export/markdown", json={}).status_code == 400
    # Unknown ID -> 404
    assert c_default.post("/api/export/markdown", json={"decision_id": "does-not-exist"}).status_code == 404

    # Forged client text is ignored; stored DB goal is exported
    res = c_default.post(
        "/api/export/markdown",
        json={
            "decision_id": dec_id,
            "goalStatement": "FORGED GOAL",
            "decision": {"selected_option": "FORGED OPTION", "rationale": "FORGED RATIONALE"},
        },
    )
    assert res.status_code == 200
    md = res.get_data(as_text=True)
    assert "Default tenant secret goal" in md
    assert "FORGED GOAL" not in md
    assert "FORGED OPTION" not in md

    # Cross-tenant export must return 404
    c_acme = app.test_client()
    assert _login(c_acme, "acme_admin", "AcmePass!2026", tenant="acme").status_code == 200
    assert c_acme.post("/api/export/markdown", json={"decision_id": dec_id}).status_code == 404


def exercise_workflows(client):
    """Login, all five specialists, persistent chat, pair synthesis, digest, export."""
    assert client.get("/api/me").get_json()["authenticated"] is True
    assert client.get("/api/health").get_json()["database"] == "connected"
    runs = []
    for agent in ("branding", "pr", "social", "product_marketing", "events"):
        response = client.post("/api/run", json={
            "agent_type": agent, "goal": "Position B200 against Nebius pricing",
        })
        assert response.status_code == 200, response.get_json()
        run = response.get_json()
        assert run["success"] and run["decision"]["id"]
        assert run["positioning"]["statement"]
        runs.append(run)
    first = client.post("/api/chat", json={
        "agent": "branding", "message": "Always lead B200 messaging with reliability",
    })
    assert first.status_code == 200, first.get_json()
    thread = first.get_json()["thread_id"]
    second = client.post("/api/chat", json={
        "agent": "branding", "message": "What B200 messaging should we use?",
        "thread_id": thread,
    })
    assert second.status_code == 200, second.get_json()
    assert len(client.get(f"/api/chat/thread/{thread}").get_json()["turns"]) == 4
    triage = client.post("/api/triage", json={
        "agents": ["branding", "pr"], "message": "Compare B200 positioning against Nebius",
    })
    assert triage.status_code == 200, triage.get_json()
    assert len(triage.get_json()["views"]) == 2
    digest = client.post("/api/digest", json={})
    assert digest.status_code == 200, digest.get_json()
    assert len(digest.get_json()["agent_briefs"]) == 5
    assert digest.get_json()["citations"]
    assert client.get("/api/digest/network").get_json()["total_facts"] > 0
    export = client.post("/api/export/markdown", json=runs[0])
    assert export.status_code == 200 and "# Positioning" in export.get_data(as_text=True)
    history = client.get("/api/history").get_json()["history"]
    assert {r["decision"]["id"] for r in runs} <= {r["id"] for r in history}
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/history").status_code == 401
    return runs


def provider_response(**changes):
    data = {
        "modelVersion": "gemini-3.8-flash-version-test",
        "candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"thought": True, "text": "private reasoning"}, {"text": "public answer"},
        ]}}],
        "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 5,
                          "thoughtsTokenCount": 3, "totalTokenCount": 28},
    }
    data.update(changes)
    return httpx.Response(200, json=data)


@pytest.mark.parametrize("namespace", ["agent:branding", "triage:branding+social"])
def test_fix_1_foreign_transcript_rejected(workflow_client, namespace):
    thread = store.create_thread(namespace, "Private conversation")
    store.add_turn(thread, "user", "private-sentinel-must-not-enter-pr")
    before = store.get_turns(thread)
    with patch("app.graph.chat.LLMService.generate") as generate:
        response = workflow_client.post("/api/chat", json={
            "agent": "pr", "message": "Draft the announcement", "thread_id": thread,
        })
    assert response.status_code == 400
    generate.assert_not_called()
    assert store.get_turns(thread) == before


def test_fix_1_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


@pytest.mark.parametrize("output", ["not JSON", "```", "{}", json.dumps({
    "selected_option": "Option", "statement": "", "rationale": "Reason",
    "risks": "None", "confidence": "High",
})])
def test_fix_2_invalid_generation_is_not_a_strategy(workflow_client, output):
    before = database.get_all_decisions()
    with patch("app.agents.base.LLMService.generate", return_value={
        "text": output, "source": "live", "model_used": "controlled-test-model",
    }):
        response = workflow_client.post("/api/run", json={"goal": "Position B200"})
    assert response.status_code == 502
    assert database.get_all_decisions() == before


def test_fix_2_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


def test_fix_3_review_is_authenticated_persistent_and_decision_bound(workflow_client):
    from app.core.auth import create_user

    first = workflow_client.post("/api/run", json={"goal": "Avoid a price war"}).get_json()
    decision_id = first["decision"]["id"]
    url = f"/api/decisions/{decision_id}/review"
    assert app.test_client().post(url, json={"status": "approved"}).status_code == 401
    # Maker-checker: creator cannot self-approve their own escalated run.
    assert workflow_client.post(url, json={"status": "approved", "reason": "Self review"}).status_code == 403

    create_user("cmo_approver", "ApproverPass!2026", role="cmo_reviewer")
    reviewer_client = app.test_client()
    assert reviewer_client.post("/api/login", json={
        "username": "cmo_approver", "password": "ApproverPass!2026",
    }).status_code == 200
    reviewed = reviewer_client.post(url, json={"status": "approved", "reason": "Reviewed the evidence"})
    assert reviewed.status_code == 200
    row = reviewer_client.get(f"/api/decisions/{decision_id}").get_json()["decision"]
    assert row["review_status"] == "approved"
    assert row["reviewed_by"] == "cmo_approver" and row["reviewed_at"]
    assert row["escalated"]  # Approval does not erase the original risk signal.
    assert row["reviews"][0]["reason"] == "Reviewed the evidence"
    # Once real DB users exist, the bootstrap fallback session is invalidated (401).
    assert workflow_client.post("/api/run", json={"goal": "New B200 strategy"}).status_code == 401
    second = reviewer_client.post("/api/run", json={"goal": "New B200 strategy"}).get_json()
    other = reviewer_client.get(f"/api/decisions/{second['decision']['id']}").get_json()["decision"]
    assert other["review_status"] == "pending" and other["reviewed_by"] is None
    assert reviewer_client.post(url, json={"status": "invalid"}).status_code == 400
    assert reviewer_client.post("/api/decisions/missing/review", json={"status": "approved"}).status_code == 404


def test_fix_3_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


def test_fix_4_original_result_survives_history_reload(workflow_client):
    run = workflow_client.post("/api/run", json={"goal": "Position B200 against Nebius"}).get_json()
    row = workflow_client.get(f"/api/decisions/{run['decision']['id']}").get_json()["decision"]
    assert row["workflow_type"] == "run"
    assert row["result_available"] is True
    assert row["result"] == run
    assert row["result"]["positioning"]["statement"] != row["selected_option"]
    assert isinstance(row["result"]["knowledge_units"], list)
    history = workflow_client.get("/api/history").get_json()["history"]
    entry = next(r for r in history if r["id"] == row["id"])
    assert entry["result_available"] is True
    assert entry["result"] is None
    reloaded = workflow_client.get(f"/api/decisions/{entry['id']}").get_json()["decision"]
    assert reloaded["result"] == run


def test_fix_4_snapshot_redaction_preserves_quoted_json(workflow_client):
    response = workflow_client.post("/api/run", json={
        "goal": 'B200 comparison with https://example.com/?key=offline-test-value" quoted text',
    })
    assert response.status_code == 200
    decision_id = response.get_json()["decision"]["id"]
    restored = workflow_client.get(f"/api/decisions/{decision_id}")
    assert restored.status_code == 200
    snapshot = restored.get_json()["decision"]["result"]
    assert "offline-test-value" not in json.dumps(snapshot)
    assert 'REDACTED" quoted text' in snapshot["goalStatement"]


def test_fix_4_persistence_failure_is_not_success(workflow_client):
    with patch("app.graph.workflow.save_decision", side_effect=OSError("controlled persistence failure")):
        response = workflow_client.post("/api/run", json={"goal": "Position B200"})
    assert response.status_code == 503
    assert "decision" not in response.get_json()


def test_fix_4_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


@pytest.mark.parametrize("path,payload,kind", [
    ("/api/chat", {"agent": "branding", "message": "What is B200?"}, "chat"),
    ("/api/triage", {"agents": ["branding", "pr"], "message": "Compare B200"}, "triage"),
])
def test_fix_4_other_workflows_keep_original_results(workflow_client, path, payload, kind):
    result = workflow_client.post(path, json=payload).get_json()
    row = database.get_decision(result["decision_id"])
    assert row["workflow_type"] == kind and row["result"] == result


def test_fix_4_legacy_migration_does_not_invent_lost_output(workflow_client, tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE decisions (id TEXT PRIMARY KEY, goal_statement TEXT,
            selected_option TEXT, confidence TEXT, escalated INTEGER,
            reasoning_source TEXT, rationale TEXT, risks TEXT, created_at TEXT);
            INSERT INTO decisions VALUES ('old', 'Goal', 'Title', 'High', 0,
            'legacy', 'Reason', 'None', '2026-01-01');
        """)
    monkeypatch.setattr(settings, "DB_PATH", path)
    database.init_db(force=True)
    database.init_db(force=True)
    row = database.get_decision("old")
    assert row["selected_option"] == "Title" and row["created_at"] == "2026-01-01"
    assert row["workflow_type"] == "legacy" and row["result"] is None
    assert row["result_available"] is False


def test_fix_5_real_workflows_use_expansion(workflow_client):
    run = workflow_client.post("/api/run", json={"goal": "Hopper"}).get_json()
    assert run["metrics"]["facts_retrieved"] > 0
    chat = workflow_client.post("/api/chat", json={"message": "Hopper"}).get_json()
    assert chat["recall"]["facts"]
    triage = workflow_client.post("/api/triage", json={
        "agents": ["branding", "pr"], "message": "Hopper",
    }).get_json()
    assert all(v["recall"]["facts"] for v in triage["views"])


def test_fix_5_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


def test_fix_5_baseline_can_still_be_selected(workflow_client, monkeypatch):
    monkeypatch.setattr(settings, "RETRIEVAL_EXPAND_TAXONOMY", False)
    chat = workflow_client.post("/api/chat", json={"message": "Hopper"}).get_json()
    assert chat["recall"]["facts"] == []


@pytest.mark.parametrize("path,payload", [
    ("/api/run", {"goal": ["wrong type"]}),
    ("/api/run", ["not an object"]),
    ("/api/chat", {"message": {"wrong": "type"}}),
    ("/api/triage", {"message": "Question", "agents": [1, 2]}),
    ("/api/triage", {"message": "Question", "agents": "branding,pr"}),
    ("/api/login", {"username": ["wrong type"], "password": "unused"}),
    ("/api/digest", ["not an object"]),
    ("/api/export/markdown", {"decision": ["wrong type"]}),
])
def test_fix_6_invalid_requests_are_client_errors(workflow_client, path, payload):
    before = database.get_all_decisions()
    with patch("app.services.llm_service.LLMService.generate") as generate:
        response = workflow_client.post(path, json=payload)
    assert response.status_code == 400
    assert response.is_json
    generate.assert_not_called()
    assert database.get_all_decisions() == before


def test_fix_6_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


def test_fix_7_mock_does_not_invent_provider_measurements(workflow_client):
    run = workflow_client.post("/api/run", json={"goal": "B200"}).get_json()
    metrics = run["metrics"]
    assert metrics["source"] == "mock"
    assert metrics["attempts"] == 0
    assert metrics["latency_ms"] is None
    assert metrics["total_tokens"] is None
    assert metrics["prompt_tokens"] is None
    assert metrics["model"] == "mock-fallback"
    assert run["decision"]["reasoning_source"].endswith(":mock-fallback")
    saved = database.get_decision(run["decision"]["id"])
    assert saved["attempts"] == 0 and saved["prompt_tokens"] is None


def test_fix_7_retry_uses_same_model_when_no_backup_configured(workflow_client, monkeypatch):
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "")
    calls = []

    def respond(url, payload, *, headers=None, timeout=30.0, **kwargs):
        calls.append(url)
        if len(calls) < 3:
            return httpx.Response(503, text="Busy")
        return provider_response()

    with patch("app.services.llm_service.post_json", side_effect=respond), patch("time.sleep") as sleep:
        result = LLMService.generate("system", "goal", api_key="test-key")
    assert len(set(calls)) == 1 and "gemini-3.8-flash:" in calls[0]
    assert [c.args[0] for c in sleep.call_args_list] == [2, 4]
    assert len(rate_limiter._global_gemini_calls) == 3
    assert result["attempts"] == 3
    assert result["model"] == "gemini-3.8-flash-version-test"
    assert result["fallback_used"] is False
    assert result["text"] == "public answer"
    assert result["tokens"] == 28
    assert result["finish_reason"] == "STOP"


def test_default_backup_model_is_gemini_3_5_flash_lite():
    assert settings.FALLBACK_MODEL == "gemini-3.5-flash-lite"


@pytest.mark.parametrize("failure_kind", ["http_503", "http_404", "timeout"])
def test_backup_model_serves_when_default_model_fails(workflow_client, monkeypatch, failure_kind):
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "gemini-3.5-flash-lite")
    calls = []

    def respond(url, payload, *, headers=None, timeout=30.0, **kwargs):
        calls.append(url)
        if "gemini-3.8-flash:" in url:
            if failure_kind == "http_503":
                return httpx.Response(503, text="Busy")
            if failure_kind == "http_404":
                return httpx.Response(404, text="Retired")
            raise httpx.ReadTimeout("read timed out")
        return provider_response()

    with patch("app.services.llm_service.post_json", side_effect=respond), patch("time.sleep") as sleep:
        result = LLMService.generate("system", "goal", api_key="test-key")
    assert "gemini-3.8-flash:" in calls[0] and "gemini-3.5-flash-lite:" in calls[1]
    assert len(calls) == 2
    sleep.assert_not_called()
    assert len(rate_limiter._global_gemini_calls) == 2
    assert result["fallback_used"] is True
    assert result["requested_model"] == "gemini-3.8-flash"
    assert result["attempts"] == 2


def test_backup_model_failure_still_returns_upstream_error(workflow_client, monkeypatch):
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "gemini-3.5-flash-lite")
    calls = []

    def respond(url, payload, *, headers=None, timeout=30.0, **kwargs):
        calls.append(url)
        return httpx.Response(503, text="Busy")

    with patch("app.services.llm_service.post_json", side_effect=respond), patch("time.sleep"):
        with pytest.raises(UpstreamProviderError):
            LLMService.generate("system", "goal", api_key="test-key")
    assert len(calls) == 3
    assert "gemini-3.8-flash:" in calls[0]
    assert all("gemini-3.5-flash-lite:" in c for c in calls[1:])


def test_billing_error_does_not_switch_models(workflow_client, monkeypatch):
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "gemini-3.5-flash-lite")
    with patch("app.services.llm_service.post_json", return_value=httpx.Response(402, text="Credits depleted")) as call, patch("time.sleep"):
        with pytest.raises(UpstreamProviderError):
            LLMService.generate("system", "goal", api_key="test-key")
    assert call.call_count == 1


def test_fix_7_rate_limit_does_not_switch_models(workflow_client):
    resp = httpx.Response(429, headers={"Retry-After": "37"}, text="Quota")
    with patch("app.services.llm_service.post_json", return_value=resp) as call, patch("time.sleep") as sleep:
        with pytest.raises(UpstreamRateLimitError) as exc:
            LLMService.generate("system", "goal", api_key="test-key")
    assert exc.value.retry_after == 37
    assert call.call_count == 1
    sleep.assert_not_called()
    assert len(rate_limiter._global_gemini_calls) == 1


@pytest.mark.parametrize("finish,parts", [
    ("MAX_TOKENS", [{"text": "partial"}]),
    ("SAFETY", []), ("STOP", []), (None, [{"text": "unverified completion"}]),
])
def test_fix_7_incomplete_provider_output_is_rejected(workflow_client, finish, parts):
    with patch("app.services.llm_service.post_json", return_value=provider_response(candidates=[{
        "finishReason": finish, "content": {"parts": parts},
    }])) as call:
        with pytest.raises(UpstreamProviderError):
            LLMService.generate("system", "goal", api_key="test-key")
    assert call.call_count == 1


def test_fix_7_missing_usage_and_model_are_unknown(workflow_client):
    with patch("app.services.llm_service.post_json", return_value=provider_response(modelVersion=None, usageMetadata={})):
        result = LLMService.generate("system", "goal", api_key="test-key")
    assert result["model"] == "unknown"
    assert result["served_model_verified"] is False
    assert result["prompt_tokens"] is None and result["tokens"] is None


@pytest.mark.parametrize("path,payload,calls", [
    ("/api/chat", {"message": "B200"}, 1),
    ("/api/triage", {"message": "B200", "agents": ["branding", "pr"]}, 3),
    ("/api/digest", {}, 6),
])
def test_fix_7_all_workflows_report_actual_execution(workflow_client, path, payload, calls):
    response = workflow_client.post(path, json=payload)
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["metrics"]["source"] == "mock"
    assert data["metrics"]["attempts"] == 0
    assert data["metrics"]["total_tokens"] is None
    assert len(data["metrics"]["calls"]) == calls
    assert "quota reached" not in data.get("notice", "").lower()
    if "decision_id" in data:
        saved = database.get_decision(data["decision_id"])
        assert saved["source"] == "mock" and saved["attempts"] == 0
        assert saved["reasoning_source"].endswith(":mock-fallback")
        assert saved["result"]["metrics"] == data["metrics"]


def test_fix_7_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


@pytest.mark.parametrize("path,payload,call_count", [
    ("/api/run", {"goal": "B200"}, 1),
    ("/api/chat", {"message": "B200"}, 1),
    ("/api/triage", {"message": "B200", "agents": ["branding", "pr"]}, 3),
    ("/api/digest", {}, 6),
])
def test_fix_7_live_contract_and_exact_capacity(workflow_client, monkeypatch, path, payload, call_count):
    """Parallel workers must consume the reservation captured at the request boundary."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "offline-test-key")
    monkeypatch.setattr(rate_limiter, "_host_daily_limit", call_count)

    def respond(url, body, *, headers=None, timeout=30.0, **kwargs):
        prompt = body["contents"][0]["parts"][0]["text"]
        answer = "Use reliable B200 positioning."
        if "THE TWO VIEWS:" in prompt:
            answer = json.dumps({"answer": "Branding and PR agree on reliability.", "agreements": [],
                                 "tensions": [], "recommended_action": "Review the positioning."})
        elif "Produce the CMO digest." in prompt:
            answer = json.dumps({"headline": "Rival positioning", "executive_summary": "Review B200 rivals.",
                                 "competitor_movements": [], "recommended_actions": []})
        elif "Formulate the strategy for your domain." in prompt:
            answer = json.dumps({"selected_option": "Reliability", "statement": answer,
                                 "rationale": "Grounded comparison", "risks": "Price pressure", "confidence": "Medium"})
        return provider_response(candidates=[{"finishReason": "STOP", "content": {"parts": [{"text": answer}]}}])

    with patch("app.services.llm_service.post_json", side_effect=respond) as calls:
        response = workflow_client.post(path, json=payload)
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert calls.call_count == call_count
    assert len(rate_limiter._global_gemini_calls) == call_count
    assert not rate_limiter._active_reservations
    assert data["metrics"]["source"] == "live"
    assert data["metrics"]["model"] == "gemini-3.8-flash-version-test"
    assert data["metrics"]["total_tokens"] == 28 * call_count
    assert data["metrics"]["fallback_used"] is False
    decision_id = data.get("decision_id") or data.get("decision", {}).get("id")
    if decision_id:
        saved = database.get_decision(decision_id)
        assert saved["total_tokens"] == data["metrics"]["total_tokens"]
        assert saved["model"] == data["metrics"]["model"]
        assert saved["result"]["metrics"] == data["metrics"]


@pytest.mark.parametrize("creator,url", [
    ("grounded_crawler", None), ("grounded_crawler", ""),
    ("grounded_crawler", "   "), ("grounded_crawler", "not-a-url"),
    ("grounded_crawler", "javascript:alert(1)"), ("grounded_crawler", "https://"),
    ("grounded_crawler", "https://bad host.invalid/path"),
    ("branding_agent", "https://example.com"), ("system", "https://example.com"),
])
def test_fix_8_only_valid_crawler_sources_can_ground_answers(workflow_client, creator, url):
    if creator == "grounded_crawler":
        with pytest.raises(ValueError):
            database.save_knowledge_unit(
                id_str="untrusted-source-sentinel", k_class="pricing", confidence="high",
                content="B200 Nebius untrusted-source-sentinel", organization="Sentinel Rival",
                source_url=url, enriched_by=creator,
            )
        conn = database.get_connection()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO knowledge_units (id, tenant_id, organization, knowledge_class, confidence, content, source_url, enriched_by) "
                    "VALUES (?, 'default', ?, ?, ?, ?, ?, ?)",
                    ("untrusted-source-sentinel", "Sentinel Rival", "pricing", "high", "B200 Nebius untrusted-source-sentinel", url, creator),
                )
        finally:
            conn.close()
    else:
        database.save_knowledge_unit(
            id_str="untrusted-source-sentinel", k_class="pricing", confidence="high",
            content="B200 Nebius untrusted-source-sentinel", organization="Sentinel Rival",
            source_url=url, enriched_by=creator,
        )
    assert any(f["id"] == "untrusted-source-sentinel" for f in database.search_knowledge_units("sentinel"))
    for query in ("", "sentinel"):
        assert not any(f["id"] == "untrusted-source-sentinel" for f in database.search_knowledge_units(query, sourced_only=True))
    assert not any(f["id"] == "untrusted-source-sentinel" for f in database.get_competitor_facts())
    if url and url.startswith("https://"):
        from app.eval.graders import CodeGrader
        assert CodeGrader.check_valid_citations({"citations": [url]})[0] is False
    run = workflow_client.post("/api/run", json={"goal": "sentinel"}).get_json()
    assert run["metrics"]["facts_retrieved"] == 0
    chat = workflow_client.post("/api/chat", json={"message": "sentinel"}).get_json()
    assert chat["recall"]["facts"] == []
    triage = workflow_client.post("/api/triage", json={"message": "sentinel", "agents": ["branding", "pr"]}).get_json()
    assert all(v["recall"]["facts"] == [] for v in triage["views"])
    digest = workflow_client.post("/api/digest", json={}).get_json()
    assert not any(c["organization"] == "Sentinel Rival" for c in digest["citations"])


def test_fix_8_valid_source_remains_retrievable(workflow_client):
    database.save_knowledge_unit(
        id_str="valid-source-sentinel", k_class="pricing", confidence="high",
        content="trusted sentinel content", organization="Sentinel Rival",
        source_url="https://example.com/research", enriched_by="grounded_crawler",
    )
    assert [f["id"] for f in database.search_knowledge_units("sentinel", sourced_only=True)] == ["valid-source-sentinel"]
    assert any(f["id"] == "valid-source-sentinel" for f in database.get_competitor_facts())


def test_fix_8_full_workflow(workflow_client):
    exercise_workflows(workflow_client)


def test_fix_9_combined_workflow_and_review_reload(workflow_client):
    """The ninth pass combines all product workflows with durable review and isolation."""
    from app.core.auth import create_user

    runs = exercise_workflows(workflow_client)
    create_user("cmo_reviewer_9", "ReviewerPass9!2026", role="cmo_reviewer")
    assert workflow_client.post("/api/login", json={
        "username": "cmo_reviewer_9", "password": "ReviewerPass9!2026",
    }).status_code == 200
    decision_id = runs[0]["decision"]["id"]
    reviewed = workflow_client.post(f"/api/decisions/{decision_id}/review", json={
        "status": "approved", "reason": "Reviewed the combined workflow evidence",
    })
    assert reviewed.status_code == 200
    assert workflow_client.post("/api/logout").status_code == 200
    reloaded_client = app.test_client()
    assert reloaded_client.post("/api/login", json={
        "username": "cmo_reviewer_9", "password": "ReviewerPass9!2026",
    }).status_code == 200
    record = reloaded_client.get(f"/api/decisions/{decision_id}").get_json()["decision"]
    assert record["result"] == runs[0]
    assert record["review_status"] == "approved" and len(record["reviews"]) == 1
    other = reloaded_client.get(f"/api/decisions/{runs[1]['decision']['id']}").get_json()["decision"]
    assert other["review_status"] == "pending"
    assert other["result"]["metrics"]["source"] == "mock"
    assert other["result"]["metrics"]["total_tokens"] is None
    foreign = store.create_thread("agent:branding", "Private")
    store.add_turn(foreign, "user", "private-sentinel")
    with patch("app.services.llm_service.LLMService.generate") as generate:
        rejected = reloaded_client.post("/api/chat", json={
            "agent": "pr", "thread_id": foreign, "message": "Continue",
        })
        assert rejected.status_code == 400
        assert reloaded_client.post("/api/run", json={"goal": {"wrong": "type"}}).status_code == 400
        generate.assert_not_called()
    assert not rate_limiter._active_reservations


def test_fix_9_console_direct_navigation(workflow_client, tmp_path, monkeypatch):
    """Use a minimal build artifact to verify Flask's SPA routing independently."""
    import importlib
    main = importlib.import_module("app.main")
    (tmp_path / "index.html").write_text("<html>console-routing-sentinel</html>")
    monkeypatch.setattr(main, "FRONTEND_DIST", tmp_path)
    for route in ("/console", "/console/", "/console/history"):
        response = workflow_client.get(route)
        assert response.status_code == 200
        assert "console-routing-sentinel" in response.get_data(as_text=True)
    assert workflow_client.get("/api/not-a-real-endpoint").status_code == 404


def test_fix_9_concurrent_legacy_schema_upgrade(tmp_path, monkeypatch):
    """Workers starting together must preserve old results and agree on new columns."""
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "concurrent-upgrade.db")
    with sqlite3.connect(settings.DB_PATH) as conn:
        conn.execute("""CREATE TABLE decisions (
            id TEXT PRIMARY KEY, goal_statement TEXT, selected_option TEXT,
            confidence TEXT, escalated INTEGER, reasoning_source TEXT,
            rationale TEXT, risks TEXT, created_at TEXT
        )""")
        conn.execute("INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            "legacy-parallel", "Old goal", "Old title", "High", 0, "old", "Old rationale", "Old risks", "2026-01-01",
        ))
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: database.init_db(force=True), range(8)))
        saved = database.get_decision("legacy-parallel")
        assert saved["goal_statement"] == "Old goal"
        assert saved["workflow_type"] == "legacy" and saved["result"] is None
        assert saved["reviews"] == [] and saved["review_status"] == "unreviewed"
    finally:
        database.reset_db_state()


def test_markdown_export_with_hostile_filename_characters():
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    hostile_payload = {
        "decision": {
            "id": "exploit\r\nInjected-Header: evil\r\n\r\n<script>alert(1)</script>",
            "selected_option": "Secure Strategy",
            "confidence": "High",
            "rationale": "Test security",
            "risks": "None",
        },
        "goalStatement": "Security testing",
    }
    res = client.post(
        "/api/export/markdown",
        data=json.dumps(hostile_payload),
        content_type="application/json",
    )
    # Authoritative DB export rejects unknown/hostile decision IDs with 404 and zero CRLF injection
    assert res.status_code == 404
    content_disp = res.headers.get("Content-Disposition", "")
    assert "\r" not in content_disp
    assert "\n" not in content_disp
    assert "Injected-Header" not in res.headers


def test_markdown_export_null_payload_resilience():
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # Malformed / null payload without decision_id must return 400 (never 500 AttributeError)
    res = client.post(
        "/api/export/markdown",
        data=json.dumps({"decision": None, "positioning": None}),
        content_type="application/json",
    )
    assert res.status_code == 400


def test_production_provider_failure_is_visibly_reported_not_disguised(monkeypatch):
    import httpx

    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    # Configure production API key
    prod_key = "AIza" + "SyProductionTestKey123"
    monkeypatch.setattr(settings, "GEMINI_API_KEY", prod_key)

    with patch("app.services.llm_service.post_json", return_value=httpx.Response(503, text="Service Unavailable")), patch("time.sleep"):
        res = client.post(
            "/api/run",
            data=json.dumps({"goal": "Position Vanguard against rivals"}),
            content_type="application/json",
        )
        # Production provider failure must return HTTP 502/503 visibly, NOT 200 with fake fallback strategy
        assert res.status_code in (500, 502, 503)
        data = res.get_json()
        assert prod_key not in str(data)


def test_typed_upstream_429_mapped_to_http_429(monkeypatch):
    import httpx
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-live-key")

    resp_429 = httpx.Response(429, headers={"Retry-After": "45"}, text="Rate limit exceeded")
    with patch("app.services.llm_service.post_json", return_value=resp_429):
        res = client.post(
            "/api/run",
            data=json.dumps({"goal": "Test upstream rate limit"}),
            content_type="application/json",
        )
        assert res.status_code == 429
        assert res.headers.get("Retry-After") == "45"
        data = res.get_json()
        assert "Quota reached" in str(data)


def test_typed_upstream_502_mapped_to_http_502(monkeypatch):
    import httpx
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-live-key")

    with patch("app.services.llm_service.post_json", return_value=httpx.Response(500, text="Internal Provider Error")):
        res = client.post(
            "/api/run",
            data=json.dumps({"goal": "Test upstream provider error"}),
            content_type="application/json",
        )
        assert res.status_code == 502
        data = res.get_json()
        assert data["error"] == "upstream_provider_error"
        assert "test-live-key" not in str(data)
