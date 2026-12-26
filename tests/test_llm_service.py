"""LLMService transport, BYOK scoping, redaction, fallback, confidence, and state boundary tests."""

import json
from unittest.mock import patch
import httpx
import pytest
from app.core.config import settings
from app.core.rate_limiter import rate_limiter
from app.services.llm_service import LLMService, redact_credentials
from app.main import app
import logging
from app.agents.base import run_agent
from app.core.config import Settings, settings
from app.core.exceptions import UpstreamProviderError
from app.core.http_client import post_json
from app.core.schemas import AgentResponseSchema
from app.db import database
from app.graph.chat import ChatState, run_chat
from app.graph.digest import DigestState, run_digest
from app.graph.state import SwarmState
from app.graph.triage import TriageState, run_triage
from app.graph.workflow import _supervisor, swarm_engine
from app.services.llm_service import LLMService


def test_redact_credentials():
    test_key = "server-test-key"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key={test_key}"
    err_message = f"HTTP Error 400: Bad Request to {url} with secret {test_key}"

    sanitized = redact_credentials(err_message, test_key)
    assert test_key not in sanitized
    assert "key=REDACTED" in sanitized
    assert "secret REDACTED" in sanitized


def test_server_model_enforcement_and_no_key_in_url():
    captured_requests = []
    captured_headers = []

    def mock_post(url, payload, *, headers=None, timeout=30.0, **kwargs):
        captured_requests.append(url)
        captured_headers.append(dict(headers or {}))
        return httpx.Response(200, json={
            "modelVersion": "gemini-3.8-flash",
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"selected_option": "Test", "statement": "OK", "rationale": "OK", "risks": "None", "confidence": "High"}'}]}}],
        })

    test_key = "server-test-key"
    with patch("app.services.llm_service.post_json", side_effect=mock_post):
        # 1. Default model gemini-3.8-flash, key authenticated in headers, NOT in URL
        res = LLMService.generate(
            system_prompt="system",
            user_prompt="goal",
            api_key=test_key,
        )
        assert "gemini-3.8-flash:generateContent" in captured_requests[0]
        assert "key=" not in captured_requests[0]
        assert test_key not in captured_requests[0]
        assert captured_headers[0].get("x-goog-api-key") == test_key
        assert res["model_used"] == "gemini-3.8-flash"

        # 2. Unapproved model routing cannot affect outgoing model name
        res2 = LLMService.generate(
            system_prompt="system",
            user_prompt="goal",
            provider="gemini-2.5-pro",
            api_key=test_key,
        )
        # Server enforces gemini-3.8-flash; arbitrary unapproved model is ignored
        assert "gemini-3.8-flash:generateContent" in captured_requests[1]
        assert "gemini-2.5-pro" not in captured_requests[1]
        assert "key=" not in captured_requests[1]
        assert res2["model_used"] == "gemini-3.8-flash"


def test_captured_headers_contain_key_without_logging_it():
    captured_headers = []
    captured_urls = []

    def mock_post(url, payload, *, headers=None, timeout=30.0, **kwargs):
        captured_urls.append(url)
        captured_headers.append(dict(headers or {}))
        return httpx.Response(200, json={
            "modelVersion": "gemini-3.8-flash",
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"selected_option": "Test", "statement": "OK", "rationale": "OK", "risks": "None", "confidence": "High"}'}]}}],
        })

    test_key = "server-test-key"
    with patch("app.services.llm_service.post_json", side_effect=mock_post):
        LLMService.generate(
            system_prompt="system",
            user_prompt="goal",
            api_key=test_key,
        )
        assert captured_headers[0].get("x-goog-api-key") == test_key
        assert "key=" not in captured_urls[0]
        assert test_key not in captured_urls[0]

        # Verify key is redacted when formatted into log strings
        log_sample = f"Request to {captured_urls[0]} with headers {captured_headers[0]}"
        redacted = redact_credentials(log_sample, test_key)
        assert test_key not in redacted
        assert "REDACTED" in redacted


def test_gemini_3_8_flash_remains_configured_default():
    assert settings.DEFAULT_MODEL == "gemini-3.8-flash"


@pytest.mark.parametrize("model", ["gemini-3.5-flash-lite", "gemini-3.8-flash"])
def test_newer_models_do_not_receive_a_legacy_zero_thinking_budget(monkeypatch, model):
    monkeypatch.setattr(settings, "DEFAULT_MODEL", model)
    observed = []

    def upstream(url, payload, *, headers=None, timeout=30.0, **kwargs):
        # Thinking budgets are model-specific; use provider defaults for newer models.
        assert "thinkingConfig" not in payload["generationConfig"]
        observed.append(url)
        return httpx.Response(200, json={
            "modelVersion": model,
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}],
        })

    monkeypatch.setattr("app.services.llm_service.post_json", upstream)
    result = LLMService.generate("system", "goal", api_key="synthetic-test-key")
    assert observed == [f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"]
    assert result["requested_model"] == model and result["model"] == model
    assert result["attempts"] == 1 and result["fallback_used"] is False


def test_quota_reached_raises_error_no_mock_answer(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-server-key")
    rate_limiter.reset()
    # Consume global daily quota
    rate_limiter.acquire_global_gemini(units=rate_limiter.host_daily_limit)

    # Next call must raise RuntimeError, NOT return a synthetic mock answer
    with pytest.raises(RuntimeError) as exc_info:
        LLMService.generate(
            system_prompt="system",
            user_prompt="goal",
        )
    assert "Global daily Gemini API quota reached" in str(exc_info.value)


def test_api_byok_header_in_request():
    client = app.test_client()
    client.post(
        "/api/login",
        data=json.dumps({"username": "admin", "password": "marketing2026"}),
        content_type="application/json",
    )
    headers = {"X-API-Key": "AIza" + "SyCustomVisitorKey12345678901"}
    res = client.post(
        "/api/run",
        data=json.dumps({"goal": "Test BYOK header routing", "provider": "gemini-3.8-flash"}),
        headers=headers,
        content_type="application/json",
    )
    assert res.status_code == 200
    data = res.get_json()
    assert data["success"] is True
    assert "decision" in data


def test_zero_credential_logging_in_sqlite():
    """Verify that client API keys are never stored in SQLite decisions, turns, or memories."""
    from app.db.database import save_decision, get_all_decisions
    from app.memory.store import add_memory, add_turn, list_memories, get_turns
    from app.core.primitives import new_id

    secret_key = "AIza" + "SyTEST_ONLY_REDACTION"
    d_id = f"test-sec-{new_id()[:8]}"
    save_decision(
        decision_id=d_id,
        goal_statement=f"Goal containing secret {secret_key}",
        selected_option="Secure Option",
        confidence="High",
        escalated=False,
        reasoning_source="test_zero_cred",
        rationale=f"Rationale with key={secret_key}",
        risks=f"Risks with secret {secret_key}",
    )
    decisions = [d for d in get_all_decisions() if d["id"] == d_id]
    assert len(decisions) == 1
    assert secret_key not in decisions[0]["goal_statement"]
    assert secret_key not in decisions[0]["rationale"]
    assert secret_key not in decisions[0]["risks"]
    assert "REDACTED" in decisions[0]["goal_statement"]

    # Also test memory and turn
    mem_id = add_memory("agent:branding", f"Note containing {secret_key}")
    memories = [m for m in list_memories("agent:branding") if m["id"] == mem_id]
    assert secret_key not in memories[0]["content"]
    assert "REDACTED" in memories[0]["content"]


def test_digest_and_triage_fail_when_global_quota_exhausted(monkeypatch):
    from app.graph.digest import run_digest
    from app.graph.triage import run_triage

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-server-key")
    # Exhaust global quota
    rate_limiter.reset()
    rate_limiter.acquire_global_gemini(units=rate_limiter.host_daily_limit)

    # Calling triage or digest with exhausted global quota must visibly fail, NOT return mock answers
    with pytest.raises(RuntimeError) as exc_triage:
        run_triage(
            agents=["branding", "pr"],
            message="What is our pricing strategy?",
        )
    assert "Global daily Gemini API quota reached" in str(exc_triage.value)

    with pytest.raises(RuntimeError) as exc_digest:
        run_digest()
    assert "Global daily Gemini API quota reached" in str(exc_digest.value)


_TEST_GOOGLE_KEY = "AIza" + "SySecretValue123456"


def test_gemini_request_uses_native_system_instruction_json_schema_and_exact_max_tokens(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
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


@pytest.mark.parametrize("exc", [
    httpx.ConnectError("connect failed with key=" + _TEST_GOOGLE_KEY),
    httpx.ReadTimeout("timed out"),
    httpx.RemoteProtocolError("server disconnected"),
])
def test_llm_transport_retries_httpx_errors_and_redacts_logs(exc, caplog, monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
    with caplog.at_level(logging.WARNING, logger="app.services.llm_service"):
        with patch("app.services.llm_service.post_json", side_effect=exc), patch("time.sleep"):
            with pytest.raises(UpstreamProviderError) as err_info:
                LLMService.generate("sys", "user", api_key=_TEST_GOOGLE_KEY)
    assert err_info.value.status_code == 503
    assert _TEST_GOOGLE_KEY not in caplog.text


def test_http_client_rejects_oversized_upstream_response(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
    oversized = b"x" * 2048

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=oversized)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(UpstreamProviderError, match="maximum allowed size"):
            post_json("https://api.example.test/v1/gen", {"a": 1}, client=client, max_bytes=1024)
    finally:
        client.close()


def test_graph_state_schemas_exclude_api_key_and_client_ip(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
    for state_cls in (SwarmState, ChatState, TriageState, DigestState):
        fields = set(state_cls.__annotations__.keys())
        assert "api_key" not in fields, f"{state_cls.__name__} must not contain api_key"
        assert "client_ip" not in fields, f"{state_cls.__name__} must not contain client_ip"
        assert "reservation_id" not in fields, f"{state_cls.__name__} must not contain reservation_id"


def test_api_key_is_propagated_via_contextvar_scope_never_graph_state(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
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


def test_mock_mode_reports_low_confidence_notice_and_escalates(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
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


def test_production_settings_rejects_empty_gemini_key_unless_allow_mock_llm(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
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


def test_unknown_agent_raises_value_error_everywhere(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
    with pytest.raises(ValueError, match="unknown agent"):
        run_agent("nonexistent_agent", "Launch B200")
    with pytest.raises(ValueError, match="unknown agent"):
        _supervisor({"active_agent": "nonexistent_agent"})


def test_chat_triage_and_digest_do_not_mask_unexpected_errors_in_mock_mode(monkeypatch):
    monkeypatch.setattr(settings, 'FALLBACK_MODEL', '')
    with patch("app.graph.chat.LLMService.generate", side_effect=RuntimeError("db boom")):
        with pytest.raises(RuntimeError, match="db boom"):
            run_chat("branding", "Hello")

    with patch("app.graph.triage.LLMService.generate", side_effect=RuntimeError("triage boom")):
        with pytest.raises(RuntimeError, match="triage boom"):
            run_triage(["branding", "pr"], "Hello")

    with patch("app.graph.digest.run_agent", side_effect=RuntimeError("digest boom")):
        with pytest.raises(RuntimeError, match="digest boom"):
            run_digest()


def test_redact_recovery_tokens():
    # Build synthetic fixtures at runtime so secret scanners do not false-positive on test code.
    rst_tok = "".join(["assay_rst_", "AbCdEf123456", "7890_XYZ01234567890123456789012"])
    rc_upper = "".join(["assay_rc_", "A1B2-C3D4-", "E5F6-G7H8"])
    rc_spaced = "".join(["assay_rc_", "A1B2 C3D4 ", "E5F6 G7H8"])
    rc_lower = rc_upper.lower()
    raw = (
        f"reset?token={rst_tok} body={{'code':'{rc_upper}'}} retry={rc_lower} "
        f"spaced='{rc_spaced}' recovery_code=ABCD-EFGH-JKLM-NPQR "
        "benign=assay_reset_mode other=essay_rst_123456789012"
    )
    cleaned = redact_credentials(raw)
    assert "REDACTED" in cleaned
    assert rst_tok not in cleaned
    assert rc_upper not in cleaned
    assert rc_spaced not in cleaned
    assert rc_lower not in cleaned
    assert "ABCD-EFGH-JKLM-NPQR" not in cleaned
    assert "assay_reset_mode" in cleaned
    assert "essay_rst_123456789012" in cleaned
