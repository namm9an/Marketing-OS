"""Regression tests for forwarded-IP trust boundaries."""

from app.core.config import Settings


def _call_wsgi(app, remote_addr: str, forwarded_for: str) -> str:
    def start_response(status, headers):
        return None

    environ = {
        "REQUEST_METHOD": "GET",
        "SCRIPT_NAME": "",
        "PATH_INFO": "/",
        "QUERY_STRING": "",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "5000",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": None,
        "wsgi.errors": None,
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
        "REMOTE_ADDR": remote_addr,
        "HTTP_X_FORWARDED_FOR": forwarded_for,
    }
    list(app(environ, start_response))
    return _capture_remote_addr.observed


def _capture_remote_addr(environ, start_response):
    start_response("200 OK", [])
    _capture_remote_addr.observed = environ["REMOTE_ADDR"]
    return [b"ok"]


def test_forwarded_ip_is_applied_only_when_socket_peer_is_trusted():
    """An internet client cannot spoof its IP merely by adding X-Forwarded-For."""
    from app.main import TrustedProxyFix

    proxy = TrustedProxyFix(
        _capture_remote_addr,
        trusted_proxies={"127.0.0.1"},
        num_proxies=1,
    )

    _call_wsgi(proxy, remote_addr="198.51.100.44", forwarded_for="203.0.113.10")
    assert _capture_remote_addr.observed == "198.51.100.44"

    _call_wsgi(proxy, remote_addr="127.0.0.1", forwarded_for="203.0.113.10")
    assert _capture_remote_addr.observed == "203.0.113.10"


def test_forwarded_header_mode_requires_explicit_trusted_proxy_configuration():
    """Production cannot enable forwarded headers without naming a trusted peer."""
    import pytest

    with pytest.raises(ValueError, match="TRUSTED_PROXIES"):
        Settings(
            ENVIRONMENT="production",
            ADMIN_PASSWORD="StrongProductionSecret999!",
            SESSION_COOKIE_SECURE=True,
            TRUST_FORWARDED_FOR=True,
            TRUSTED_PROXIES=[],
        )

    settings = Settings(
        ENVIRONMENT="production",
        ADMIN_PASSWORD="StrongProductionSecret999!",
        SESSION_COOKIE_SECURE=True,
        GEMINI_API_KEY="prod-test-key",
        ALLOWED_ORIGINS="https://assay.example.com",
        TRUST_FORWARDED_FOR=True,
        TRUSTED_PROXIES=["127.0.0.1"],
    )
    assert settings.TRUSTED_PROXIES == ["127.0.0.1"]


import sqlite3
import time
from unittest.mock import patch
import httpx
import pytest
from app.core.auth import create_tenant, create_user
from app.core.config import Settings, settings
from app.core.rate_limiter import RateLimiter, rate_limiter
from app.core.security import login_rate_limiter, session_store
from app.db import database
from app.main import TrustedProxyFix, app
from app.services.llm_service import LLMService


def test_trusted_proxy_fix_does_not_trust_x_forwarded_host():
    captured = {}

    def inner_wsgi(environ, start_response):
        captured["HTTP_HOST"] = environ.get("HTTP_HOST")
        captured["REMOTE_ADDR"] = environ.get("REMOTE_ADDR")
        start_response("200 OK", [])
        return [b"ok"]

    wrapped = TrustedProxyFix(inner_wsgi, trusted_proxies=["127.0.0.1"], num_proxies=1)
    environ = {
        "REMOTE_ADDR": "127.0.0.1",
        "HTTP_HOST": "real.assay.internal",
        "HTTP_X_FORWARDED_HOST": "evil.attacker.test",
        "HTTP_X_FORWARDED_FOR": "203.0.113.9",
        "HTTP_X_FORWARDED_PROTO": "https",
        "wsgi.url_scheme": "http",
    }
    wrapped(environ, lambda status, headers: None)
    assert captured["HTTP_HOST"] == "real.assay.internal"
    assert captured["REMOTE_ADDR"] == "203.0.113.9"
