"""Live OpenAPI 3.1.0 specification generator derived directly from Pydantic v2 models & Flask routes.

Guarantees:
  - 100% route parity with all registered `/api/v1/*` routes (excluding `/api/v1/openapi.json` & `/api/v1/docs`).
  - All Pydantic `$defs` recursively hoisted into `#/components/schemas/*` with zero unresolved `$ref`s.
  - Unique `operationId`, explicit request/response/error contracts, and Bearer/API-key security schemes
    with zero OAuth2 route references (compatible with Azure AI Foundry & Microsoft Agent Framework OpenAPI Tools).
  - Self-contained server-rendered HTML5 docs page with zero inline/external JavaScript (`script-src 'none'`).
"""

from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Optional, Tuple, Type

from flask import Flask
from pydantic import BaseModel

from app.core.config import settings
from app.core.schemas import (
    ChatOutputSchema,
    DigestResponseSchema,
    ErrorEnvelopeSchema,
    JobAcceptedSchema,
    JobStatusSchema,
    RunResponseSchema,
    TriageOutputSchema,
    V1ChatRequestSchema,
    V1DecisionReviewRequestSchema,
    V1DigestRequestSchema,
    V1M2MKeyCreateRequestSchema,
    V1RunRequestSchema,
    V1TriageRequestSchema,
)
from app.core.social_schemas import (
    ContentResumeRequestSchema,
    ContentStudioRequestSchema,
    SocialContentResponseSchema,
)

_FLASK_PARAM_RE = re.compile(r"<(?:[^:>]+:)?([^>]+)>")
_DOCS_EXCLUDED_PATHS = frozenset({"/api/v1/openapi.json", "/api/v1/docs"})


class M2MKeyCreateResponseSchema(BaseModel):
    """Response contract for POST /api/v1/m2m/keys (raw api_key returned once)."""

    success: bool = True
    key: Dict[str, Any]


class M2MKeyListResponseSchema(BaseModel):
    """Response contract for GET /api/v1/m2m/keys."""

    success: bool = True
    keys: List[Dict[str, Any]]


class M2MKeyRevokeResponseSchema(BaseModel):
    """Response contract for DELETE /api/v1/m2m/keys/<key_id>."""

    success: bool = True
    revoked: bool
    key_id: str


class PersonasResponseSchema(BaseModel):
    """Response contract for GET /api/v1/content/personas."""

    success: bool = True
    personas: Dict[str, Any]
    standing_rules_by_persona: Dict[str, List[Dict[str, Any]]]
    global_standing_rules: List[Dict[str, Any]]


class JobStatusEnvelopeSchema(BaseModel):
    """Response contract for GET /api/v1/jobs/<job_id>."""

    success: bool = True
    job: JobStatusSchema


class DecisionReviewResponseSchema(BaseModel):
    """Response contract for POST /api/v1/decisions/<decision_id>/review."""

    success: bool = True
    decision: Dict[str, Any]


_CORE_MODELS: Tuple[Type[BaseModel], ...] = (
    V1RunRequestSchema,
    V1ChatRequestSchema,
    V1TriageRequestSchema,
    V1DigestRequestSchema,
    V1DecisionReviewRequestSchema,
    ContentStudioRequestSchema,
    ContentResumeRequestSchema,
    SocialContentResponseSchema,
    RunResponseSchema,
    ChatOutputSchema,
    TriageOutputSchema,
    DigestResponseSchema,
    JobAcceptedSchema,
    JobStatusSchema,
    JobStatusEnvelopeSchema,
    DecisionReviewResponseSchema,
    PersonasResponseSchema,
    V1M2MKeyCreateRequestSchema,
    M2MKeyCreateResponseSchema,
    M2MKeyListResponseSchema,
    M2MKeyRevokeResponseSchema,
    ErrorEnvelopeSchema,
)


_ROUTE_METADATA: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("/api/v1/runs", "POST"): {
        "operationId": "createAgentRun",
        "summary": "Execute a single-specialist grounded strategy run",
        "description": "Runs one chosen specialist agent against the grounded corpus and scoped memory; supports sync 200 or async 202.",
        "tags": ["Workflows"],
        "request_model": V1RunRequestSchema,
        "response_model": RunResponseSchema,
        "async_accepted": True,
        "idempotent": True,
    },
    ("/api/v1/chat", "POST"): {
        "operationId": "sendAgentChatMessage",
        "summary": "Send a multi-turn chat message to a specialist agent",
        "description": "Executes a stateful conversational turn within the agent's isolated namespace.",
        "tags": ["Workflows"],
        "request_model": V1ChatRequestSchema,
        "response_model": ChatOutputSchema,
        "idempotent": True,
    },
    ("/api/v1/triage", "POST"): {
        "operationId": "runDualAgentTriage",
        "summary": "Run two-specialist joint triage synthesis",
        "description": "Fans out to two distinct specialists with private recall and synthesizes a joint recommendation in triage:a+b.",
        "tags": ["Workflows"],
        "request_model": V1TriageRequestSchema,
        "response_model": TriageOutputSchema,
        "async_accepted": True,
        "idempotent": True,
    },
    ("/api/v1/digest", "POST"): {
        "operationId": "generateExecutiveDigest",
        "summary": "Generate five-specialist competitive executive digest",
        "description": "Fans out across all five specialists over grounded competitor facts and synthesizes a CMO digest.",
        "tags": ["Workflows"],
        "request_model": V1DigestRequestSchema,
        "response_model": DigestResponseSchema,
        "async_accepted": True,
        "idempotent": True,
    },
    ("/api/v1/decisions/<decision_id>/review", "POST"): {
        "operationId": "reviewEscalatedDecision",
        "summary": "Approve or reject an escalated strategic decision",
        "description": "Enforces cmo_reviewer/admin RBAC and maker-checker separation (creators cannot self-approve).",
        "tags": ["Governance"],
        "request_model": V1DecisionReviewRequestSchema,
        "response_model": DecisionReviewResponseSchema,
        "idempotent": True,
        "not_found": True,
    },
    ("/api/v1/jobs/<job_id>", "GET"): {
        "operationId": "getAsyncJobStatus",
        "summary": "Poll status and result of an asynchronous workflow job",
        "description": "Returns tenant-scoped job progress, final result payload, or redacted error details.",
        "tags": ["Jobs"],
        "response_model": JobStatusEnvelopeSchema,
    },
    ("/api/v1/jobs/<job_id>/events", "GET"): {
        "operationId": "streamAsyncJobEvents",
        "summary": "Stream Server-Sent Events for an asynchronous workflow job",
        "description": "Streams real-time job stage progress and terminal completion over text/event-stream.",
        "tags": ["Jobs"],
        "sse": True,
    },
    ("/api/v1/content/personas", "GET"): {
        "operationId": "listContentPersonas",
        "summary": "List canonical audience personas and tenant social standing rules",
        "description": "Returns canonical AudiencePersonaProfile definitions plus tenant-scoped user standing rules.",
        "tags": ["Social Content Studio"],
        "response_model": PersonasResponseSchema,
    },
    ("/api/v1/agents/social/content", "POST"): {
        "operationId": "generateSocialContent",
        "summary": "Run the writer-critic Social & Content Studio pipeline",
        "description": "Generates verified technical/promotional blogs, emails, or social posts with optional blocking HITL interrupt.",
        "tags": ["Social Content Studio"],
        "request_model": ContentStudioRequestSchema,
        "response_model": SocialContentResponseSchema,
        "async_accepted": True,
        "idempotent": True,
    },
    ("/api/v1/agents/social/content/stream", "POST"): {
        "operationId": "streamSocialContent",
        "summary": "Stream Social & Content Studio graph node updates via SSE",
        "description": "Streams graph node updates and final completed or interrupted deliverable over text/event-stream.",
        "tags": ["Social Content Studio"],
        "request_model": ContentStudioRequestSchema,
        "sse": True,
    },
    ("/api/v1/content/<thread_id>/resume", "POST"): {
        "operationId": "resumePausedContentThread",
        "summary": "Resume an escalated Social & Content Studio checkpoint",
        "description": "Resumes a LangGraph interrupt() checkpoint with cmo_reviewer/admin RBAC and maker-checker enforcement.",
        "tags": ["Social Content Studio"],
        "request_model": ContentResumeRequestSchema,
        "response_model": SocialContentResponseSchema,
    },
    ("/api/v1/m2m/keys", "POST"): {
        "operationId": "createM2MApiKey",
        "summary": "Provision a scoped Machine-to-Machine API key",
        "description": "Admin-only endpoint that creates a tenant-scoped hashed API key and returns the raw key once.",
        "tags": ["M2M Auth"],
        "request_model": V1M2MKeyCreateRequestSchema,
        "response_model": M2MKeyCreateResponseSchema,
    },
    ("/api/v1/m2m/keys", "GET"): {
        "operationId": "listM2MApiKeys",
        "summary": "List active and revoked M2M API keys for the current tenant",
        "description": "Admin-only endpoint returning redacted key prefixes, scopes, quotas, and status.",
        "tags": ["M2M Auth"],
        "response_model": M2MKeyListResponseSchema,
    },
    ("/api/v1/m2m/keys/<key_id>", "DELETE"): {
        "operationId": "revokeM2MApiKey",
        "summary": "Revoke an M2M API key by ID",
        "description": "Admin-only endpoint that immediately invalidates a tenant-scoped M2M API key.",
        "tags": ["M2M Auth"],
        "response_model": M2MKeyRevokeResponseSchema,
    },
}


def _rewrite_defs_refs(node: Any, prefix_map: Dict[str, str]) -> Any:
    if isinstance(node, dict):
        out: Dict[str, Any] = {}
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str) and v.startswith("#/$defs/"):
                def_name = v[len("#/$defs/"):]
                out[k] = f"#/components/schemas/{prefix_map.get(def_name, def_name)}"
            else:
                out[k] = _rewrite_defs_refs(v, prefix_map)
        return out
    if isinstance(node, list):
        return [_rewrite_defs_refs(item, prefix_map) for item in node]
    return node


def _register_model_schema(model_cls: Type[BaseModel], schemas_out: Dict[str, Any]) -> str:
    name = model_cls.__name__
    if name in schemas_out:
        return name
    raw = model_cls.model_json_schema(ref_template="#/components/schemas/{model}")
    defs = raw.pop("$defs", None)
    prefix_map: Dict[str, str] = {}
    if isinstance(defs, dict):
        for def_name in defs:
            prefix_map[def_name] = def_name
        for def_name, def_schema in defs.items():
            if def_name not in schemas_out:
                schemas_out[def_name] = _rewrite_defs_refs(def_schema, prefix_map)
    schemas_out[name] = _rewrite_defs_refs(raw, prefix_map)
    return name


def _flask_to_openapi_path(rule_path: str) -> Tuple[str, List[Dict[str, Any]]]:
    params: List[Dict[str, Any]] = []

    def _repl(match: re.Match) -> str:
        pname = match.group(1)
        params.append(
            {
                "name": pname,
                "in": "path",
                "required": True,
                "description": f"Path parameter {pname}",
                "schema": {"type": "string", "minLength": 1},
            }
        )
        return "{" + pname + "}"

    oa_path = _FLASK_PARAM_RE.sub(_repl, rule_path)
    return oa_path, params


def _fallback_operation_id(rule_path: str, method: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", rule_path.strip("/")).strip("_")
    return f"{method.lower()}_{clean}"


def build_openapi_spec(flask_app: Flask, *, server_url: Optional[str] = None) -> Dict[str, Any]:
    """Generate a live OpenAPI 3.1.0 document from registered `/api/v1/*` routes and Pydantic models."""
    schemas: Dict[str, Any] = {}
    for cls in _CORE_MODELS:
        _register_model_schema(cls, schemas)

    error_ref = {"$ref": "#/components/schemas/ErrorEnvelopeSchema"}
    common_error_responses = {
        "400": {
            "description": "Invalid request payload or validation failure",
            "content": {"application/json": {"schema": error_ref}},
        },
        "401": {
            "description": "Authentication required or invalid credentials",
            "content": {"application/json": {"schema": error_ref}},
        },
        "403": {
            "description": "Insufficient role, scope, CSRF, or maker-checker authorization",
            "content": {"application/json": {"schema": error_ref}},
        },
        "429": {
            "description": "Client, IP, or global daily quota exceeded",
            "content": {"application/json": {"schema": error_ref}},
        },
    }

    paths: Dict[str, Dict[str, Any]] = {}
    seen_op_ids = set()

    v1_rules = sorted(
        (
            (rule.rule, method)
            for rule in flask_app.url_map.iter_rules()
            if rule.rule.startswith("/api/v1/") and rule.rule not in _DOCS_EXCLUDED_PATHS
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"})
        ),
        key=lambda item: (item[0], item[1]),
    )

    for rule_path, method in v1_rules:
        oa_path, path_params = _flask_to_openapi_path(rule_path)
        meta = _ROUTE_METADATA.get((rule_path, method), {})
        op_id = meta.get("operationId") or _fallback_operation_id(rule_path, method)
        while op_id in seen_op_ids:
            op_id = f"{op_id}_{method.lower()}"
        seen_op_ids.add(op_id)

        op: Dict[str, Any] = {
            "operationId": op_id,
            "summary": meta.get("summary") or f"{method} {oa_path}",
            "description": meta.get("description") or f"API v1 operation for {method} {oa_path}.",
            "tags": list(meta.get("tags") or ["API v1"]),
            "security": [{"BearerAuth": []}, {"ApiKeyAuth": []}, {"SessionCookie": []}],
        }

        params = list(path_params)
        if meta.get("idempotent"):
            params.append(
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": False,
                    "description": "Optional client-generated idempotency key for safe retries.",
                    "schema": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[\\x21-\\x7E]{1,128}$"},
                }
            )
        if params:
            op["parameters"] = params

        req_model = meta.get("request_model")
        if req_model is not None:
            req_name = _register_model_schema(req_model, schemas)
            op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"$ref": f"#/components/schemas/{req_name}"},
                    }
                },
            }

        responses: Dict[str, Any] = {}
        if meta.get("sse"):
            responses["200"] = {
                "description": "Server-Sent Events stream",
                "content": {
                    "text/event-stream": {
                        "schema": {"type": "string"},
                    }
                },
            }
        else:
            resp_model = meta.get("response_model")
            if resp_model is not None:
                resp_name = _register_model_schema(resp_model, schemas)
                resp_schema: Dict[str, Any] = {"$ref": f"#/components/schemas/{resp_name}"}
            else:
                resp_schema = {"type": "object"}
            responses["200"] = {
                "description": "Successful JSON response",
                "content": {"application/json": {"schema": resp_schema}},
            }
        if meta.get("async_accepted"):
            responses["202"] = {
                "description": "Async job accepted; poll Location header or /api/v1/jobs/{job_id}",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/JobAcceptedSchema"},
                    }
                },
            }
        responses.update(common_error_responses)
        if path_params or meta.get("not_found"):
            responses["404"] = {
                "description": "Requested resource not found in tenant scope",
                "content": {"application/json": {"schema": error_ref}},
            }
        if meta.get("idempotent") or "resume" in rule_path:
            responses["409"] = {
                "description": "Idempotency conflict or resource state conflict",
                "content": {"application/json": {"schema": error_ref}},
            }
        if method == "POST":
            responses["413"] = {
                "description": "Payload exceeds maximum allowed size",
                "content": {"application/json": {"schema": error_ref}},
            }
            responses["415"] = {
                "description": "Content-Type must be application/json",
                "content": {"application/json": {"schema": error_ref}},
            }
        op["responses"] = responses

        paths.setdefault(oa_path, {})[method.lower()] = op

    spec: Dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {
            "title": f"{settings.PROJECT_NAME} API",
            "version": settings.VERSION,
            "description": (
                "Grounded multi-agent marketing decision, content studio, and governance API. "
                "Compatible with Azure AI Foundry OpenAPI Tools, Microsoft Agent Framework, and Google ADK."
            ),
        },
        "paths": paths,
        "components": {
            "securitySchemes": {
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT or Scoped M2M API Key",
                    "description": "Send `Authorization: Bearer <assay_k_... | OIDC JWT>`.",
                },
                "ApiKeyAuth": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-API-Key",
                    "description": "Send `X-API-Key: <assay_k_...>` for M2M scoped API key authentication.",
                },
                "SessionCookie": {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": "auth_session",
                    "description": "Browser operator session cookie paired with X-CSRF-Token on mutations.",
                },
            },
            "schemas": schemas,
        },
    }
    if server_url:
        spec["servers"] = [{"url": server_url.rstrip("/")}]
    return spec


def render_openapi_docs_html(spec: Dict[str, Any]) -> str:
    """Render a self-contained, CSP-strict (script-src 'none') HTML5 documentation page."""
    title = html.escape(str(spec.get("info", {}).get("title") or "Assay API"))
    version = html.escape(str(spec.get("info", {}).get("version") or "2.0.0"))
    desc = html.escape(str(spec.get("info", {}).get("description") or ""))

    rows: List[str] = []
    for path, methods in sorted((spec.get("paths") or {}).items()):
        for method, op in sorted(methods.items()):
            m_upper = html.escape(method.upper())
            p_esc = html.escape(path)
            op_id = html.escape(str(op.get("operationId") or ""))
            summary = html.escape(str(op.get("summary") or ""))
            op_desc = html.escape(str(op.get("description") or ""))
            status_codes = ", ".join(html.escape(k) for k in sorted((op.get("responses") or {}).keys()))
            rows.append(
                f"<details class='op'><summary><span class='badge {m_upper.lower()}'>{m_upper}</span> "
                f"<code>{p_esc}</code> — {summary}</summary>"
                f"<div class='meta'><p>{op_desc}</p>"
                f"<p><strong>operationId:</strong> <code>{op_id}</code> · "
                f"<strong>Responses:</strong> <code>{status_codes}</code></p></div></details>"
            )

    schema_names = ", ".join(f"<code>{html.escape(k)}</code>" for k in sorted((spec.get("components", {}).get("schemas") or {}).keys()))
    ops_html = "\n".join(rows)
    return (
        "<!doctype html>\n"
        "<html lang='en'><head><meta charset='utf-8'>"
        f"<title>{title} — OpenAPI 3.1 Docs</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;background:#09090b;color:#f4f3ef;line-height:1.5}"
        "a{color:#ff5a37}code{background:#18181b;padding:0.15rem 0.35rem;border-radius:4px;font-size:0.9em}"
        ".op{border:1px solid #27272a;border-radius:6px;margin:0.6rem 0;padding:0.6rem 0.9rem;background:#111114}"
        ".badge{display:inline-block;min-width:4.2rem;text-align:center;font-weight:600;border-radius:4px;padding:0.1rem 0.4rem;margin-right:0.5rem;font-size:0.8em}"
        ".get{background:#14532d;color:#dcfce7}.post{background:#1e3a8a;color:#dbeafe}.delete{background:#7f1d1d;color:#fee2e2}"
        ".meta{margin-top:0.5rem;padding-top:0.5rem;border-top:1px solid #27272a;color:#d4d4d8}"
        "</style></head><body>"
        f"<h1>{title} <small>v{version}</small></h1>"
        f"<p>{desc}</p>"
        "<p>Machine-readable OpenAPI 3.1 specification: <a href='/api/v1/openapi.json'><code>/api/v1/openapi.json</code></a></p>"
        f"<h2>Endpoints</h2>{ops_html}"
        f"<h2>Schemas</h2><p>{schema_names}</p>"
        "</body></html>"
    )
