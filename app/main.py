"""
Marketing OS v2.0 Application Server Entrypoint (Enterprise Hardened)
"""

import contextlib
import hmac
import hashlib
import inspect
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from typing import Any, Callable, Dict, Iterable, Optional, Tuple
from flask import Flask, request, jsonify, send_from_directory, Response, g, stream_with_context
from flask_cors import CORS
from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from app.core.config import settings
from app.core.deadlines import request_deadline
from app.core.idempotency import hash_request_payload, idempotency_store, parse_idempotency_key
from app.core.jobs import job_manager
from app.core.logging import audit_log, bind_log_context, clear_log_context, configure_logging
from app.core.metrics import CONTENT_TYPE_PROMETHEUS, metrics_registry
from app.core.otel import extract_trace_context, init_otel, inject_trace_headers, set_span_error
from app.core.primitives import new_id
from app.core.schemas import (
    RunRequestSchema, ChatRequestSchema, TriageRequestSchema,
    LoginRequestSchema, DigestRequestSchema, DecisionReviewRequestSchema, ExportRequestSchema,
    V1RunRequestSchema, V1ChatRequestSchema, V1TriageRequestSchema,
    V1DigestRequestSchema, V1DecisionReviewRequestSchema, V1M2MKeyCreateRequestSchema,
    V1AccountPasswordChangeRequestSchema, V1RecoveryCodesGenerateRequestSchema,
    V1PasswordResetConfirmRequestSchema, V1AccountRecoverRequestSchema,
    V1UserCreateRequestSchema, V1UserUpdateRequestSchema, V1PasswordResetTokenCreateRequestSchema,
    RunResponseSchema, ChatOutputSchema, TriageOutputSchema, DigestResponseSchema,
)
from app.core.exceptions import (
    AppException,
    ConflictError,
    GlobalQuotaExhaustedError,
    MakerCheckerError,
    NotFoundError,
    RequestValidationError,
    UnsupportedMediaTypeError,
    UpstreamRateLimitError,
    UpstreamProviderError,
    PersistenceError,
)
from app.core.auth import (
    DEFAULT_TENANT_ID,
    ROLE_PERMISSIONS,
    VALID_ROLES,
    DuplicateUserError,
    InvalidCredentialsError,
    InvalidResetTokenError,
    _UNSET,
    authenticate_user,
    change_password,
    consume_password_reset_token,
    create_password_reset_token,
    create_user,
    generate_recovery_codes,
    get_tenant,
    get_user_by_id,
    has_any_users,
    has_permission,
    list_users,
    recover_account_with_code,
    reset_tenant_context,
    set_tenant_context,
    update_user,
)
from app.core.m2m_auth import (
    create_m2m_api_key,
    effective_permissions_for,
    extract_and_authenticate_m2m,
    list_m2m_api_keys,
    revoke_m2m_api_key,
)
from app.interop.a2a_server import build_agent_card, handle_a2a_post
from app.interop.mcp_server import handle_mcp_delete, handle_mcp_get, handle_mcp_post
from app.interop.openapi import build_openapi_spec, render_openapi_docs_html
from app.core.security import (
    PromptInjectionError,
    validate_prompt,
    MAX_PAYLOAD_BYTES,
    SessionStore,
    session_store,
    login_rate_limiter,
)
from app.core.rate_limiter import rate_limiter, RateLimiter
from app.agents.base import AGENT_REGISTRY
from app.agents.personas import PERSONA_PROFILES
from app.core.social_schemas import (
    ContentResumeRequestSchema,
    ContentStudioRequestSchema,
    SocialContentResponseSchema,
)
from app.graph.workflow import swarm_engine
from app.graph.chat import run_chat
from app.graph.triage import run_triage
from app.graph.digest import run_digest, build_network
from app.graph.social_content import (
    QUALITY_BUDGETS,
    get_thread_status as get_content_thread_status,
    resume_social_content,
    run_social_content,
    stream_social_content,
)
from app.memory import store
from app.services.llm_service import redact_credentials
from app.db.database import count_decisions, get_all_decisions, get_decision, review_decision


class TrustedProxyFix:
    """Apply forwarded headers only when the immediate socket peer is trusted."""

    def __init__(self, app, trusted_proxies: Iterable[str], num_proxies: int = 1):
        self.app = app
        self._trusted_networks = tuple(self._parse_network(proxy) for proxy in trusted_proxies)
        self._proxy_fix = ProxyFix(
            app,
            x_for=num_proxies,
            x_proto=num_proxies,
        )

    @staticmethod
    def _parse_network(value: str):
        normalized = str(value).strip()
        if "/" in normalized:
            return ipaddress.ip_network(normalized, strict=False)
        address = ipaddress.ip_address(normalized)
        suffix = 32 if address.version == 4 else 128
        return ipaddress.ip_network(f"{address}/{suffix}", strict=False)

    def _is_trusted_peer(self, peer: Optional[str]) -> bool:
        try:
            address = ipaddress.ip_address(peer or "")
        except ValueError:
            return False
        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return any(address in network for network in self._trusted_networks)

    def __call__(self, environ, start_response):
        environ.setdefault("assay.socket_peer", environ.get("REMOTE_ADDR"))
        if self._is_trusted_peer(environ.get("REMOTE_ADDR")):
            return self._proxy_fix(environ, start_response)
        return self.app(environ, start_response)

configure_logging()
init_otel()
log = logging.getLogger(__name__)

FRONTEND_DIST = settings.BASE_DIR / "frontend" / "dist"
app = Flask(__name__, static_folder=str(FRONTEND_DIST), static_url_path="")
# Lower payload boundary from 16MB to 64KB
app.config["MAX_CONTENT_LENGTH"] = MAX_PAYLOAD_BYTES  # 64 KB max payload limit
CORS(
    app,
    origins=settings.get_allowed_origins(),
    supports_credentials=True,
    expose_headers=[
        "Mcp-Session-Id",
        "MCP-Protocol-Version",
        "Retry-After",
        "X-Request-Id",
        "Location",
        "X-Idempotent-Replayed",
    ],
)

# Reverse proxy support is enabled only for explicitly trusted socket peers.
if settings.TRUST_FORWARDED_FOR:
    app.wsgi_app = TrustedProxyFix(
        app.wsgi_app,
        trusted_proxies=settings.TRUSTED_PROXIES,
        num_proxies=settings.NUM_PROXIES,
    )

# Cryptographically random, expiring, revocable session token in browser cookie
SESSION_COOKIE = "auth_session"
CSRF_COOKIE = "csrf_token"
_OPEN_API_PATHS = {
    "/api/health",
    "/api/login",
    "/api/logout",
    "/api/me",
    "/api/v1/auth/password-reset/confirm",
    "/api/v1/auth/recover",
}
_INTEROP_GUARDED_PATHS = frozenset({"/mcp", "/a2a"})
_PUBLIC_WELL_KNOWN_PATHS = frozenset({"/.well-known/agent.json", "/.well-known/agent-card.json"})
_HEAVY_READ_PATHS = {
    "/api/history",
    "/api/digest/network",
    "/api/memory",
    "/api/chat/threads",
    "/api/v1/content/personas",
    "/api/v1/users",
}
_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _is_guarded_api_path(path: str) -> bool:
    return path.startswith("/api/") or path in _INTEROP_GUARDED_PATHS or path.startswith(("/mcp/", "/a2a/"))


def _is_m2m_enabled_path(path: str) -> bool:
    return path.startswith("/api/v1/") or path in _INTEROP_GUARDED_PATHS or path.startswith(("/mcp/", "/a2a/"))


def _canonical_base_url() -> str:
    """Return trusted canonical public base URL without reflecting arbitrary Host headers."""
    configured = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    if configured:
        return configured
    candidate = request.host_url.rstrip("/")
    if candidate in set(settings.get_allowed_origins()):
        return candidate
    return ""


def _actor_has_permission(permission: str) -> bool:
    eff_perms = getattr(g, "effective_permissions", None)
    if eff_perms is not None:
        return permission in eff_perms
    return has_permission(getattr(g, "current_role", None), permission)


def _error_response(
    error: str,
    message: str,
    status: int,
    *,
    details=None,
    retry_after: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
):
    payload: Dict[str, Any] = {
        "error": error,
        "message": message,
        "status": int(status),
        "request_id": getattr(g, "request_id", None),
    }
    if details is not None:
        payload["details"] = details
    if retry_after is not None:
        payload["retry_after"] = int(retry_after)
    if extra:
        payload.update(extra)
    resp = jsonify(payload)
    resp.status_code = int(status)
    if retry_after is not None:
        resp.headers["Retry-After"] = str(int(retry_after))
    return resp, int(status)


def _request_model(schema):
    raw_body = request.get_data()
    if raw_body and not request.is_json:
        raise UnsupportedMediaTypeError("Content-Type must be application/json")
    try:
        data = request.get_json(silent=True) if raw_body else {}
    except (RecursionError, UnicodeError):
        raise RequestValidationError("Invalid JSON encoding or nesting") from None
    if not isinstance(data, dict):
        raise RequestValidationError("Expected a JSON object")
    try:
        # Reject unpaired surrogate escapes before DB/provider encoding. Preserve
        # ordinary multilingual text and valid emoji; do not homoglyph-fold auth.
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (UnicodeError, RecursionError):
        raise RequestValidationError("Invalid JSON encoding or nesting") from None
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        # Never echo submitted passwords, provider keys, or raw payload values.
        safe_details = [
            {"loc": ".".join(str(part) for part in err.get("loc", ())), "type": str(err.get("type", "invalid"))}
            for err in exc.errors()[:10]
        ]
        raise RequestValidationError("Request fields do not satisfy the API contract", details=safe_details) from None


def _request_data(schema):
    return _request_model(schema).model_dump()


def _safe_digest_compare(a: Optional[str], b: Optional[str]) -> bool:
    """Timing-safe string comparison that encodes to UTF-8 to prevent non-ASCII string TypeError crashes."""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    try:
        return hmac.compare_digest(
            hashlib.sha256(a.encode("utf-8")).digest(),
            hashlib.sha256(b.encode("utf-8")).digest(),
        )
    except UnicodeError:
        return False


def _is_authed() -> bool:
    """Validate server-side session, live user active/role state, and verified tenant context."""
    cookie_val = request.cookies.get(SESSION_COOKIE) or ""
    session_data = session_store.validate_session(cookie_val)
    if session_data is None:
        return False
    tenant_id = session_data.get("tenant_id") or DEFAULT_TENANT_ID
    tenant_name = settings.TARGET_ORGANIZATION
    tenant_industry = settings.TARGET_INDUSTRY
    tenant = get_tenant(tenant_id)
    if tenant is None:
        if tenant_id != DEFAULT_TENANT_ID:
            return False
    else:
        if not tenant["is_active"]:
            return False
        if tenant_id == DEFAULT_TENANT_ID:
            # Default tenant reflects dynamic settings.TARGET_ORGANIZATION / TARGET_INDUSTRY.
            tenant_name = settings.TARGET_ORGANIZATION
            tenant_industry = settings.TARGET_INDUSTRY
        else:
            tenant_name = tenant["name"]
            tenant_industry = tenant["industry"]

    user_id = session_data.get("user_id")
    username = session_data.get("username") or ""
    role = session_data.get("role") or ""

    if isinstance(user_id, str) and user_id.startswith("bootstrap:"):
        env = (settings.ENVIRONMENT or "development").strip().lower()
        if tenant_id != DEFAULT_TENANT_ID or env not in ("development", "dev", "test", "testing") or has_any_users(DEFAULT_TENANT_ID):
            return False
    elif user_id:
        live_user = get_user_by_id(user_id, tenant_id)
        if live_user is None or not live_user["is_active"]:
            return False
        pw_changed_at = live_user.get("password_changed_at")
        if pw_changed_at:
            from datetime import datetime, timezone
            try:
                changed_ts = datetime.fromisoformat(str(pw_changed_at).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
                sess_created_at = float(session_data.get("created_at") or 0.0)
                if sess_created_at < changed_ts:
                    return False
            except (TypeError, ValueError):
                return False
        username = live_user["username"]
        role = live_user["role"]

    if role not in VALID_ROLES:
        return False

    g.current_user = username or settings.ADMIN_USER
    g.current_user_id = user_id
    g.current_role = role
    g.tenant_id = tenant_id
    g.target_org = tenant_name
    g.target_industry = tenant_industry
    g.session_token = cookie_val
    g.csrf_token = session_data.get("csrf_token") or ""
    prev_tok = getattr(g, "_tenant_ctx_token", None)
    if prev_tok is not None:
        reset_tenant_context(prev_tok)
    g._tenant_ctx_token = set_tenant_context(
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        tenant_industry=tenant_industry,
        user_id=g.current_user_id,
        username=g.current_user,
        role=g.current_role,
    )
    return True


def _get_client_context():
    """Return the peer address after trusted-only proxy normalization, if configured."""
    return request.remote_addr or "127.0.0.1", None


def _enforce_quotas(fan_out: int = 1):
    """
    Check visitor/M2M-client action quota and global live LLM capacity before performing LLM work.
    Returns HTTP 429 response tuple if quota is exceeded, else None.
    """
    client_ip, _ = _get_client_context()
    m2m_principal = getattr(g, "m2m_principal", None)
    visitor_limit_override = None
    if m2m_principal is not None:
        identity = f"m2m:{m2m_principal.tenant_id}:{m2m_principal.client_id}"
        visitor_limit_override = m2m_principal.daily_limit
    else:
        user_key = getattr(g, "current_user_id", None) or getattr(g, "current_user", None)
        if user_key:
            tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
            identity = f"user:{tid}:{user_key}"
        else:
            session_id = getattr(g, "session_token", None) or request.cookies.get(SESSION_COOKIE)
            if session_id:
                try:
                    identity = f"session:{SessionStore.hash_token(session_id)}"
                except UnicodeEncodeError:
                    identity = f"ip:{client_ip}"
            else:
                identity = f"ip:{client_ip}"

    # 1. Global Live LLM Capacity Reservation (provider-aware across Gemini, Vertex, Bedrock, Foundry):
    g.quota_reservation_id = None
    if settings.is_live_llm_configured():
        has_cap, res_id, retry_after = rate_limiter.reserve_capacity(fan_out)
        if not has_cap:
            metrics_registry.record_quota_exhausted("global_gemini")
            audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="global_gemini", fan_out=fan_out)
            prov_label = "Gemini" if (settings.LLM_PROVIDER or "gemini_api").strip().lower() == "gemini_api" else "LLM"
            return RateLimiter.make_429_response(
                retry_after,
                message=f"Insufficient global daily {prov_label} API quota remaining for workflow (needs {fan_out} calls)",
            )
        g.quota_reservation_id = res_id

    # 2. Visitor / M2M Client Action Quota: proportional to fan_out units PLUS IP abuse ceiling
    ip_limit_override = (
        max(int(settings.IP_DAILY_LIMIT), int(m2m_principal.daily_limit))
        if m2m_principal is not None
        else None
    )
    try:
        v_res = rate_limiter.acquire_visitor_action(
            identity,
            client_ip=client_ip,
            units=fan_out,
            visitor_limit_override=visitor_limit_override,
            ip_limit_override=ip_limit_override,
        )
    except Exception:
        if getattr(g, "quota_reservation_id", None):
            rate_limiter.release_reservation(g.quota_reservation_id)
            g.quota_reservation_id = None
        raise
    if not v_res.allowed:
        if getattr(g, "quota_reservation_id", None):
            rate_limiter.release_reservation(g.quota_reservation_id)
            g.quota_reservation_id = None
        metrics_registry.record_quota_exhausted(v_res.limit_type or "visitor_action")
        audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type=v_res.limit_type, fan_out=fan_out)
        eff_limit = visitor_limit_override if visitor_limit_override is not None else rate_limiter.visitor_daily_limit
        actor_label = "M2M client" if m2m_principal is not None else "visitor"
        msg = (
            f"Daily {actor_label} AI action limit reached ({eff_limit} actions/day)"
            if v_res.limit_type == "visitor_action"
            else "Daily IP address action limit reached (abuse ceiling)"
        )
        return RateLimiter.make_429_response(v_res.retry_after, message=msg)

    return None


@app.errorhandler(413)
def request_entity_too_large(error):
    return _error_response("payload_too_large", "Payload exceeds 64KB limit", 413)


@app.errorhandler(405)
def method_not_allowed(error):
    if _is_guarded_api_path(request.path) or request.path in _PUBLIC_WELL_KNOWN_PATHS:
        resp, status = _error_response("method_not_allowed", "Method not allowed", 405)
        valid_methods = getattr(error, "valid_methods", None)
        if valid_methods:
            resp.headers["Allow"] = ", ".join(sorted(valid_methods))
        return resp, status
    return error


@app.errorhandler(AppException)
def handle_app_exception(error: AppException):
    if isinstance(error, PromptInjectionError):
        audit_log("prompt_injection_rejected", level=logging.WARNING, path=request.path)
    if isinstance(error, UpstreamRateLimitError):
        lt = "global_quota" if isinstance(error, GlobalQuotaExhaustedError) else "upstream_provider"
        metrics_registry.record_quota_exhausted(lt)
        audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type=lt, path=request.path)
        msg = (
            str(error)
            if isinstance(error, GlobalQuotaExhaustedError)
            else "Upstream AI provider rate limit reached. Please try again later."
        )
        return RateLimiter.make_429_response(error.retry_after or 60, message=msg)
    if isinstance(error, UpstreamProviderError):
        return _error_response(
            "upstream_provider_error",
            "Upstream AI provider unavailable. Please try again later.",
            error.status_code or 502,
        )
    if isinstance(error, PersistenceError):
        return _error_response(
            "persistence_unavailable",
            "Could not store the result. Please try again later.",
            503,
        )
    return _error_response(
        getattr(error, "error_code", "application_error"),
        str(error),
        getattr(error, "status_code", 500),
        details=getattr(error, "details", None),
        retry_after=getattr(error, "retry_after", None),
    )


@app.errorhandler(Exception)
def handle_unexpected_exception(error: Exception):
    if isinstance(error, HTTPException):
        if _is_guarded_api_path(request.path) or request.path in _PUBLIC_WELL_KNOWN_PATHS:
            code = int(error.code or 500)
            return _error_response("http_error", error.description or "HTTP error", code)
        return error
    span = getattr(g, "_otel_span", None)
    if span is not None:
        set_span_error(span, error)
    audit_log("http_internal_error", level=logging.ERROR, exc_type=type(error).__name__, path=request.path)
    log.exception("Unhandled exception [request_id=%s]", getattr(g, "request_id", None))
    return _error_response("internal_error", "An internal server error occurred.", 500)


_AI_MUTATING_PATHS = {
    "/api/run", "/api/chat", "/api/triage", "/api/digest",
    "/api/v1/runs", "/api/v1/chat", "/api/v1/triage", "/api/v1/digest",
    "/api/v1/agents/social/content", "/api/v1/agents/social/content/stream",
}


def _csrf_is_valid(session_csrf: str) -> bool:
    """Enforce double-submit CSRF when enabled or when browser/CSRF headers are present."""
    browser_signal = (
        request.headers.get("Origin") is not None
        or request.headers.get("Sec-Fetch-Site") is not None
        or request.headers.get("X-CSRF-Token") is not None
    )
    if not (settings.csrf_enforced() or browser_signal):
        return True
    if not session_csrf:
        return False
    header_csrf = request.headers.get("X-CSRF-Token") or ""
    cookie_csrf = request.cookies.get(CSRF_COOKIE) or ""
    return _safe_digest_compare(header_csrf, session_csrf) and _safe_digest_compare(cookie_csrf, session_csrf)


@app.before_request
def _before_request():
    g._req_start = time.perf_counter()
    incoming_req_id = (request.headers.get("X-Request-Id") or "").strip()
    if incoming_req_id and _REQUEST_ID_RE.fullmatch(incoming_req_id) and redact_credentials(incoming_req_id) == incoming_req_id:
        g.request_id = incoming_req_id
    else:
        g.request_id = new_id()

    parent_ctx = extract_trace_context(request.headers)
    route_label = request.url_rule.rule if request.url_rule is not None else "/unmatched"
    tracer = otel_trace.get_tracer("assay.http")
    span = tracer.start_span(
        f"{request.method} {route_label}",
        context=parent_ctx,
        kind=SpanKind.SERVER,
        attributes={
            "http.request.method": request.method,
            "http.route": route_label,
        },
    )
    g._otel_span = span
    g._otel_token = otel_context.attach(otel_trace.set_span_in_context(span, parent_ctx))
    span_ctx = span.get_span_context()
    g.trace_id = f"{span_ctx.trace_id:032x}" if (span_ctx is not None and span_ctx.is_valid) else None
    clear_log_context()
    bind_log_context(request_id=g.request_id, trace_id=g.trace_id)

    path = request.path
    if request.method == "OPTIONS":
        return None
    m2m_allowed_here = _is_m2m_enabled_path(path)
    m2m_header_present = m2m_allowed_here and (
        (request.headers.get("Authorization") is not None and str(request.headers.get("Authorization")) != "")
        or (request.headers.get("X-API-Key") is not None and str(request.headers.get("X-API-Key")) != "")
    )
    if _is_guarded_api_path(path) and request.method not in {"GET", "HEAD", "OPTIONS"} and (
        not m2m_header_present or path in _OPEN_API_PATHS
    ):
        origin = request.headers.get("Origin")
        allowed = set(settings.get_allowed_origins())
        env_norm = (settings.ENVIRONMENT or "development").strip().lower()
        if env_norm in ("development", "dev", "test", "testing"):
            allowed.add(request.host_url.rstrip("/"))
        if (origin is not None and origin not in allowed) or (
            origin is None and request.headers.get("Sec-Fetch-Site") == "cross-site"
        ):
            audit_log("auth_forbidden", level=logging.WARNING, reason="origin_not_allowed", path=path, method=request.method)
            return _error_response("origin_not_allowed", "Request origin is not allowed.", 403)
    if _is_guarded_api_path(path) and path not in _OPEN_API_PATHS:
        if not m2m_allowed_here and (request.headers.get("Authorization") or "").strip():
            audit_log("auth_unauthorized", level=logging.WARNING, path=path, method=request.method, reason="authorization_not_supported_on_legacy_route")
            return _error_response("authentication_required", "Authentication required", 401)
        m2m_supplied, m2m_principal, m2m_reason = (
            extract_and_authenticate_m2m(request.headers) if m2m_allowed_here else (False, None, None)
        )
        if m2m_supplied:
            if m2m_principal is None:
                audit_log(
                    "auth_unauthorized",
                    level=logging.WARNING,
                    path=path,
                    method=request.method,
                    reason=m2m_reason or "invalid_m2m_credentials",
                )
                resp, code = _error_response("authentication_required", "Authentication required", 401)
                resp.headers["WWW-Authenticate"] = 'Bearer realm="assay"'
                return resp, code
            g.auth_method = m2m_principal.auth_method
            g.m2m_principal = m2m_principal
            g.current_user = m2m_principal.subject
            g.current_user_id = m2m_principal.client_id
            g.current_role = m2m_principal.role
            g.effective_permissions = m2m_principal.effective_permissions
            g.tenant_id = m2m_principal.tenant_id
            g.target_org = m2m_principal.tenant_name
            g.target_industry = m2m_principal.tenant_industry
            g.csrf_token = ""
            prev_tok = getattr(g, "_tenant_ctx_token", None)
            if prev_tok is not None:
                reset_tenant_context(prev_tok)
            g._tenant_ctx_token = set_tenant_context(
                tenant_id=m2m_principal.tenant_id,
                tenant_name=m2m_principal.tenant_name,
                tenant_industry=m2m_principal.tenant_industry,
                user_id=m2m_principal.client_id,
                username=m2m_principal.subject,
                role=m2m_principal.role,
            )
            bind_log_context(tenant_id=g.tenant_id, user_id=g.current_user_id)
            m2m_burst = rate_limiter.check_endpoint_burst(
                "m2m",
                f"{m2m_principal.tenant_id}:{m2m_principal.client_id}",
                m2m_principal.burst_limit,
                60,
            )
            if not m2m_burst.allowed:
                metrics_registry.record_quota_exhausted("m2m_burst")
                audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="m2m_burst", path=path)
                return RateLimiter.make_429_response(
                    m2m_burst.retry_after,
                    message="M2M client burst rate limit exceeded. Please try again later.",
                )
        else:
            if not _is_authed():
                audit_log("auth_unauthorized", level=logging.WARNING, path=path, method=request.method)
                resp, code = _error_response("authentication_required", "Authentication required", 401)
                if m2m_allowed_here:
                    resp.headers["WWW-Authenticate"] = 'Bearer realm="assay"'
                return resp, code
            g.auth_method = "session"
            g.m2m_principal = None
            g.effective_permissions = ROLE_PERMISSIONS.get(getattr(g, "current_role", ""), frozenset())
            bind_log_context(tenant_id=getattr(g, "tenant_id", None), user_id=getattr(g, "current_user_id", None))
            if request.method not in {"GET", "HEAD", "OPTIONS"} and not _csrf_is_valid(getattr(g, "csrf_token", "") or ""):
                audit_log("auth_forbidden", level=logging.WARNING, reason="csrf_token_invalid", path=path, method=request.method)
                return _error_response("csrf_token_invalid", "Missing or invalid CSRF token.", 403)
            if path in _INTEROP_GUARDED_PATHS:
                client_ip, _ = _get_client_context()
                cookie_actor = getattr(g, "current_user_id", None) or getattr(g, "current_user", None) or client_ip
                interop_burst = rate_limiter.check_endpoint_burst(
                    "interop_cookie",
                    f"{getattr(g, 'tenant_id', DEFAULT_TENANT_ID)}:{cookie_actor}",
                    settings.M2M_DEFAULT_BURST_LIMIT,
                    60,
                )
                if not interop_burst.allowed:
                    metrics_registry.record_quota_exhausted("interop_burst")
                    audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="interop_burst", path=path)
                    return RateLimiter.make_429_response(
                        interop_burst.retry_after,
                        message="Too many interop requests. Please slow down and try again.",
                    )

        role = getattr(g, "current_role", None)
        if not _actor_has_permission("read"):
            audit_log("auth_forbidden", level=logging.WARNING, reason="forbidden_role", role=role, path=path, method=request.method)
            return _error_response("forbidden_role", "Insufficient role permissions.", 403)
        if request.method == "GET" and path in _HEAVY_READ_PATHS:
            client_ip, _ = _get_client_context()
            burst = rate_limiter.check_endpoint_burst("read", client_ip, settings.READ_BURST_LIMIT, 60)
            if not burst.allowed:
                metrics_registry.record_quota_exhausted("read_burst")
                audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="read_burst", path=path)
                return RateLimiter.make_429_response(
                    burst.retry_after,
                    message="Too many read requests. Please slow down and try again.",
                )
        if request.method == "POST" and path in _AI_MUTATING_PATHS and not _actor_has_permission("execute_ai"):
            audit_log("auth_forbidden", level=logging.WARNING, reason="execute_ai_denied", role=role, path=path)
            return _error_response("forbidden_role", "Insufficient role permissions for AI execution.", 403)
        if request.method == "POST" and (
            path.startswith("/api/decisions/") or path.startswith("/api/v1/decisions/")
        ) and path.endswith("/review"):
            if not _actor_has_permission("review_decision"):
                audit_log("auth_forbidden", level=logging.WARNING, reason="review_decision_denied", role=role, path=path)
                return _error_response("forbidden_role", "Only cmo_reviewer or admin roles may review decisions.", 403)
        if request.method == "POST" and path.startswith("/api/v1/content/") and path.endswith("/resume"):
            if not _actor_has_permission("review_decision"):
                audit_log("auth_forbidden", level=logging.WARNING, reason="resume_content_denied", role=role, path=path)
                return _error_response("forbidden_role", "Only cmo_reviewer or admin roles may resume escalated content.", 403)
        if path.startswith("/api/v1/m2m/keys"):
            if not _actor_has_permission("manage_users"):
                audit_log("auth_forbidden", level=logging.WARNING, reason="manage_m2m_keys_denied", role=role, path=path)
                return _error_response("forbidden_role", "Only admin role with manage_users permission may manage M2M keys.", 403)
        if path.startswith("/api/v1/users"):
            if not _actor_has_permission("manage_users"):
                audit_log("auth_forbidden", level=logging.WARNING, reason="manage_users_denied", role=role, path=path)
                return _error_response("forbidden_role", "Only admin role with manage_users permission may manage users.", 403)


@app.teardown_request
def _teardown_tenant_context(exc=None):
    span = getattr(g, "_otel_span", None)
    if span is not None:
        if exc is not None:
            set_span_error(span, exc)
        try:
            span.end()
        except Exception:
            pass
        g._otel_span = None
    otel_tok = getattr(g, "_otel_token", None)
    if otel_tok is not None:
        try:
            otel_context.detach(otel_tok)
        except Exception:
            pass
        g._otel_token = None
    clear_log_context()
    tok = getattr(g, "_tenant_ctx_token", None)
    if tok is not None:
        reset_tenant_context(tok)
        g._tenant_ctx_token = None


@app.after_request
def _response_boundaries(response):
    req_start = getattr(g, "_req_start", None)
    dur = max(0.0, time.perf_counter() - req_start) if req_start is not None else 0.0
    route_tmpl = request.url_rule.rule if request.url_rule is not None else "/unmatched"
    metrics_registry.record_http(request.method, route_tmpl, response.status_code, dur)

    span = getattr(g, "_otel_span", None)
    if span is not None:
        try:
            span.set_attribute("http.route", route_tmpl)
            span.set_attribute("http.response.status_code", int(response.status_code))
            if int(response.status_code) >= 500:
                span.set_status(Status(StatusCode.ERROR))
        except Exception:
            pass

    response.headers["X-Request-Id"] = getattr(g, "request_id", None) or new_id()
    injected = inject_trace_headers()
    if "traceparent" in injected:
        response.headers.setdefault("traceparent", injected["traceparent"])
    if request.path not in ("/healthz", "/readyz"):
        audit_log(
            "http_request",
            method=request.method,
            route=route_tmpl,
            status=int(response.status_code),
            duration_ms=round(dur * 1000.0, 2),
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path == "/api/v1/docs":
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; script-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
    elif _is_guarded_api_path(request.path) or request.path in _PUBLIC_WELL_KNOWN_PATHS:
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
    else:
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://api.fontshare.com https://fonts.googleapis.com; "
            "font-src 'self' data: https://cdn.fontshare.com https://api.fontshare.com https://fonts.gstatic.com; "
            "img-src 'self' data: blob: https:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'self'; form-action 'self'",
        )
    if request.is_secure or settings.SESSION_COOKIE_SECURE:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if _is_guarded_api_path(request.path):
        # Includes authentication errors, exports, MCP, A2A, and health; never let shared
        # caches replay another principal's session/token/decision response.
        response.headers["Cache-Control"] = "no-store, private"
        response.vary.add("Cookie")
        response.vary.add("Authorization")
    return response


@app.route("/api/me", methods=["GET"])
def api_me():
    if _is_authed():
        username = getattr(g, "current_user", settings.ADMIN_USER)
        return jsonify({
            "authenticated": True,
            "username": username,
            "role": getattr(g, "current_role", "admin"),
            "tenant_id": getattr(g, "tenant_id", DEFAULT_TENANT_ID),
            "organization": getattr(g, "target_org", settings.TARGET_ORGANIZATION),
            "industry": getattr(g, "target_industry", settings.TARGET_INDUSTRY),
        })
    return jsonify({"authenticated": False})


def _resolve_lockout_tenant_id(tenant_slug: Optional[str]) -> str:
    if not tenant_slug:
        return DEFAULT_TENANT_ID
    tenant = get_tenant(tenant_slug)
    if tenant is not None:
        return str(tenant["id"])
    return tenant_slug.strip().lower() or DEFAULT_TENANT_ID


@app.route("/api/login", methods=["POST"])
def api_login():
    client_ip, _ = _get_client_context()
    burst = rate_limiter.check_endpoint_burst("login", client_ip, settings.LOGIN_BURST_LIMIT, 60)
    if not burst.allowed:
        metrics_registry.record_quota_exhausted("login_burst")
        audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="login_burst", path="/api/login")
        return RateLimiter.make_429_response(
            burst.retry_after, message="Too many login requests. Please try again later."
        )
    allowed, retry_after = login_rate_limiter.check(client_ip)
    if not allowed:
        metrics_registry.record_quota_exhausted("login_lockout")
        audit_log("auth_login_lockout", level=logging.WARNING, retry_after=retry_after)
        resp, code = RateLimiter.make_429_response(
            retry_after, message="Too many failed login attempts. Please try again later."
        )
        return resp, code

    data = _request_data(LoginRequestSchema)
    user = (data.get("username") or "").strip()
    pwd = data.get("password") or ""
    tenant_slug = (data.get("tenant") or "").strip() or None
    acct_key = login_rate_limiter.account_key(_resolve_lockout_tenant_id(tenant_slug), user)
    acct_allowed, acct_retry = login_rate_limiter.check(acct_key)
    if not acct_allowed:
        metrics_registry.record_quota_exhausted("login_lockout")
        audit_log("auth_login_lockout", level=logging.WARNING, retry_after=acct_retry, scope="account")
        resp, code = RateLimiter.make_429_response(
            acct_retry, message="Too many failed login attempts. Please try again later."
        )
        return resp, code

    auth_start_ts = time.time()
    auth_user = authenticate_user(
        user,
        pwd,
        tenant_slug=tenant_slug,
        compare_fn=hmac.compare_digest,
    )
    if auth_user is not None:
        login_rate_limiter.record_success(client_ip)
        login_rate_limiter.record_success(acct_key)
        prior_cookie = request.cookies.get(SESSION_COOKIE)
        if prior_cookie:
            session_store.revoke_session(prior_cookie)
        csrf_token = secrets.token_urlsafe(32)
        token = session_store.create_session(
            auth_user["username"],
            user_id=auth_user["user_id"],
            tenant_id=auth_user["tenant_id"],
            role=auth_user["role"],
            csrf_token=csrf_token,
            created_at=auth_start_ts,
        )
        resp = jsonify({
            "success": True,
            "username": auth_user["username"],
            "role": auth_user["role"],
            "tenant_id": auth_user["tenant_id"],
            "csrf_token": csrf_token,
        })
        resp.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=86400,
            httponly=True,
            samesite="Lax",
            secure=settings.SESSION_COOKIE_SECURE,
        )
        resp.set_cookie(
            CSRF_COOKIE,
            csrf_token,
            max_age=86400,
            httponly=False,
            samesite="Lax",
            secure=settings.SESSION_COOKIE_SECURE,
        )
        audit_log(
            "auth_login_success",
            tenant_id=auth_user["tenant_id"],
            user_id=auth_user["user_id"],
            role=auth_user["role"],
        )
        return resp

    admitted_ip, retry_ip = login_rate_limiter.record_failure_if_allowed(client_ip)
    admitted_acct, retry_acct = login_rate_limiter.record_failure_if_allowed(acct_key)
    if not admitted_ip or not admitted_acct:
        retry_after = max(retry_ip, retry_acct, 1)
        metrics_registry.record_quota_exhausted("login_lockout")
        audit_log("auth_login_lockout", level=logging.WARNING, retry_after=retry_after)
        resp, code = RateLimiter.make_429_response(
            retry_after, message="Too many failed login attempts. Please try again later."
        )
        return resp, code
    audit_log("auth_login_failed", level=logging.WARNING)
    return jsonify({"error": "Invalid credentials"}), 401


@app.route("/api/logout", methods=["POST"])
def api_logout():
    cookie_val = request.cookies.get(SESSION_COOKIE)
    if cookie_val:
        if settings.csrf_enforced() or any(
            request.headers.get(h) is not None for h in ("Origin", "Sec-Fetch-Site", "X-CSRF-Token")
        ):
            session_data = session_store.validate_session(cookie_val)
            if session_data and session_data.get("csrf_token") and not _csrf_is_valid(session_data["csrf_token"]):
                return jsonify({"error": "csrf_token_invalid", "message": "Missing or invalid CSRF token."}), 403
        session_store.revoke_session(cookie_val)
    resp = jsonify({"success": True})
    resp.delete_cookie(
        SESSION_COOKIE,
        httponly=True,
        samesite="Lax",
        secure=settings.SESSION_COOKIE_SECURE,
    )
    resp.delete_cookie(
        CSRF_COOKIE,
        httponly=False,
        samesite="Lax",
        secure=settings.SESSION_COOKIE_SECURE,
    )
    return resp


from app.db.backend import check_pg_ready, is_postgres
from app.db.redis_client import check_redis_ready, is_redis_enabled


def _check_db_ready() -> bool:
    """Verify database connectivity (PostgreSQL or SQLite) and core schema tables within 2s."""
    if is_postgres():
        return check_pg_ready(timeout=2.0)
    if not settings.DB_PATH.is_file():
        return False
    try:
        db_uri = f"{settings.DB_PATH.resolve().as_uri()}?mode=ro"
        with contextlib.closing(sqlite3.connect(db_uri, uri=True, timeout=2.0)) as conn:
            conn.execute("PRAGMA busy_timeout = 2000;")
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('decisions', 'sessions', 'knowledge_units')"
            ).fetchall()
            return len(rows) == 3
    except Exception:
        log.exception("Database readiness probe failed")
        return False


def _readiness_payload() -> Tuple[Dict[str, Any], int]:
    db_ok = _check_db_ready()
    redis_used = is_redis_enabled()
    redis_ok = check_redis_ready() if redis_used else True
    all_ok = db_ok and redis_ok
    payload: Dict[str, Any] = {
        "status": "ready" if all_ok else "unhealthy",
        "database": "connected" if db_ok else "unavailable",
    }
    if redis_used:
        payload["redis"] = "connected" if redis_ok else "unavailable"
    return payload, (200 if all_ok else 503)


@app.route("/healthz", methods=["GET"])
def healthz():
    """Fast process liveness probe (zero database or external dependency calls)."""
    resp = jsonify({"status": "alive", "version": settings.VERSION})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/readyz", methods=["GET"])
def readyz():
    """Readiness probe verifying database (and Redis when configured) connectivity."""
    payload, status = _readiness_payload()
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp, status


def _is_loopback_peer() -> bool:
    """True only when the immediate socket peer is loopback and no proxy forwarded headers are present."""
    if any(h in request.headers for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP")):
        return False
    raw_peer = request.environ.get("assay.socket_peer") or request.environ.get("REMOTE_ADDR") or ""
    try:
        addr = ipaddress.ip_address(raw_peer)
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return addr.is_loopback
    except ValueError:
        return False


@app.route("/metrics", methods=["GET"])
def metrics():
    """Prometheus scrape endpoint protected by bearer token, direct loopback, or admin role."""
    configured_token = (settings.METRICS_AUTH_TOKEN or "").strip()
    if configured_token:
        auth_header = (request.headers.get("Authorization") or "").strip()
        scheme, _, presented = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not _safe_digest_compare(presented.strip(), configured_token):
            audit_log("auth_unauthorized", level=logging.WARNING, path="/metrics", reason="invalid_metrics_token")
            resp = Response("Unauthorized\n", status=401, mimetype="text/plain")
            resp.headers["Cache-Control"] = "no-store, private"
            return resp
    else:
        allowed = _is_loopback_peer() or (_is_authed() and getattr(g, "current_role", None) == "admin")
        if not allowed:
            audit_log("auth_forbidden", level=logging.WARNING, path="/metrics", reason="metrics_access_denied")
            resp = Response("Forbidden\n", status=403, mimetype="text/plain")
            resp.headers["Cache-Control"] = "no-store, private"
            return resp

    resp = Response(metrics_registry.render_prometheus(), status=200, mimetype=CONTENT_TYPE_PROMETHEUS)
    resp.headers["Cache-Control"] = "no-store, private"
    return resp


@app.route("/api/health", methods=["GET"])
def health():
    probe, status = _readiness_payload()
    ready = status == 200
    payload: Dict[str, Any] = {
        "status": "healthy" if ready else "degraded",
        "database": probe["database"],
        "version": settings.VERSION,
        "project": settings.PROJECT_NAME,
    }
    if "redis" in probe:
        payload["redis"] = probe["redis"]
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp, status


def _wants_async(data: Dict[str, Any]) -> bool:
    if data.get("async_mode"):
        return True
    prefer = (request.headers.get("Prefer") or "").lower()
    return "respond-async" in prefer


def _run_idempotent(payload_dict: Dict[str, Any], fn: Callable[[], Tuple[Dict[str, Any], int, Dict[str, str]]]):
    """Deduplicate mutating POST calls when Idempotency-Key header is supplied."""
    idem_key = parse_idempotency_key(request.headers.get("Idempotency-Key"))
    if idem_key is None:
        result = fn()
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], Response):
            return result
        body, status, headers = result
        resp = jsonify(body)
        resp.status_code = status
        for k, v in headers.items():
            resp.headers[k] = v
        return resp, status

    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    user_scope = str(getattr(g, "current_user_id", None) or getattr(g, "current_user", None) or "anon")
    route_key = f"{request.method}:{request.path}"
    req_hash = hash_request_payload(payload_dict)

    action, cached = idempotency_store.begin(tid, user_scope, route_key, idem_key, req_hash)
    if action == "replay" and cached is not None:
        status, body = cached
        resp = jsonify(body)
        resp.status_code = status
        resp.headers["X-Idempotent-Replayed"] = "true"
        if status == 202 and isinstance(body, dict) and body.get("job_id"):
            resp.headers["Location"] = f"/api/v1/jobs/{body['job_id']}"
            resp.headers["Retry-After"] = "2"
        return resp, status

    try:
        result = fn()
    except Exception:
        idempotency_store.abort(tid, user_scope, route_key, idem_key, request_hash=req_hash)
        raise

    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], Response):
        idempotency_store.abort(tid, user_scope, route_key, idem_key, request_hash=req_hash)
        return result

    body, status, headers = result
    if 200 <= status < 300:
        idempotency_store.complete(tid, user_scope, route_key, idem_key, status, body, request_hash=req_hash)
    else:
        idempotency_store.abort(tid, user_scope, route_key, idem_key, request_hash=req_hash)
    resp = jsonify(body)
    resp.status_code = status
    for k, v in headers.items():
        resp.headers[k] = v
    return resp, status


def _dispatch_async_job(
    job_type: str,
    fn: Callable[[], Dict[str, Any]],
    *,
    payload_spec: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], int, Dict[str, str]]:
    """Create a persistent job, transfer quota reservation, and dispatch to Redis worker or thread pool."""
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    uid = getattr(g, "current_user_id", None)
    uname = getattr(g, "current_user", None)
    role = getattr(g, "current_role", None)
    t_org = getattr(g, "target_org", settings.TARGET_ORGANIZATION)
    t_ind = getattr(g, "target_industry", settings.TARGET_INDUSTRY)
    job = job_manager.create_job(tenant_id=tid, user_id=uid, username=uname, job_type=job_type)
    # Transfer quota reservation ownership only AFTER enqueue/submit succeeds.
    res_id = getattr(g, "quota_reservation_id", None)
    if payload_spec is not None and job_manager.should_use_redis_queue():
        try:
            job_manager.enqueue_redis_job(
                job["id"],
                job_type=job_type,
                payload_spec=payload_spec,
                tenant_id=tid,
                tenant_name=t_org,
                tenant_industry=t_ind,
                user_id=uid,
                username=uname,
                role=role,
                reservation_id=res_id,
                deadline_seconds=settings.ASYNC_JOB_DEADLINE_SECONDS,
                request_id=getattr(g, "request_id", None),
            )
            g.quota_reservation_id = None
        except Exception:
            try:
                job_manager.update_job(
                    job["id"],
                    tid,
                    status="failed",
                    progress_stage="failed",
                    error={"error": "queue_unavailable", "message": "Could not enqueue background job.", "status": 503},
                )
            except Exception:
                log.exception("Failed to mark job %s failed after enqueue error", job["id"])
            if res_id:
                try:
                    rate_limiter.release_reservation(res_id)
                except Exception:
                    log.exception("Failed to release reservation %s after enqueue error", res_id)
                g.quota_reservation_id = None
            raise
    else:
        g.quota_reservation_id = None
        job_manager.submit(
            job["id"],
            tenant_id=tid,
            tenant_name=t_org,
            tenant_industry=t_ind,
            user_id=uid,
            username=uname,
            role=role,
            fn=fn,
            reservation_id=res_id,
            deadline_seconds=settings.ASYNC_JOB_DEADLINE_SECONDS,
        )
    body = {
        "success": True,
        "job_id": job["id"],
        "status": job["status"],
        "links": {
            "status": f"/api/v1/jobs/{job['id']}",
            "events": f"/api/v1/jobs/{job['id']}/events",
        },
    }
    headers = {"Location": f"/api/v1/jobs/{job['id']}", "Retry-After": "2"}
    return body, 202, headers


def _validate_social_options(opts: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not opts:
        return opts
    cleaned = dict(opts)
    if cleaned.get("inline_briefs"):
        briefs = []
        for item in cleaned["inline_briefs"]:
            b = dict(item)
            if b.get("title"):
                b["title"] = validate_prompt(b["title"], max_chars=200)
            if b.get("content"):
                b["content"] = validate_prompt(b["content"], max_chars=2000)
            briefs.append(b)
        cleaned["inline_briefs"] = briefs
    if cleaned.get("standing_rules"):
        cleaned["standing_rules"] = [validate_prompt(r, max_chars=1000) for r in cleaned["standing_rules"]]
    if cleaned.get("custom_persona"):
        cp = dict(cleaned["custom_persona"])
        for field in ("label", "tone", "vocabulary_register", "cta_style"):
            if isinstance(cp.get(field), str):
                cp[field] = validate_prompt(cp[field], max_chars=500)
        for list_field in ("anticipated_objections", "forbidden_phrases"):
            if isinstance(cp.get(list_field), list):
                cp[list_field] = [validate_prompt(x, max_chars=200) if isinstance(x, str) else x for x in cp[list_field]]
        cleaned["custom_persona"] = cp
    if cleaned.get("voice_rules") and isinstance(cleaned["voice_rules"], dict):
        vr = dict(cleaned["voice_rules"])
        for list_field in ("tone_overrides", "required_terms", "banned_terms"):
            if isinstance(vr.get(list_field), list):
                vr[list_field] = [validate_prompt(x, max_chars=200) if isinstance(x, str) else x for x in vr[list_field]]
        cleaned["voice_rules"] = vr
    if isinstance(cleaned.get("thread_id"), str) and cleaned["thread_id"]:
        cleaned["thread_id"] = validate_prompt(cleaned["thread_id"], max_chars=128).strip()
    return cleaned


def _execute_run(data: Dict[str, Any], *, allow_async: bool = False, validate_output: bool = False):
    goal = (data.get("goal") or "").strip()
    agent_type = (data.get("agent_type") or "branding").strip()
    provider = settings.DEFAULT_MODEL
    client_ip, _ = _get_client_context()

    goal = validate_prompt(goal).strip()
    if not goal:
        raise RequestValidationError("Goal statement is required")
    social_opts = _validate_social_options(data.get("social_options")) if data.get("social_options") is not None else None

    def _op():
        fan_out = 1
        if agent_type == "social" and data.get("social_options") is not None:
            opts = data.get("social_options") or {}
            qmode = opts.get("quality_mode") or "fast"
            fan_out = int(QUALITY_BUDGETS.get(qmode, QUALITY_BUDGETS["fast"])["fan_out"])
        quota_err = _enforce_quotas(fan_out=fan_out)
        if quota_err:
            return quota_err

        tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
        t_org = getattr(g, "target_org", settings.TARGET_ORGANIZATION)
        t_ind = getattr(g, "target_industry", settings.TARGET_INDUSTRY)
        c_user = getattr(g, "current_user", None)
        c_uid = getattr(g, "current_user_id", None)
        req_id = getattr(g, "request_id", None)

        def _work():
            res = swarm_engine.run(
                goal_statement=goal,
                agent_type=agent_type,
                provider=provider,
                client_ip=client_ip,
                request_id=req_id,
                tenant_id=tid,
                target_org=t_org,
                target_industry=t_ind,
                created_by=c_user,
                created_by_user_id=c_uid,
                social_options=social_opts,
            )
            if validate_output:
                RunResponseSchema.model_validate(res)
            return res

        if allow_async and _wants_async(data):
            spec = {
                "goal_statement": goal,
                "agent_type": agent_type,
                "provider": provider,
                "client_ip": client_ip,
                "request_id": req_id,
                "tenant_id": tid,
                "target_org": t_org,
                "target_industry": t_ind,
                "created_by": c_user,
                "created_by_user_id": c_uid,
                "social_options": social_opts,
            }
            return _dispatch_async_job("run", _work, payload_spec=spec)

        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                return _work(), 200, {}
        finally:
            res_id = getattr(g, "quota_reservation_id", None)
            if res_id:
                rate_limiter.release_reservation(res_id)

    return _run_idempotent(
        {
            "goal": goal,
            "agent_type": agent_type,
            "social_options": data.get("social_options"),
            "async": allow_async and _wants_async(data),
        },
        _op,
    )


@app.route("/api/run", methods=["POST"])
def api_run():
    data = _request_data(RunRequestSchema)
    return _execute_run(data, allow_async=False, validate_output=False)


@app.route("/api/v1/runs", methods=["POST"])
def api_v1_runs():
    data = _request_data(V1RunRequestSchema)
    return _execute_run(data, allow_async=True, validate_output=True)


def _parse_ascii_int_param(raw: Optional[str], *, name: str, default: int, min_value: int = 0) -> int:
    if raw is None or raw == "":
        return default
    cleaned = raw.strip()
    if not _ASCII_DIGITS_RE.fullmatch(cleaned):
        raise RequestValidationError(f"Query parameter '{name}' must be a non-negative ASCII integer")
    val = int(cleaned)
    if val < min_value:
        raise RequestValidationError(f"Query parameter '{name}' must be >= {min_value}")
    return val


@app.route("/api/history", methods=["GET"])
def api_history():
    limit = min(200, _parse_ascii_int_param(request.args.get("limit"), name="limit", default=50, min_value=1))
    offset = _parse_ascii_int_param(request.args.get("offset"), name="offset", default=0, min_value=0)
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    history = get_all_decisions(limit=limit, offset=offset, tenant_id=tid, include_result=False)
    total = count_decisions(tenant_id=tid)
    has_more = (offset + len(history)) < total
    next_offset = (offset + len(history)) if has_more else None
    return jsonify({
        "success": True,
        "history": history,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        "next_offset": next_offset,
    })


@app.route("/api/decisions/<decision_id>", methods=["GET"])
def api_decision_detail(decision_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    decision = get_decision(decision_id, tenant_id=tid)
    if decision is None:
        return jsonify({"error": "unknown decision"}), 404
    return jsonify({"success": True, "decision": decision})


def _execute_decision_review(decision_id: str, data: Dict[str, Any]):
    reason = data["reason"]
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    m2m = getattr(g, "m2m_principal", None)

    def _op():
        if not review_decision(
            decision_id,
            data["status"],
            g.current_user,
            reason,
            reviewer_user_id=getattr(g, "current_user_id", None),
            owner_username=getattr(m2m, "owner_username", None),
            owner_user_id=getattr(m2m, "owner_user_id", None),
            tenant_id=tid,
        ):
            raise NotFoundError("unknown decision")
        return {"success": True, "decision": get_decision(decision_id, tenant_id=tid)}, 200, {}

    return _run_idempotent({"decision_id": decision_id, "status": data["status"], "reason": reason}, _op)


@app.route("/api/decisions/<decision_id>/review", methods=["POST"])
def api_decision_review(decision_id):
    data = _request_data(DecisionReviewRequestSchema)
    return _execute_decision_review(decision_id, data)


@app.route("/api/v1/decisions/<decision_id>/review", methods=["POST"])
def api_v1_decision_review(decision_id):
    data = _request_data(V1DecisionReviewRequestSchema)
    return _execute_decision_review(decision_id, data)


@app.route("/api/export/markdown", methods=["POST"])
def api_export_markdown():
    d = _request_data(ExportRequestSchema)
    raw_decision = d.get("decision") if isinstance(d.get("decision"), dict) else {}
    decision_id = str(d.get("decision_id") or d.get("id") or raw_decision.get("id") or "").strip()
    if not decision_id:
        return jsonify({"error": "decision_id is required"}), 400

    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    record = get_decision(decision_id, tenant_id=tid)
    if record is None:
        return jsonify({"error": "unknown decision"}), 404

    result_obj = record.get("result") if isinstance(record.get("result"), dict) else {}
    positioning = result_obj.get("positioning") if isinstance(result_obj.get("positioning"), dict) else {}
    statement = positioning.get("statement") or record.get("selected_option") or ""
    md = (
        f"# Positioning Strategy Brief\n\n"
        f"**Strategy:** {record.get('selected_option') or 'N/A'}\n"
        f"**Confidence:** {record.get('confidence') or 'N/A'}\n"
        f"**Escalated to CMO:** {bool(record.get('escalated', False))}\n\n"
        f"## Business Goal\n{record.get('goal_statement') or ''}\n\n"
        f"## Positioning Statement\n{statement}\n\n"
        f"## Strategic Rationale\n{record.get('rationale') or ''}\n\n"
        f"## Identified Risks\n{record.get('risks') or ''}\n"
    )
    # Sanitize ID against CRLF injection and hostile header characters
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", str(record["id"])).strip("_") or "export"
    filename = f"positioning-brief-{safe_id}.md"
    return Response(
        md,
        mimetype="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/api/digest/network", methods=["GET"])
def api_digest_network():
    return jsonify({
        "success": True,
        **build_network(
            target_org=getattr(g, "target_org", settings.TARGET_ORGANIZATION),
            tenant_id=getattr(g, "tenant_id", DEFAULT_TENANT_ID),
        ),
    })


def _execute_digest(data: Dict[str, Any], *, allow_async: bool = False, validate_output: bool = False):
    provider = settings.DEFAULT_MODEL
    client_ip, _ = _get_client_context()

    def _op():
        quota_err = _enforce_quotas(fan_out=6)
        if quota_err:
            return quota_err

        tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
        t_org = getattr(g, "target_org", settings.TARGET_ORGANIZATION)
        t_ind = getattr(g, "target_industry", settings.TARGET_INDUSTRY)
        req_id = getattr(g, "request_id", None)

        def _work():
            res = run_digest(
                provider=provider,
                client_ip=client_ip,
                request_id=req_id,
                tenant_id=tid,
                target_org=t_org,
                target_industry=t_ind,
            )
            if validate_output:
                DigestResponseSchema.model_validate(res)
            return res

        if allow_async and _wants_async(data):
            spec = {
                "provider": provider,
                "client_ip": client_ip,
                "request_id": req_id,
                "tenant_id": tid,
                "target_org": t_org,
                "target_industry": t_ind,
            }
            return _dispatch_async_job("digest", _work, payload_spec=spec)

        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                return _work(), 200, {}
        finally:
            res_id = getattr(g, "quota_reservation_id", None)
            if res_id:
                rate_limiter.release_reservation(res_id)

    return _run_idempotent({"async": allow_async and _wants_async(data)}, _op)


@app.route("/api/digest", methods=["POST"])
def api_digest():
    data = _request_data(DigestRequestSchema)
    return _execute_digest(data, allow_async=False, validate_output=False)


@app.route("/api/v1/digest", methods=["POST"])
def api_v1_digest():
    data = _request_data(V1DigestRequestSchema)
    return _execute_digest(data, allow_async=True, validate_output=True)


def _execute_chat(data: Dict[str, Any], *, validate_output: bool = False):
    message = (data.get("message") or "").strip()
    provider = settings.DEFAULT_MODEL
    agent_type = (data.get("agent") or "branding").strip()
    thread_id = data.get("thread_id") or None
    client_ip, _ = _get_client_context()

    if not message:
        raise RequestValidationError("message is required")
    message = validate_prompt(message)

    if agent_type not in AGENT_REGISTRY:
        raise RequestValidationError(f"unknown agent: {agent_type}")
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    if thread_id:
        existing_thread = store.get_thread(thread_id, tenant_id=tid)
        expected_ns = store.agent_ns(agent_type, tenant_id=tid)
        if existing_thread is None or existing_thread.get("namespace") != expected_ns:
            raise RequestValidationError("unknown thread for agent")

    def _op():
        quota_err = _enforce_quotas(fan_out=1)
        if quota_err:
            return quota_err
        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                res = run_chat(
                    agent_type=agent_type,
                    message=message,
                    thread_id=thread_id,
                    provider=provider,
                    client_ip=client_ip,
                    request_id=getattr(g, "request_id", None),
                    tenant_id=tid,
                    target_org=getattr(g, "target_org", settings.TARGET_ORGANIZATION),
                    target_industry=getattr(g, "target_industry", settings.TARGET_INDUSTRY),
                    created_by=getattr(g, "current_user", None),
                    created_by_user_id=getattr(g, "current_user_id", None),
                    audience_persona=data.get("audience_persona"),
                    content_type=data.get("content_type"),
                    save_standing_rule=bool(data.get("save_standing_rule", False)),
                )
            if validate_output:
                ChatOutputSchema.model_validate(res)
            return res, 200, {}
        except ValueError as e:
            raise RequestValidationError(str(e)) from None
        finally:
            res_id = getattr(g, "quota_reservation_id", None)
            if res_id:
                rate_limiter.release_reservation(res_id)

    return _run_idempotent({"agent": agent_type, "message": message, "thread_id": thread_id}, _op)


@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = _request_data(ChatRequestSchema)
    return _execute_chat(data, validate_output=False)


@app.route("/api/v1/chat", methods=["POST"])
def api_v1_chat():
    data = _request_data(V1ChatRequestSchema)
    return _execute_chat(data, validate_output=True)


def _namespace_from_args():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    pair = (request.args.get("agents") or "").strip()
    if pair:
        members = [a.strip() for a in pair.split(",") if a.strip()]
        if len(members) != 2 or members[0] == members[1]:
            raise ValueError("agents must name exactly two different agents")
        for a in members:
            if a not in AGENT_REGISTRY:
                raise ValueError(f"unknown agent: {a}")
        return store.triage_ns(*members, tenant_id=tid)

    agent = (request.args.get("agent") or "branding").strip()
    if agent not in AGENT_REGISTRY:
        raise ValueError(f"unknown agent: {agent}")
    return store.agent_ns(agent, tenant_id=tid)


@app.route("/api/chat/threads", methods=["GET"])
def api_chat_threads():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    try:
        namespace = _namespace_from_args()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({
        "success": True,
        "namespace": namespace,
        "threads": store.list_threads(namespace, tenant_id=tid),
    })


@app.route("/api/chat/thread/<thread_id>", methods=["GET"])
def api_chat_thread(thread_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    thread = store.get_thread(thread_id, tenant_id=tid)
    if thread is None:
        return jsonify({"error": "unknown thread"}), 404
    return jsonify({"success": True, "thread": thread, "turns": store.get_turns(thread_id, tenant_id=tid)})


@app.route("/api/memory", methods=["GET"])
def api_memory():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    try:
        namespace = _namespace_from_args()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({
        "success": True,
        "namespace": namespace,
        "memories": store.list_memories(namespace, tenant_id=tid),
    })


def _execute_triage(data: Dict[str, Any], *, allow_async: bool = False, validate_output: bool = False):
    message = (data.get("message") or "").strip()
    agents = data.get("agents") or []
    provider = settings.DEFAULT_MODEL
    thread_id = data.get("thread_id") or None
    client_ip, _ = _get_client_context()

    if not message:
        raise RequestValidationError("message is required")
    message = validate_prompt(message)

    if len(agents) != 2 or agents[0] == agents[1] or any(a not in AGENT_REGISTRY for a in agents):
        raise RequestValidationError("two distinct valid agents are required")
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    if thread_id:
        existing_thread = store.get_thread(thread_id, tenant_id=tid)
        expected_ns = store.triage_ns(*agents, tenant_id=tid)
        if existing_thread is None or existing_thread.get("namespace") != expected_ns:
            raise RequestValidationError("unknown thread for triage pair")

    def _op():
        quota_err = _enforce_quotas(fan_out=3)
        if quota_err:
            return quota_err

        t_org = getattr(g, "target_org", settings.TARGET_ORGANIZATION)
        t_ind = getattr(g, "target_industry", settings.TARGET_INDUSTRY)
        c_user = getattr(g, "current_user", None)
        c_uid = getattr(g, "current_user_id", None)
        req_id = getattr(g, "request_id", None)

        def _work():
            res = run_triage(
                agents=agents,
                message=message,
                thread_id=thread_id,
                provider=provider,
                client_ip=client_ip,
                request_id=req_id,
                tenant_id=tid,
                target_org=t_org,
                target_industry=t_ind,
                created_by=c_user,
                created_by_user_id=c_uid,
            )
            if validate_output:
                TriageOutputSchema.model_validate(res)
            return res

        if allow_async and _wants_async(data):
            spec = {
                "agents": agents,
                "message": message,
                "thread_id": thread_id,
                "provider": provider,
                "client_ip": client_ip,
                "request_id": req_id,
                "tenant_id": tid,
                "target_org": t_org,
                "target_industry": t_ind,
                "created_by": c_user,
                "created_by_user_id": c_uid,
            }
            return _dispatch_async_job("triage", _work, payload_spec=spec)

        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                return _work(), 200, {}
        except ValueError as e:
            raise RequestValidationError(str(e)) from None
        finally:
            res_id = getattr(g, "quota_reservation_id", None)
            if res_id:
                rate_limiter.release_reservation(res_id)

    return _run_idempotent(
        {"agents": agents, "message": message, "thread_id": thread_id, "async": allow_async and _wants_async(data)},
        _op,
    )


@app.route("/api/triage", methods=["POST"])
def api_triage():
    data = _request_data(TriageRequestSchema)
    return _execute_triage(data, allow_async=False, validate_output=False)


@app.route("/api/v1/triage", methods=["POST"])
def api_v1_triage():
    data = _request_data(V1TriageRequestSchema)
    return _execute_triage(data, allow_async=True, validate_output=True)


@app.route("/api/v1/jobs/<job_id>", methods=["GET"])
def api_v1_job_status(job_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    job = job_manager.get_job(job_id, tenant_id=tid)
    if job is None:
        raise NotFoundError("unknown job")
    return jsonify({"success": True, "job": job})


@app.route("/api/v1/jobs/<job_id>/events", methods=["GET"])
def api_v1_job_events(job_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    job = job_manager.get_job(job_id, tenant_id=tid)
    if job is None:
        raise NotFoundError("unknown job")
    stream = stream_with_context(
        job_manager.stream_events(
            job_id,
            tenant_id=tid,
            poll_interval=0.1,
            keepalive_seconds=15.0,
            max_duration=settings.ASYNC_JOB_DEADLINE_SECONDS,
        )
    )
    return Response(
        stream,
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, private",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/api/v1/content/personas", methods=["GET"])
def api_v1_content_personas():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    rules_by_persona: Dict[str, Any] = {}
    for pid in PERSONA_PROFILES:
        rules = store.recall_persona_rules("social", persona_id=pid, tenant_id=tid, limit=20)
        rules_by_persona[pid] = [
            {"id": r["id"], "content": r["content"], "metadata": r.get("metadata", {})}
            for r in rules
        ]
    global_rules = [
        {"id": r["id"], "content": r["content"], "metadata": r.get("metadata", {})}
        for r in store.recall_persona_rules("social", tenant_id=tid, limit=20)
    ]
    return jsonify({
        "success": True,
        "personas": {pid: p.model_dump() for pid, p in PERSONA_PROFILES.items()},
        "standing_rules_by_persona": rules_by_persona,
        "global_standing_rules": global_rules,
    })


def _social_content_kwargs(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "content_type": data["content_type"],
        "audience_persona": data["audience_persona"],
        "custom_persona": data.get("custom_persona"),
        "quality_mode": data["quality_mode"],
        "hitl_mode": data["hitl_mode"],
        "thread_id": data.get("thread_id"),
        "provider": settings.DEFAULT_MODEL,
        "request_id": getattr(g, "request_id", None),
        "tenant_id": getattr(g, "tenant_id", DEFAULT_TENANT_ID),
        "target_org": getattr(g, "target_org", settings.TARGET_ORGANIZATION),
        "target_industry": getattr(g, "target_industry", settings.TARGET_INDUSTRY),
        "created_by": getattr(g, "current_user", None),
        "created_by_user_id": getattr(g, "current_user_id", None),
        "voice_rules": data.get("voice_rules"),
        "inline_briefs": data.get("inline_briefs") or [],
        "include_cross_agent_lenses": data.get("include_cross_agent_lenses") or [],
        "standing_rules": data.get("standing_rules") or [],
        "save_standing_rules": bool(data.get("save_standing_rules", False)),
    }


@app.route("/api/v1/agents/social/content", methods=["POST"])
def api_v1_social_content():
    data = _request_data(ContentStudioRequestSchema)
    goal = validate_prompt(data["goal"]).strip()
    if not goal:
        raise RequestValidationError("Goal statement is required")
    validated_opts = _validate_social_options({
        "inline_briefs": data.get("inline_briefs"),
        "standing_rules": data.get("standing_rules"),
        "custom_persona": data.get("custom_persona"),
        "voice_rules": data.get("voice_rules"),
        "thread_id": data.get("thread_id"),
    }) or {}
    data = {**data, **validated_opts}
    quality_mode = data["quality_mode"]
    fan_out = int(QUALITY_BUDGETS[quality_mode]["fan_out"])

    def _op():
        quota_err = _enforce_quotas(fan_out=fan_out)
        if quota_err:
            return quota_err
        kwargs = _social_content_kwargs(data)

        def _work():
            res = run_social_content(goal, **kwargs)
            SocialContentResponseSchema.model_validate(res)
            return res

        if _wants_async(data):
            return _dispatch_async_job("social_content", _work, payload_spec={"goal": goal, **kwargs})
        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
                return _work(), 200, {}
        except ValueError as e:
            raise RequestValidationError(str(e)) from None
        finally:
            res_id = getattr(g, "quota_reservation_id", None)
            if res_id:
                rate_limiter.release_reservation(res_id)

    return _run_idempotent({**data, "goal": goal}, _op)


@app.route("/api/v1/agents/social/content/stream", methods=["POST"])
def api_v1_social_content_stream():
    from app.services.llm_service import quota_reservation_scope

    data = _request_data(ContentStudioRequestSchema)
    goal = validate_prompt(data["goal"]).strip()
    if not goal:
        raise RequestValidationError("Goal statement is required")
    validated_opts = _validate_social_options({
        "inline_briefs": data.get("inline_briefs"),
        "standing_rules": data.get("standing_rules"),
        "custom_persona": data.get("custom_persona"),
        "voice_rules": data.get("voice_rules"),
        "thread_id": data.get("thread_id"),
    }) or {}
    data = {**data, **validated_opts}
    fan_out = int(QUALITY_BUDGETS[data["quality_mode"]]["fan_out"])
    quota_err = _enforce_quotas(fan_out=fan_out)
    if quota_err:
        return quota_err

    kwargs = _social_content_kwargs(data)
    res_id = getattr(g, "quota_reservation_id", None)
    g.quota_reservation_id = None

    def _gen():
        try:
            with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS), quota_reservation_scope(res_id):
                yield ": keepalive\n\n"
                yield from stream_social_content(goal, **kwargs)
        finally:
            if res_id:
                rate_limiter.release_reservation(res_id)

    return Response(
        stream_with_context(_gen()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, private",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/api/v1/content/<thread_id>/resume", methods=["POST"])
def api_v1_content_resume(thread_id):
    data = _request_data(ContentResumeRequestSchema)
    if str(thread_id or "").startswith("a2a-"):
        raise ConflictError("A2A-managed content threads must be resumed via POST /a2a.")
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    reviewer = getattr(g, "current_user", None)
    reviewer_uid = getattr(g, "current_user_id", None)
    m2m = getattr(g, "m2m_principal", None)
    owner_name = getattr(m2m, "owner_username", None)
    owner_uid = getattr(m2m, "owner_user_id", None)

    st = get_content_thread_status(tid, thread_id)
    if not st["exists"]:
        raise NotFoundError("unknown content thread")
    if not st["interrupted"]:
        raise ConflictError("content thread is not awaiting human review")

    candidate_uids = {u.strip() for u in (reviewer_uid, owner_uid) if isinstance(u, str) and u.strip()}
    candidate_names = {n.strip().lower() for n in (reviewer, owner_name) if isinstance(n, str) and n.strip()}
    same_uid = bool(st["created_by_user_id"] and str(st["created_by_user_id"]).strip() in candidate_uids)
    same_name = bool(st["created_by"] and str(st["created_by"]).strip().lower() in candidate_names)
    if same_uid or same_name:
        raise MakerCheckerError("Maker-checker violation: creators cannot review or resume their own escalated content.")

    if data["feedback"]:
        data["feedback"] = validate_prompt(data["feedback"])
    quota_err = _enforce_quotas(fan_out=2)
    if quota_err:
        return quota_err

    try:
        with request_deadline(settings.SYNC_REQUEST_DEADLINE_SECONDS):
            res = resume_social_content(
                thread_id,
                approved=bool(data["approved"]),
                feedback=data["feedback"],
                max_extra_revisions=int(data["max_extra_revisions"]),
                tenant_id=tid,
                reviewer=reviewer,
                reviewer_user_id=reviewer_uid,
                request_id=getattr(g, "request_id", None),
            )
        return jsonify(res), 200
    except LookupError as err:
        raise NotFoundError(str(err)) from None
    except RuntimeError as err:
        raise ConflictError(str(err)) from None
    finally:
        res_id = getattr(g, "quota_reservation_id", None)
        if res_id:
            rate_limiter.release_reservation(res_id)


def _wrap_interop_response(body: Any, status: int, extra_headers: Dict[str, str], mimetype: str) -> Response:
    is_stream = inspect.isgenerator(body) or (
        not isinstance(body, (str, bytes, bytearray, dict, list))
        and hasattr(body, "__iter__")
        and hasattr(body, "__next__")
    )
    if is_stream:
        resp = Response(stream_with_context(body), status=int(status), mimetype=mimetype)
        close_fn = getattr(body, "close", None)
        if callable(close_fn):
            resp.call_on_close(close_fn)
    elif isinstance(body, (dict, list)):
        resp = Response(json.dumps(body), status=int(status), mimetype=mimetype)
    elif isinstance(body, (bytes, bytearray)):
        resp = Response(bytes(body), status=int(status), mimetype=mimetype)
    else:
        resp = Response("" if body is None else str(body), status=int(status), mimetype=mimetype)
    for hdr_k, hdr_v in (extra_headers or {}).items():
        resp.headers[hdr_k] = hdr_v
    return resp


@app.route("/api/v1/openapi.json", methods=["GET"])
def api_v1_openapi_json():
    spec = build_openapi_spec(app, server_url=_canonical_base_url())
    return jsonify(spec), 200


@app.route("/api/v1/docs", methods=["GET"])
def api_v1_docs():
    spec = build_openapi_spec(app, server_url=_canonical_base_url())
    html_doc = render_openapi_docs_html(spec)
    return Response(html_doc, status=200, mimetype="text/html")


@app.route("/api/v1/m2m/keys", methods=["GET"])
def api_v1_m2m_keys_list():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    return jsonify({"success": True, "keys": list_m2m_api_keys(tid)}), 200


@app.route("/api/v1/m2m/keys", methods=["POST"])
def api_v1_m2m_keys_create():
    data = _request_data(V1M2MKeyCreateRequestSchema)
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    caller_m2m = getattr(g, "m2m_principal", None)
    if caller_m2m is not None:
        requested_perms = effective_permissions_for(data["role"], data["scopes"])
        req_daily = data.get("daily_limit") if data.get("daily_limit") is not None else settings.M2M_DEFAULT_DAILY_LIMIT
        req_burst = data.get("burst_limit") if data.get("burst_limit") is not None else settings.M2M_DEFAULT_BURST_LIMIT
        if (
            not requested_perms.issubset(caller_m2m.effective_permissions)
            or int(req_daily) > int(caller_m2m.daily_limit)
            or int(req_burst) > int(caller_m2m.burst_limit)
        ):
            audit_log("auth_forbidden", level=logging.WARNING, reason="m2m_key_escalation_denied", path=request.path)
            return _error_response(
                "forbidden_role",
                "M2M clients cannot mint keys with higher permissions or quotas than their own.",
                403,
            )
    try:
        key_rec = create_m2m_api_key(
            data["name"],
            tenant_id=tid,
            role=data["role"],
            scopes=data["scopes"],
            daily_limit=data.get("daily_limit"),
            burst_limit=data.get("burst_limit"),
            expires_in_seconds=data.get("expires_in_seconds"),
            created_by=getattr(g, "current_user", None),
            created_by_user_id=getattr(g, "current_user_id", None),
        )
    except ValueError as err:
        raise RequestValidationError(str(err)) from None
    audit_log("m2m_key_created", key_id=key_rec["id"], key_prefix=key_rec["key_prefix"], role=key_rec["role"])
    return jsonify({"success": True, "key": key_rec}), 200


@app.route("/api/v1/m2m/keys/<key_id>", methods=["DELETE"])
def api_v1_m2m_keys_revoke(key_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    revoked = revoke_m2m_api_key(key_id, tid)
    if not revoked:
        raise NotFoundError("unknown M2M API key")
    audit_log("m2m_key_revoked", key_id=key_id)
    return jsonify({"success": True, "revoked": True, "key_id": key_id}), 200


def _require_human_db_user():
    if getattr(g, "m2m_principal", None) is not None or getattr(g, "auth_method", None) != "session":
        audit_log("auth_forbidden", level=logging.WARNING, reason="human_session_required", path=request.path)
        return None, _error_response("forbidden_role", "This endpoint requires an authenticated human user session.", 403)
    uid = getattr(g, "current_user_id", None)
    if not uid or (isinstance(uid, str) and uid.startswith("bootstrap:")):
        audit_log("auth_forbidden", level=logging.WARNING, reason="db_user_required", path=request.path)
        return None, _error_response("forbidden_role", "Account lifecycle actions require a persistent database user.", 403)
    return uid, None


def _enforce_m2m_user_role_ceiling(target_role: str):
    caller_m2m = getattr(g, "m2m_principal", None)
    if caller_m2m is None:
        return None
    target_perms = ROLE_PERMISSIONS.get(target_role, frozenset())
    if not target_perms.issubset(caller_m2m.effective_permissions):
        audit_log("auth_forbidden", level=logging.WARNING, reason="m2m_user_escalation_denied", path=request.path)
        return _error_response(
            "forbidden_role",
            "M2M clients cannot manage or provision users with permissions exceeding their own.",
            403,
        )
    return None


def _check_current_password_rate_limit(tid: str, uid: str):
    burst = rate_limiter.check_endpoint_burst(
        "account_pw",
        f"{tid}:{uid}",
        settings.RECOVERY_BURST_LIMIT,
        60,
    )
    if not burst.allowed:
        metrics_registry.record_quota_exhausted("account_pw_burst")
        audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="account_pw_burst", path=request.path)
        return None, RateLimiter.make_429_response(
            burst.retry_after, message="Too many password verification requests. Please try again later."
        )
    pw_key = login_rate_limiter.recovery_account_key(f"{tid}:pw", uid)
    allowed, retry_after = login_rate_limiter.check(pw_key)
    if not allowed:
        metrics_registry.record_quota_exhausted("account_pw_lockout")
        audit_log("auth_recovery_lockout", level=logging.WARNING, retry_after=retry_after, path=request.path)
        return None, RateLimiter.make_429_response(
            retry_after, message="Too many failed password attempts. Please try again later."
        )
    return pw_key, None


@app.route("/api/v1/account/password", methods=["POST"])
def api_v1_account_password():
    uid, err = _require_human_db_user()
    if err is not None:
        return err
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    pw_key, rl_err = _check_current_password_rate_limit(tid, uid)
    if rl_err is not None:
        return rl_err
    data = _request_data(V1AccountPasswordChangeRequestSchema)
    try:
        res = change_password(uid, tid, data["current_password"], data["new_password"])
    except InvalidCredentialsError:
        admitted, rec_retry = login_rate_limiter.record_failure_if_allowed(pw_key)
        if not admitted:
            metrics_registry.record_quota_exhausted("account_pw_lockout")
            return RateLimiter.make_429_response(
                rec_retry, message="Too many failed password attempts. Please try again later."
            )
        return _error_response("invalid_credentials", "Current password is invalid.", 401)
    except ValueError as exc:
        raise RequestValidationError(str(exc)) from None
    login_rate_limiter.record_success(pw_key)

    new_csrf = secrets.token_urlsafe(32)
    new_token = session_store.create_session(
        res["username"],
        user_id=res["user_id"],
        tenant_id=res["tenant_id"],
        role=res["role"],
        csrf_token=new_csrf,
    )
    resp = jsonify({
        "success": True,
        "username": res["username"],
        "password_changed_at": res["password_changed_at"],
        "sessions_revoked": res["sessions_revoked"],
        "csrf_token": new_csrf,
    })
    resp.set_cookie(
        SESSION_COOKIE,
        new_token,
        max_age=86400,
        httponly=True,
        samesite="Lax",
        secure=settings.SESSION_COOKIE_SECURE,
    )
    resp.set_cookie(
        CSRF_COOKIE,
        new_csrf,
        max_age=86400,
        httponly=False,
        samesite="Lax",
        secure=settings.SESSION_COOKIE_SECURE,
    )
    audit_log("auth_password_changed", tenant_id=tid, user_id=uid)
    return resp, 200


@app.route("/api/v1/account/recovery-codes", methods=["POST"])
def api_v1_account_recovery_codes():
    uid, err = _require_human_db_user()
    if err is not None:
        return err
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    pw_key, rl_err = _check_current_password_rate_limit(tid, uid)
    if rl_err is not None:
        return rl_err
    data = _request_data(V1RecoveryCodesGenerateRequestSchema)
    try:
        codes = generate_recovery_codes(uid, tid, data["current_password"])
    except InvalidCredentialsError:
        admitted, rec_retry = login_rate_limiter.record_failure_if_allowed(pw_key)
        if not admitted:
            metrics_registry.record_quota_exhausted("account_pw_lockout")
            return RateLimiter.make_429_response(
                rec_retry, message="Too many failed password attempts. Please try again later."
            )
        return _error_response("invalid_credentials", "Current password is invalid.", 401)
    login_rate_limiter.record_success(pw_key)
    audit_log("auth_recovery_codes_generated", tenant_id=tid, user_id=uid, count=len(codes))
    return jsonify({"success": True, "recovery_codes": codes, "count": len(codes)}), 200


@app.route("/api/v1/auth/password-reset/confirm", methods=["POST"])
def api_v1_auth_password_reset_confirm():
    client_ip, _ = _get_client_context()
    burst = rate_limiter.check_endpoint_burst("auth_recovery", client_ip, settings.RECOVERY_BURST_LIMIT, 60)
    if not burst.allowed:
        metrics_registry.record_quota_exhausted("recovery_burst")
        audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="recovery_burst", path=request.path)
        return RateLimiter.make_429_response(
            burst.retry_after, message="Too many recovery requests. Please try again later."
        )
    ip_key = login_rate_limiter.recovery_ip_key("rst", client_ip)
    allowed, retry_after = login_rate_limiter.check(ip_key)
    if not allowed:
        metrics_registry.record_quota_exhausted("recovery_lockout")
        audit_log("auth_recovery_lockout", level=logging.WARNING, retry_after=retry_after, path=request.path)
        return RateLimiter.make_429_response(
            retry_after, message="Too many failed recovery attempts. Please try again later."
        )
    data = _request_data(V1PasswordResetConfirmRequestSchema)
    try:
        res = consume_password_reset_token(data["token"], data["new_password"])
    except InvalidResetTokenError:
        admitted, rec_retry = login_rate_limiter.record_failure_if_allowed(ip_key)
        if not admitted:
            metrics_registry.record_quota_exhausted("recovery_lockout")
            audit_log("auth_recovery_lockout", level=logging.WARNING, retry_after=rec_retry, path=request.path)
            return RateLimiter.make_429_response(
                rec_retry, message="Too many failed recovery attempts. Please try again later."
            )
        audit_log("auth_password_reset_failed", level=logging.WARNING)
        return _error_response("invalid_reset_token", "Password reset token is invalid or expired.", 400)
    except ValueError as exc:
        raise RequestValidationError(str(exc)) from None

    login_rate_limiter.record_success(ip_key)
    audit_log("auth_password_reset_completed", tenant_id=res["tenant_id"], user_id=res["user_id"])
    return jsonify({"success": True}), 200


@app.route("/api/v1/auth/recover", methods=["POST"])
def api_v1_auth_recover():
    client_ip, _ = _get_client_context()
    burst = rate_limiter.check_endpoint_burst("auth_recovery", client_ip, settings.RECOVERY_BURST_LIMIT, 60)
    if not burst.allowed:
        metrics_registry.record_quota_exhausted("recovery_burst")
        audit_log("rate_limit_exceeded", level=logging.WARNING, limit_type="recovery_burst", path=request.path)
        return RateLimiter.make_429_response(
            burst.retry_after, message="Too many recovery requests. Please try again later."
        )
    ip_key = login_rate_limiter.recovery_ip_key("rec", client_ip)
    allowed, retry_after = login_rate_limiter.check(ip_key)
    if not allowed:
        metrics_registry.record_quota_exhausted("recovery_lockout")
        audit_log("auth_recovery_lockout", level=logging.WARNING, retry_after=retry_after, path=request.path)
        return RateLimiter.make_429_response(
            retry_after, message="Too many failed recovery attempts. Please try again later."
        )
    data = _request_data(V1AccountRecoverRequestSchema)
    user = data["username"].strip()
    tenant_slug = (data.get("tenant") or "").strip() or None
    acct_key = login_rate_limiter.recovery_account_key(_resolve_lockout_tenant_id(tenant_slug), user)
    acct_allowed, acct_retry = login_rate_limiter.check(acct_key)
    if not acct_allowed:
        metrics_registry.record_quota_exhausted("recovery_lockout")
        audit_log("auth_recovery_lockout", level=logging.WARNING, retry_after=acct_retry, scope="account", path=request.path)
        return RateLimiter.make_429_response(
            acct_retry, message="Too many failed recovery attempts. Please try again later."
        )
    try:
        res = recover_account_with_code(user, data["recovery_code"], data["new_password"], tenant_slug=tenant_slug)
    except InvalidCredentialsError:
        admitted_ip, retry_ip = login_rate_limiter.record_failure_if_allowed(ip_key)
        admitted_acct, retry_acct = login_rate_limiter.record_failure_if_allowed(acct_key)
        if not admitted_ip or not admitted_acct:
            rec_retry = max(retry_ip, retry_acct, 1)
            metrics_registry.record_quota_exhausted("recovery_lockout")
            audit_log("auth_recovery_lockout", level=logging.WARNING, retry_after=rec_retry, path=request.path)
            return RateLimiter.make_429_response(
                rec_retry, message="Too many failed recovery attempts. Please try again later."
            )
        audit_log("auth_account_recovery_failed", level=logging.WARNING)
        return _error_response("invalid_recovery_credentials", "Account recovery credentials are invalid.", 401)
    except ValueError as exc:
        raise RequestValidationError(str(exc)) from None

    login_rate_limiter.record_success(ip_key)
    login_rate_limiter.record_success(acct_key)
    audit_log(
        "auth_account_recovered",
        tenant_id=res["tenant_id"],
        user_id=res["user_id"],
        remaining_recovery_codes=res["remaining_recovery_codes"],
    )
    return jsonify({"success": True, "remaining_recovery_codes": res["remaining_recovery_codes"]}), 200


@app.route("/api/v1/users", methods=["GET"])
def api_v1_users_list():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    return jsonify({"success": True, "users": list_users(tid)}), 200


@app.route("/api/v1/users", methods=["POST"])
def api_v1_users_create():
    data = _request_data(V1UserCreateRequestSchema)
    err = _enforce_m2m_user_role_ceiling(data["role"])
    if err is not None:
        return err
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    try:
        user_rec = create_user(
            data["username"],
            data["password"],
            role=data["role"],
            tenant_id=tid,
            is_active=data["is_active"],
            email=data.get("email"),
            enforce_policy=True,
        )
    except DuplicateUserError as exc:
        raise ConflictError(str(exc)) from None
    except ValueError as exc:
        raise RequestValidationError(str(exc)) from None
    audit_log("admin_user_created", tenant_id=tid, target_user_id=user_rec["id"], role=user_rec["role"])
    return jsonify({"success": True, "user": user_rec}), 201


@app.route("/api/v1/users/<user_id>", methods=["PATCH"])
def api_v1_users_update(user_id):
    model = _request_model(V1UserUpdateRequestSchema)
    fields_set = model.model_fields_set
    if not fields_set:
        raise RequestValidationError("Provide at least one field to update.")
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    target = get_user_by_id(user_id, tid)
    if target is None:
        raise NotFoundError("User not found.")
    err = _enforce_m2m_user_role_ceiling(target["role"])
    if err is not None:
        return err
    new_role = model.role if "role" in fields_set else None
    if "role" in fields_set and new_role is None:
        raise RequestValidationError("Role cannot be null.")
    if new_role is not None:
        err = _enforce_m2m_user_role_ceiling(new_role)
        if err is not None:
            return err
    new_active = model.is_active if "is_active" in fields_set else None
    if "is_active" in fields_set and new_active is None:
        raise RequestValidationError("is_active cannot be null.")
    email_arg = model.email if "email" in fields_set else _UNSET
    caller_m2m = getattr(g, "m2m_principal", None)
    try:
        updated = update_user(
            user_id,
            tid,
            actor_user_id=getattr(g, "current_user_id", None),
            role=new_role,
            email=email_arg,
            is_active=new_active,
            max_target_permissions=caller_m2m.effective_permissions if caller_m2m is not None else None,
        )
    except PermissionError:
        audit_log("auth_forbidden", level=logging.WARNING, reason="m2m_user_escalation_denied", path=request.path)
        return _error_response(
            "forbidden_role",
            "M2M clients cannot manage or provision users with permissions exceeding their own.",
            403,
        )
    except (NotFoundError, ConflictError):
        raise
    except ValueError as exc:
        raise RequestValidationError(str(exc)) from None
    audit_log(
        "admin_user_updated",
        tenant_id=tid,
        target_user_id=user_id,
        role=updated["role"],
        is_active=updated["is_active"],
    )
    return jsonify({"success": True, "user": updated}), 200


@app.route("/api/v1/users/<user_id>/reset-token", methods=["POST"])
def api_v1_users_reset_token(user_id):
    data = _request_data(V1PasswordResetTokenCreateRequestSchema)
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    target = get_user_by_id(user_id, tid)
    if target is None:
        raise NotFoundError("User not found.")
    err = _enforce_m2m_user_role_ceiling(target["role"])
    if err is not None:
        return err
    caller_m2m = getattr(g, "m2m_principal", None)
    try:
        tok_rec = create_password_reset_token(
            user_id,
            tid,
            ttl_seconds=data.get("ttl_seconds"),
            created_by=getattr(g, "current_user", None),
            created_by_user_id=getattr(g, "current_user_id", None),
            max_target_permissions=caller_m2m.effective_permissions if caller_m2m is not None else None,
        )
    except PermissionError:
        audit_log("auth_forbidden", level=logging.WARNING, reason="m2m_user_escalation_denied", path=request.path)
        return _error_response(
            "forbidden_role",
            "M2M clients cannot manage or provision users with permissions exceeding their own.",
            403,
        )
    except (NotFoundError, ConflictError):
        raise
    except ValueError as exc:
        raise RequestValidationError(str(exc)) from None
    audit_log(
        "auth_reset_token_issued",
        tenant_id=tid,
        target_user_id=user_id,
        token_prefix=tok_rec["token_prefix"],
        expires_at=tok_rec["expires_at"],
    )
    return jsonify({"success": True, **tok_rec}), 200


@app.route("/api/v1/users/<user_id>/unlock", methods=["POST"])
def api_v1_users_unlock(user_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    target = get_user_by_id(user_id, tid)
    if target is None:
        raise NotFoundError("User not found.")
    err = _enforce_m2m_user_role_ceiling(target["role"])
    if err is not None:
        return err
    login_rate_limiter.clear_account_lockout(tid, target["username"], user_id=user_id)
    audit_log("admin_user_unlocked", tenant_id=tid, target_user_id=user_id)
    return jsonify({"success": True, "user_id": user_id, "unlocked": True}), 200


@app.route("/api/v1/users/<user_id>/revoke-sessions", methods=["POST"])
def api_v1_users_revoke_sessions(user_id):
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    target = get_user_by_id(user_id, tid)
    if target is None:
        raise NotFoundError("User not found.")
    err = _enforce_m2m_user_role_ceiling(target["role"])
    if err is not None:
        return err
    revoked = session_store.revoke_user_sessions(user_id, tenant_id=tid)
    audit_log("admin_user_sessions_revoked", tenant_id=tid, target_user_id=user_id, sessions_revoked=revoked)
    return jsonify({"success": True, "user_id": user_id, "sessions_revoked": revoked}), 200


@app.route("/mcp", methods=["POST", "GET", "DELETE"])
def mcp_endpoint():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    headers_dict = dict(request.headers.items())
    if request.method == "GET":
        body, status, extra_headers, mimetype = handle_mcp_get(headers_dict, tenant_id=tid)
        return _wrap_interop_response(body, status, extra_headers, mimetype)
    if request.method == "DELETE":
        body, status, extra_headers, mimetype = handle_mcp_delete(headers_dict, tenant_id=tid)
        return _wrap_interop_response(body, status, extra_headers, mimetype)
    client_ip, _ = _get_client_context()
    eff_perms = getattr(g, "effective_permissions", ROLE_PERMISSIONS.get(getattr(g, "current_role", ""), frozenset()))
    body, status, extra_headers, mimetype = handle_mcp_post(
        request.get_data(),
        content_type=request.headers.get("Content-Type") or "",
        accept=request.headers.get("Accept") or "",
        headers=headers_dict,
        tenant_id=tid,
        target_org=getattr(g, "target_org", settings.TARGET_ORGANIZATION),
        target_industry=getattr(g, "target_industry", settings.TARGET_INDUSTRY),
        actor=getattr(g, "current_user", settings.ADMIN_USER),
        actor_id=getattr(g, "current_user_id", None),
        role=getattr(g, "current_role", "viewer"),
        effective_permissions=eff_perms,
        client_ip=client_ip,
        request_id=getattr(g, "request_id", None),
        quota_enforcer=_enforce_quotas,
    )
    return _wrap_interop_response(body, status, extra_headers, mimetype)


@app.route("/.well-known/agent.json", methods=["GET"])
@app.route("/.well-known/agent-card.json", methods=["GET"])
def a2a_agent_card():
    card = build_agent_card(_canonical_base_url())
    resp = jsonify(card)
    if (settings.PUBLIC_BASE_URL or "").strip():
        resp.headers["Cache-Control"] = "public, max-age=300"
    else:
        resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/a2a", methods=["POST"])
def a2a_endpoint():
    tid = getattr(g, "tenant_id", DEFAULT_TENANT_ID)
    client_ip, _ = _get_client_context()
    eff_perms = getattr(g, "effective_permissions", ROLE_PERMISSIONS.get(getattr(g, "current_role", ""), frozenset()))
    m2m = getattr(g, "m2m_principal", None)
    body, status, extra_headers, mimetype = handle_a2a_post(
        request.get_data(),
        content_type=request.headers.get("Content-Type") or "",
        accept=request.headers.get("Accept") or "",
        headers=dict(request.headers.items()),
        tenant_id=tid,
        target_org=getattr(g, "target_org", settings.TARGET_ORGANIZATION),
        target_industry=getattr(g, "target_industry", settings.TARGET_INDUSTRY),
        actor=getattr(g, "current_user", settings.ADMIN_USER),
        actor_id=getattr(g, "current_user_id", None),
        owner_username=getattr(m2m, "owner_username", None),
        owner_user_id=getattr(m2m, "owner_user_id", None),
        role=getattr(g, "current_role", "viewer"),
        effective_permissions=eff_perms,
        client_ip=client_ip,
        request_id=getattr(g, "request_id", None),
        quota_enforcer=_enforce_quotas,
    )
    return _wrap_interop_response(body, status, extra_headers, mimetype)


@app.route("/")
@app.route("/console", strict_slashes=False)
@app.route("/console/<path:route>")
def serve_spa(route=""):
    if (FRONTEND_DIST / "index.html").is_file():
        return send_from_directory(str(FRONTEND_DIST), "index.html")
    return "Marketing OS v2.0 Server Running. Build frontend with 'npm run build' inside frontend/."


@app.errorhandler(404)
def serve_not_found(error):
    if _is_guarded_api_path(request.path):
        return _error_response("not_found", "API endpoint not found", 404)
    # Render the client fallback only for browser document requests.
    path = request.path.strip("/")
    if (
        request.method not in {"GET", "HEAD"}
        or path.partition("/")[0] in {"api", "assets", "examples", "showcase"}
        or "." in path.rpartition("/")[2]
        or not (FRONTEND_DIST / "index.html").is_file()
    ):
        return error

    is_document = any(media == "text/html" and quality > 0 for media, quality in request.accept_mimetypes)
    if is_document:
        response = send_from_directory(str(FRONTEND_DIST), "index.html", conditional=False)
        response.status_code = 404
    else:
        response = error.get_response()
    response.vary.add("Accept")
    return response


if __name__ == "__main__":
    from app.db.bootstrap import bootstrap

    bootstrap()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False)
