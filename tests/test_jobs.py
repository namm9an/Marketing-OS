"""Async job lifecycle, SSE streaming, wall-clock deadlines, HTTP pooling, and gunicorn config tests."""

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
def _reset_jobs_test_state(monkeypatch):
    monkeypatch.setattr(settings, "VISITOR_DAILY_LIMIT", 20)
    monkeypatch.setattr(settings, "IP_DAILY_LIMIT", 50)
    monkeypatch.setattr(settings, "ENFORCE_CSRF", None)
    rate_limiter.reset()
    login_rate_limiter.reset()
    session_store.reset()
    idempotency_store.reset()


def _login(client, username=None, password=None, tenant=None):
    payload = {
        "username": username or settings.ADMIN_USER,
        "password": password or settings.ADMIN_PASSWORD,
    }
    if tenant:
        payload["tenant"] = tenant
    return client.post("/api/login", json=payload)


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
    conf_path = Path(__file__).resolve().parents[1] / "gunicorn.conf.py"
    spec = importlib.util.spec_from_file_location("assay_gunicorn_conf", conf_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.workers >= 2
    assert mod.worker_class == "gthread"
    assert mod.threads >= 8
    assert mod.timeout >= 120
