"""Phase 2 Milestone M2.4 unit & integration tests (Items 032-036).

Covers:
- Item 032: Unified JSON ErrorEnvelopeSchema (error, message, status, request_id), X-Request-Id
  echo/generation, JSON 404/405 on /api/*, 415 on non-JSON POST, scrubbed 500s.
- Item 033: Idempotency-Key deduplication on AI/review routes, 409 on payload mismatch, abort on
  failure so retries succeed, zero double quota debit or duplicate rows.
- Item 034: Strict /api/v1/* request schemas (extra="forbid") rejecting typos with safe structural
  details; outgoing RunResponseSchema, ChatOutputSchema, TriageOutputSchema, DigestResponseSchema,
  ChatTurnSchema alignment.
- Item 035: Async 202 Accepted jobs (async_mode=True & Prefer: respond-async), Location/Retry-After,
  tenant-scoped GET /api/v1/jobs/<id>, SSE /api/v1/jobs/<id>/events with keepalive and terminal event.
- Item 036: Wall-clock request_deadline (504 before retry sleep/attempt), pooled httpx.Client with
  MockTransport + deadline clamping, gunicorn.conf.py multi-worker gthread settings.
"""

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


@pytest.fixture(autouse=True)
def isolated_m24_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "m24.db")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 20)
    monkeypatch.setattr(settings, "IP_DAILY_LIMIT", 50)
    monkeypatch.setattr(settings, "ENFORCE_CSRF", None)
    database.reset_db_state()
    database.init_db(force=True)
    rate_limiter.reset()
    login_rate_limiter.reset()
    session_store.reset()
    idempotency_store.reset()
    yield
    database.reset_db_state()


def _login(client, username=None, password=None, tenant=None):
    payload = {
        "username": username or settings.ADMIN_USER,
        "password": password or settings.ADMIN_PASSWORD,
    }
    if tenant:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


# --- Item 032: Unified JSON Error Envelope, X-Request-Id, 415, JSON 404/405, Scrubbed 500 ---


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


# --- Item 033: Idempotency-Key Deduplication ---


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


# --- Item 034: Strict /api/v1/* Schemas & Outgoing Schema Alignment ---


def test_v1_strict_request_schemas_forbid_unknown_fields_and_validate_outputs():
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


# --- Item 035: Async 202 Jobs, Polling, Tenant Isolation & SSE Stream ---


def test_async_202_job_lifecycle_polling_sse_and_tenant_isolation():
    create_tenant("acme", name="Acme Corp", industry="Cloud", tenant_id="acme")
    create_user("default_admin", "DefaultPass!2026", role="admin", tenant_id="default")
    create_user("acme_admin", "AcmePass!2026", role="admin", tenant_id="acme")

    c_def = app.test_client()
    assert _login(c_def, "default_admin", "DefaultPass!2026").status_code == 200

    # Prefer: respond-async returns 202 Accepted with Location & Retry-After
    acc = c_def.post(
        "/api/v1/runs",
        json={"agent_type": "branding", "goal": "Async launch brief"},
        headers={"Prefer": "respond-async", "Idempotency-Key": "async-job-1"},
    )
    assert acc.status_code == 202
    data = acc.get_json()
    job_id = data["job_id"]
    assert acc.headers.get("Location") == f"/api/v1/jobs/{job_id}"
    assert acc.headers.get("Retry-After") == "2"

    # Replaying the same Idempotency-Key returns the same 202 job without spawning a duplicate
    acc_replay = c_def.post(
        "/api/v1/runs",
        json={"agent_type": "branding", "goal": "Async launch brief"},
        headers={"Prefer": "respond-async", "Idempotency-Key": "async-job-1"},
    )
    assert acc_replay.status_code == 202
    assert acc_replay.headers.get("X-Idempotent-Replayed") == "true"
    assert acc_replay.get_json()["job_id"] == job_id

    # Poll until succeeded
    final_job = None
    for _ in range(80):
        poll = c_def.get(f"/api/v1/jobs/{job_id}")
        assert poll.status_code == 200
        final_job = poll.get_json()["job"]
        if final_job["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert final_job is not None and final_job["status"] == "succeeded"
    assert final_job["result"]["success"] is True

    # SSE stream emits completed event with X-Accel-Buffering: no
    sse = c_def.get(f"/api/v1/jobs/{job_id}/events")
    assert sse.status_code == 200
    assert sse.mimetype == "text/event-stream"
    assert sse.headers.get("X-Accel-Buffering") == "no"
    assert "event: completed" in sse.get_data(as_text=True)

    # Cross-tenant polling and SSE must return 404
    c_acme = app.test_client()
    assert _login(c_acme, "acme_admin", "AcmePass!2026", tenant="acme").status_code == 200
    assert c_acme.get(f"/api/v1/jobs/{job_id}").status_code == 404
    assert c_acme.get(f"/api/v1/jobs/{job_id}/events").status_code == 404


def test_sse_stream_emits_keepalive_comment_for_running_job():
    job = job_manager.create_job(tenant_id="default", user_id="u1", username="admin", job_type="digest")
    gen = job_manager.stream_events(
        job["id"],
        tenant_id="default",
        poll_interval=0.01,
        keepalive_seconds=0.02,
        max_duration=0.08,
    )
    frames = list(gen)
    assert any(f.startswith("event: status\n") for f in frames)
    assert any(f == ": keepalive\n\n" for f in frames)


# --- Item 036: Wall-Clock Deadlines, Pooled httpx Client & Gunicorn Multi-Worker Config ---


def test_request_deadline_aborts_retry_backoff_with_504(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-live-key")
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "")

    def fail_503(url, payload, *, headers=None, timeout=30.0, **kwargs):
        return httpx.Response(503, text="Overloaded")

    with request_deadline(0.5), patch("app.services.llm_service.post_json", side_effect=fail_503):
        with pytest.raises(RequestTimeoutError) as exc_info:
            LLMService.generate("sys", "user")
    assert exc_info.value.status_code == 504


def test_pooled_httpx_post_json_respects_deadline():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["timeout"] = req.extensions.get("timeout")
        return httpx.Response(200, json={"ok": True})

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with request_deadline(2.0):
            resp = post_json("https://api.example.test/v1/test", {"a": 1}, timeout=30.0, client=mock_client)
        assert resp.status_code == 200
        assert seen["timeout"]["read"] <= 2.0
        with request_deadline(0.001):
            time.sleep(0.02)
            with pytest.raises(RequestTimeoutError):
                ensure_budget()
    finally:
        mock_client.close()


def test_gunicorn_config_is_multi_worker_gthread():
    conf_path = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"
    spec = importlib.util.spec_from_file_location("assay_gunicorn_conf", conf_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.workers >= 2
    assert mod.worker_class == "gthread"
    assert mod.threads >= 8
    assert mod.timeout >= 120
