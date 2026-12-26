"""
Cloud Agent Runtime Compatibility Wrappers (Vertex AI Agent Engine & AWS Bedrock AgentCore).

Layer rule: MUST NOT import `app.main`. Both runtimes execute LangGraph workflows strictly
outside Flask request context with explicit per-call `TenantContext` binding and cleanup,
prompt-injection validation, and zero secret propagation into graph state or checkpoints.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Iterator, List, Optional, Tuple

from app.agents.base import AGENT_REGISTRY, DEFAULT_PROVIDER
from app.core.auth import (
    DEFAULT_TENANT_ID,
    VALID_ROLES,
    reset_tenant_context,
    set_tenant_context,
)
from app.core.config import settings
from app.core.deadlines import request_deadline
from app.core.exceptions import RequestValidationError
from app.core.security import validate_prompt
from app.core.social_schemas import SocialOptionsSchema
from app.graph.social_content import run_social_content, stream_social_content
from app.graph.workflow import swarm_engine

log = logging.getLogger(__name__)

_SECRET_KEYS = frozenset({
    "api_key",
    "apikey",
    "client_ip",
    "password",
    "password_hash",
    "token",
    "access_token",
    "secret",
    "cookie",
    "authorization",
    "x-api-key",
    "x-goog-api-key",
})


def _strip_secret_keys(data: Any) -> Any:
    if isinstance(data, dict):
        return {
            k: _strip_secret_keys(v)
            for k, v in data.items()
            if str(k).lower() not in _SECRET_KEYS
        }
    if isinstance(data, list):
        return [_strip_secret_keys(item) for item in data]
    return data


def _extract_and_validate_goal(payload: Dict[str, Any]) -> str:
    raw_goal = None
    for field in ("goal_statement", "goal", "prompt", "message"):
        val = payload.get(field)
        if val is not None:
            raw_goal = val
            break
    if not isinstance(raw_goal, str):
        raise RequestValidationError("A non-empty string prompt ('goal_statement' or 'goal') is required.")
    cleaned = validate_prompt(raw_goal).strip()
    if not cleaned:
        raise RequestValidationError("Prompt must not be empty.")
    return cleaned


def _validate_custom_persona_prompts(raw_persona: Any) -> Any:
    if not isinstance(raw_persona, dict):
        return raw_persona
    cleaned: Dict[str, Any] = {}
    for key, val in raw_persona.items():
        if isinstance(val, str):
            cleaned[key] = validate_prompt(val)
        elif isinstance(val, list):
            cleaned[key] = [validate_prompt(item) if isinstance(item, str) else item for item in val]
        else:
            cleaned[key] = val
    return cleaned


def _validate_social_options_prompts(raw_opts: Optional[Any]) -> Optional[Dict[str, Any]]:
    if raw_opts is None:
        return None
    if not isinstance(raw_opts, dict):
        raise RequestValidationError("social_options must be an object.")
    sanitized = _strip_secret_keys(raw_opts)
    if "standing_rules" in sanitized and isinstance(sanitized["standing_rules"], list):
        sanitized["standing_rules"] = [
            validate_prompt(item) if isinstance(item, str) else item
            for item in sanitized["standing_rules"]
        ]
    if "inline_briefs" in sanitized and isinstance(sanitized["inline_briefs"], list):
        clean_briefs: List[Any] = []
        for item in sanitized["inline_briefs"]:
            if isinstance(item, dict):
                b = _strip_secret_keys(item)
                if isinstance(b.get("title"), str):
                    b["title"] = validate_prompt(b["title"])
                if isinstance(b.get("content"), str):
                    b["content"] = validate_prompt(b["content"])
                clean_briefs.append(b)
            else:
                clean_briefs.append(item)
        sanitized["inline_briefs"] = clean_briefs
    if "custom_persona" in sanitized and sanitized["custom_persona"] is not None:
        sanitized["custom_persona"] = _validate_custom_persona_prompts(sanitized["custom_persona"])
    if "voice_rules" in sanitized and isinstance(sanitized["voice_rules"], dict):
        vr = dict(sanitized["voice_rules"])
        for list_field in ("tone_overrides", "required_terms", "banned_terms"):
            if isinstance(vr.get(list_field), list):
                vr[list_field] = [
                    validate_prompt(item, max_chars=200) if isinstance(item, str) else item
                    for item in vr[list_field]
                ]
        sanitized["voice_rules"] = vr
    if "thread_id" in sanitized and isinstance(sanitized["thread_id"], str):
        sanitized["thread_id"] = validate_prompt(sanitized["thread_id"], max_chars=128).strip()
    return sanitized


def _validate_tenant_id(raw_tid: Any) -> str:
    if not isinstance(raw_tid, str) or not raw_tid.strip():
        raise RequestValidationError("tenant_id must be a non-empty string.")
    return raw_tid.strip()


def _extract_runtime_config(
    config: Optional[Dict[str, Any]],
) -> Tuple[str, Optional[str], Optional[str], str, Optional[str]]:
    if config is None:
        return DEFAULT_TENANT_ID, None, None, "viewer", None
    if not isinstance(config, dict):
        raise RequestValidationError("config must be a mapping.")
    configurable = config.get("configurable")
    if configurable is None:
        return DEFAULT_TENANT_ID, None, None, "viewer", None
    if not isinstance(configurable, dict):
        raise RequestValidationError("config.configurable must be a mapping.")

    if "tenant_id" in configurable:
        tenant_id = _validate_tenant_id(configurable["tenant_id"])
    else:
        tenant_id = DEFAULT_TENANT_ID

    raw_actor = configurable.get("actor") if "actor" in configurable else configurable.get("username")
    actor = raw_actor.strip() if isinstance(raw_actor, str) and raw_actor.strip() else None
    raw_actor_id = configurable.get("actor_id") if "actor_id" in configurable else configurable.get("user_id")
    actor_id = raw_actor_id.strip() if isinstance(raw_actor_id, str) and raw_actor_id.strip() else None
    raw_role = configurable.get("role")
    role = raw_role if isinstance(raw_role, str) and raw_role in VALID_ROLES else "viewer"
    raw_req_id = configurable.get("request_id")
    request_id = raw_req_id.strip() if isinstance(raw_req_id, str) and raw_req_id.strip() else None
    return tenant_id, actor, actor_id, role, request_id


def _prepare_invocation(
    payload: Dict[str, Any],
    default_agent: str,
) -> Tuple[str, str, str, Optional[Dict[str, Any]], Optional[str], str]:
    if not isinstance(payload, dict):
        raise RequestValidationError("Input payload must be a JSON object.")
    clean_payload = _strip_secret_keys(payload)
    goal = _extract_and_validate_goal(clean_payload)

    raw_workflow = clean_payload.get("workflow")
    if raw_workflow is None:
        workflow = "run"
    elif isinstance(raw_workflow, str) and raw_workflow.strip():
        workflow = raw_workflow.strip().lower()
    else:
        raise RequestValidationError("workflow must be a non-empty string.")
    if workflow not in ("run", "social_content"):
        raise RequestValidationError(f"Unsupported workflow: {workflow!r}")

    raw_agent = clean_payload.get("agent_type")
    if raw_agent is None:
        agent_type = default_agent
    elif isinstance(raw_agent, str) and raw_agent.strip():
        agent_type = raw_agent.strip().lower()
    else:
        raise RequestValidationError("agent_type must be a non-empty string.")
    if workflow == "run" and agent_type not in AGENT_REGISTRY:
        raise RequestValidationError(f"Unknown agent_type: {agent_type!r}")

    raw_social_opts = clean_payload.get("social_options")
    if workflow == "social_content" and raw_social_opts is None:
        option_keys = (
            "content_type",
            "audience_persona",
            "custom_persona",
            "quality_mode",
            "hitl_mode",
            "voice_rules",
            "inline_briefs",
            "include_cross_agent_lenses",
            "standing_rules",
            "save_standing_rules",
        )
        extracted = {k: clean_payload[k] for k in option_keys if k in clean_payload}
        raw_social_opts = extracted or {}
    social_opts = _validate_social_options_prompts(raw_social_opts)
    if workflow == "social_content" or (workflow == "run" and agent_type == "social" and social_opts is not None):
        validated = SocialOptionsSchema.model_validate(social_opts or {})
        social_opts = validated.model_dump()

    raw_thread_id = clean_payload.get("thread_id")
    if raw_thread_id is not None and not isinstance(raw_thread_id, str):
        raise RequestValidationError("thread_id must be a string.")
    thread_id = validate_prompt(raw_thread_id, max_chars=128).strip() if isinstance(raw_thread_id, str) and raw_thread_id.strip() else None

    raw_provider = clean_payload.get("provider")
    if raw_provider is None:
        provider = DEFAULT_PROVIDER
    elif isinstance(raw_provider, str) and raw_provider.strip():
        provider = raw_provider.strip()
    else:
        raise RequestValidationError("provider must be a non-empty string.")
    return goal, workflow, agent_type, social_opts, thread_id, provider


def _social_kwargs(
    *,
    social_opts: Dict[str, Any],
    thread_id: Optional[str],
    provider: str,
    request_id: Optional[str],
    tenant_id: str,
    actor: Optional[str],
    actor_id: Optional[str],
) -> Dict[str, Any]:
    validated = SocialOptionsSchema.model_validate(social_opts)
    return {
        "content_type": validated.content_type,
        "audience_persona": validated.audience_persona,
        "custom_persona": validated.custom_persona.model_dump() if validated.custom_persona else None,
        "quality_mode": validated.quality_mode,
        "hitl_mode": validated.hitl_mode,
        "thread_id": thread_id,
        "provider": provider,
        "request_id": request_id,
        "tenant_id": tenant_id,
        "created_by": actor,
        "created_by_user_id": actor_id,
        "voice_rules": validated.voice_rules.model_dump() if validated.voice_rules else None,
        "inline_briefs": [b.model_dump() for b in validated.inline_briefs],
        "include_cross_agent_lenses": validated.include_cross_agent_lenses,
        "standing_rules": validated.standing_rules,
        "save_standing_rules": validated.save_standing_rules,
    }


def _parse_sse_chunk(chunk: str, tenant_id: str) -> Dict[str, Any]:
    event_name = "message"
    data_lines: List[str] = []
    for line in (chunk or "").splitlines():
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip() or "message"
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    raw_data = "\n".join(data_lines)
    try:
        data: Any = json.loads(raw_data) if raw_data else {}
    except ValueError:
        log.warning("Cloud runtime received non-JSON SSE chunk for event=%s", event_name)
        data = {"raw": raw_data}
    return {"event": event_name, "data": data, "tenant_id": tenant_id}


def _execute_workflow(
    *,
    goal: str,
    workflow: str,
    agent_type: str,
    social_opts: Optional[Dict[str, Any]],
    thread_id: Optional[str],
    provider: str,
    tenant_id: str,
    actor: Optional[str],
    actor_id: Optional[str],
    role: str,
    request_id: Optional[str],
) -> Dict[str, Any]:
    tok = set_tenant_context(
        tenant_id=tenant_id,
        user_id=actor_id,
        username=actor,
        role=role,
    )
    try:
        with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
            if workflow == "social_content":
                return run_social_content(
                    goal,
                    **_social_kwargs(
                        social_opts=social_opts or {},
                        thread_id=thread_id,
                        provider=provider,
                        request_id=request_id,
                        tenant_id=tenant_id,
                        actor=actor,
                        actor_id=actor_id,
                    ),
                )
            return swarm_engine.run(
                goal_statement=goal,
                agent_type=agent_type,
                provider=provider,
                request_id=request_id,
                tenant_id=tenant_id,
                created_by=actor,
                created_by_user_id=actor_id,
                social_options=social_opts,
            )
    finally:
        reset_tenant_context(tok)


class AssayVertexLangGraphAgent:
    """Vertex AI Agent Engine `LanggraphAgent`-compatible wrapper operating without Flask context."""

    def __init__(
        self,
        *,
        default_agent: str = "branding",
        project: Optional[str] = None,
        location: Optional[str] = None,
    ) -> None:
        clean_agent = (default_agent or "branding").strip().lower()
        if clean_agent not in AGENT_REGISTRY:
            raise ValueError(f"Unknown default_agent: {default_agent!r}")
        self.default_agent = clean_agent
        self.project = project if project is not None else settings.VERTEX_PROJECT_ID
        self.location = location if location is not None else settings.VERTEX_LOCATION
        self._is_set_up = False

    def set_up(self) -> None:
        """Idempotent initialization safe outside Flask request context and without DB side effects."""
        if self.default_agent not in AGENT_REGISTRY:
            raise ValueError(f"Unknown default_agent: {self.default_agent!r}")
        self._is_set_up = True

    def register_operations(self) -> Dict[str, List[str]]:
        return {"": ["query"], "stream": ["stream_query"]}

    def query(
        self,
        *,
        input: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not self._is_set_up:
            self.set_up()
        tenant_id, actor, actor_id, role, request_id = _extract_runtime_config(config)
        goal, workflow, agent_type, social_opts, thread_id, provider = _prepare_invocation(
            input, self.default_agent
        )
        return _execute_workflow(
            goal=goal,
            workflow=workflow,
            agent_type=agent_type,
            social_opts=social_opts,
            thread_id=thread_id,
            provider=provider,
            tenant_id=tenant_id,
            actor=actor,
            actor_id=actor_id,
            role=role,
            request_id=request_id,
        )

    def stream_query(
        self,
        *,
        input: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
    ) -> Iterator[Dict[str, Any]]:
        if not self._is_set_up:
            self.set_up()
        tenant_id, actor, actor_id, role, request_id = _extract_runtime_config(config)
        goal, workflow, agent_type, social_opts, thread_id, provider = _prepare_invocation(
            input, self.default_agent
        )

        def _stream() -> Iterator[Dict[str, Any]]:
            tok = set_tenant_context(
                tenant_id=tenant_id,
                user_id=actor_id,
                username=actor,
                role=role,
            )
            try:
                with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                    if workflow == "social_content":
                        kwargs = _social_kwargs(
                            social_opts=social_opts or {},
                            thread_id=thread_id,
                            provider=provider,
                            request_id=request_id,
                            tenant_id=tenant_id,
                            actor=actor,
                            actor_id=actor_id,
                        )
                        for chunk in stream_social_content(goal, **kwargs):
                            yield _parse_sse_chunk(chunk, tenant_id)
                    else:
                        yield {"event": "started", "agent_type": agent_type, "tenant_id": tenant_id}
                        result = swarm_engine.run(
                            goal_statement=goal,
                            agent_type=agent_type,
                            provider=provider,
                            request_id=request_id,
                            tenant_id=tenant_id,
                            created_by=actor,
                            created_by_user_id=actor_id,
                            social_options=social_opts,
                        )
                        yield {"event": "completed", "data": result, "tenant_id": tenant_id}
            finally:
                reset_tenant_context(tok)

        return _stream()


class AssayBedrockAgentCoreHandler:
    """AWS Bedrock AgentCore container HTTP contract handler (`/ping`, `/invocations`)."""

    def __init__(self, *, default_agent: str = "branding") -> None:
        clean_agent = (default_agent or "branding").strip().lower()
        if clean_agent not in AGENT_REGISTRY:
            raise ValueError(f"Unknown default_agent: {default_agent!r}")
        self.default_agent = clean_agent

    def ping(self) -> Dict[str, Any]:
        """Lightweight liveness check with zero database or Bedrock API calls."""
        return {"status": "Healthy", "version": settings.VERSION}

    def invoke(
        self,
        payload: Dict[str, Any],
        *,
        tenant_id: str = DEFAULT_TENANT_ID,
        actor: Optional[str] = None,
        actor_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_tenant = _validate_tenant_id(tenant_id)
        clean_actor = actor.strip() if isinstance(actor, str) and actor.strip() else None
        clean_actor_id = actor_id.strip() if isinstance(actor_id, str) and actor_id.strip() else None
        clean_req_id = request_id.strip() if isinstance(request_id, str) and request_id.strip() else None
        goal, workflow, agent_type, social_opts, thread_id, provider = _prepare_invocation(
            payload, self.default_agent
        )
        result = _execute_workflow(
            goal=goal,
            workflow=workflow,
            agent_type=agent_type,
            social_opts=social_opts,
            thread_id=thread_id,
            provider=provider,
            tenant_id=clean_tenant,
            actor=clean_actor,
            actor_id=clean_actor_id,
            role="viewer",
            request_id=clean_req_id,
        )
        # Verify strict JSON serializability for AgentCore HTTP responses.
        json.dumps(result)
        return result


__all__ = [
    "AssayBedrockAgentCoreHandler",
    "AssayVertexLangGraphAgent",
]
