"""Phase 3 Milestone M3.1 unit & integration tests (Items 037-041).

Covers:
- Item 037: Native Gemini systemInstruction (separate from user contents), responseMimeType +
  responseJsonSchema, and exact maxOutputTokens without a 2500 floor.
- Item 038: Pooled httpx transport catching httpx.ConnectError/ReadTimeout/RemoteProtocolError,
  2 MB upstream response size cap, redacted diagnostic logging, RunnableConfig quota propagation.
- Item 039: api_key and client_ip stripped from SwarmState, ChatState, TriageState, DigestState.
- Item 040: Honest confidence="Low" + explicit notice + CMO escalation on mock runs/chat/triage,
  and production Settings fail-fast on empty GEMINI_API_KEY unless ALLOW_MOCK_LLM=true.
- Item 041: Unknown agent_type raises ValueError in run_agent() and _supervisor(); unexpected
  worker exceptions propagate loudly across workflow, chat, triage, and digest.
"""

import logging
from unittest.mock import patch

import httpx
import pytest

from app.agents.base import run_agent
from app.core.config import Settings, settings
from app.core.exceptions import UpstreamProviderError
from app.core.http_client import post_json
from app.core.rate_limiter import rate_limiter
from app.core.schemas import AgentResponseSchema
from app.db import database
from app.graph.chat import ChatState, run_chat
from app.graph.digest import DigestState, run_digest
from app.graph.state import SwarmState
from app.graph.triage import TriageState, run_triage
from app.graph.workflow import _supervisor, swarm_engine
from app.services.llm_service import LLMService


@pytest.fixture(autouse=True)
def isolated_m31_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "m31.db")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "")
    database.reset_db_state()
    database.init_db(force=True)
    rate_limiter.reset()
    yield
    database.reset_db_state()


# --- Item 037: Native systemInstruction, responseJsonSchema, exact maxOutputTokens ---


def test_gemini_request_uses_native_system_instruction_json_schema_and_exact_max_tokens():
    captured = {}

    def fake_post(url, payload, *, headers=None, timeout=30.0, **kwargs):
        captured["url"] = url
        captured["payload"] = payload
        return httpx.Response(200, json={
            "modelVersion": "gemini-3.8-flash",
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{}"}]}}],
        })

    with patch("app.services.llm_service.post_json", side_effect=fake_post):
        LLMService.generate(
            system_prompt="You are a branding strategist.",
            user_prompt="Position B200.",
            api_key="test-key-37",
            max_tokens=512,
            response_schema=AgentResponseSchema,
        )

    payload = captured["payload"]
    assert payload["systemInstruction"] == {"parts": [{"text": "You are a branding strategist."}]}
    assert payload["contents"] == [{"role": "user", "parts": [{"text": "Position B200."}]}]
    assert "System:" not in payload["contents"][0]["parts"][0]["text"]
    gen_cfg = payload["generationConfig"]
    assert gen_cfg["maxOutputTokens"] == 512
    assert gen_cfg["responseMimeType"] == "application/json"
    assert gen_cfg["responseJsonSchema"]["type"] == "object"
    assert "selected_option" in gen_cfg["responseJsonSchema"]["properties"]


# --- Item 038: Hardened httpx transport, response byte cap, redacted diagnostics ---


_TEST_GOOGLE_KEY = "AIza" + "SySecretValue123456"


@pytest.mark.parametrize("exc", [
    httpx.ConnectError("connect failed with key=" + _TEST_GOOGLE_KEY),
    httpx.ReadTimeout("timed out"),
    httpx.RemoteProtocolError("server disconnected"),
])
def test_llm_transport_retries_httpx_errors_and_redacts_logs(exc, caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.llm_service"):
        with patch("app.services.llm_service.post_json", side_effect=exc), patch("time.sleep"):
            with pytest.raises(UpstreamProviderError) as err_info:
                LLMService.generate("sys", "user", api_key=_TEST_GOOGLE_KEY)
    assert err_info.value.status_code == 503
    assert _TEST_GOOGLE_KEY not in caplog.text


def test_http_client_rejects_oversized_upstream_response():
    oversized = b"x" * 2048

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=oversized)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(UpstreamProviderError, match="maximum allowed size"):
            post_json("https://api.example.test/v1/gen", {"a": 1}, client=client, max_bytes=1024)
    finally:
        client.close()


# --- Item 039: Secret-free LangGraph state dicts ---


def test_graph_state_schemas_exclude_api_key_and_client_ip():
    for state_cls in (SwarmState, ChatState, TriageState, DigestState):
        fields = set(state_cls.__annotations__.keys())
        assert "api_key" not in fields, f"{state_cls.__name__} must not contain api_key"
        assert "client_ip" not in fields, f"{state_cls.__name__} must not contain client_ip"
        assert "reservation_id" not in fields, f"{state_cls.__name__} must not contain reservation_id"


def test_api_key_is_propagated_via_contextvar_scope_never_graph_state():
    seen = {}

    def fake_post(url, payload, *, headers=None, timeout=30.0, **kwargs):
        seen["key"] = (headers or {}).get("x-goog-api-key")
        body = '{"selected_option":"Opt","statement":"Stmt","rationale":"Rat","risks":"Risk","confidence":"Medium","evidence_ids":[]}'
        return httpx.Response(200, json={
            "modelVersion": "gemini-3.8-flash",
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": body}]}}],
        })

    with patch("app.services.llm_service.post_json", side_effect=fake_post):
        out = swarm_engine.run("Launch B200", agent_type="branding", api_key="scoped-secret-key-999")
    assert out["success"] is True
    assert seen["key"] == "scoped-secret-key-999"


# --- Item 040: Honest mock-mode confidence & production GEMINI_API_KEY fail-fast ---


def test_mock_mode_reports_low_confidence_notice_and_escalates():
    run_out = swarm_engine.run("Launch B200", agent_type="branding")
    assert run_out["decision"]["confidence"] == "Low"
    assert run_out["decision"]["escalated"] is True
    assert "mock mode" in (run_out.get("notice") or "").lower()

    chat_out = run_chat("branding", "How should we position B200?")
    assert chat_out["escalated"] is True
    assert "mock mode" in (chat_out.get("notice") or "").lower()

    triage_out = run_triage(["branding", "pr"], "Compare positioning")
    assert triage_out["escalated"] is True
    assert "mock mode" in (triage_out.get("notice") or "").lower()


def test_production_settings_rejects_empty_gemini_key_unless_allow_mock_llm():
    base = dict(
        ENVIRONMENT="production",
        ADMIN_PASSWORD="SuperStrongProdPassword!2026",
        SESSION_COOKIE_SECURE=True,
        ALLOWED_ORIGINS="https://assay.example.com",
    )
    with pytest.raises(ValueError, match="GEMINI_API_KEY is required"):
        Settings(**base, GEMINI_API_KEY="")

    allowed = Settings(**base, GEMINI_API_KEY="", ALLOW_MOCK_LLM=True)
    assert allowed.ALLOW_MOCK_LLM is True


# --- Item 041: Fail-loud agent routing & no broad exception masking ---


def test_unknown_agent_raises_value_error_everywhere():
    with pytest.raises(ValueError, match="unknown agent"):
        run_agent("nonexistent_agent", "Launch B200")
    with pytest.raises(ValueError, match="unknown agent"):
        _supervisor({"active_agent": "nonexistent_agent"})


def test_chat_triage_and_digest_do_not_mask_unexpected_errors_in_mock_mode():
    with patch("app.graph.chat.LLMService.generate", side_effect=RuntimeError("db boom")):
        with pytest.raises(RuntimeError, match="db boom"):
            run_chat("branding", "Hello")

    with patch("app.graph.triage.LLMService.generate", side_effect=RuntimeError("triage boom")):
        with pytest.raises(RuntimeError, match="triage boom"):
            run_triage(["branding", "pr"], "Hello")

    with patch("app.graph.digest.run_agent", side_effect=RuntimeError("digest boom")):
        with pytest.raises(RuntimeError, match="digest boom"):
            run_digest()
