"""
Unit Tests for Transactional Rate Limiter, Quotas & Reservations
"""

from flask import Flask

from app.core.rate_limiter import RateLimiter


def test_endpoint_burst_limit_and_window_reset():
    limiter = RateLimiter()
    ip = "192.168.1.100"
    t0 = 1000.0

    for i in range(3):
        res = limiter.check_endpoint_burst("login", ip, limit=3, window_seconds=60, now=t0 + i)
        assert res.allowed is True

    blocked = limiter.check_endpoint_burst("login", ip, limit=3, window_seconds=60, now=t0 + 5)
    assert blocked.allowed is False
    assert blocked.notice == "Quota reached"
    assert blocked.limit_type == "burst:login"
    assert blocked.retry_after > 0

    after_window = limiter.check_endpoint_burst("login", ip, limit=3, window_seconds=60, now=t0 + 65)
    assert after_window.allowed is True


def test_visitor_and_ip_daily_limits():
    limiter = RateLimiter(host_daily_limit=200, visitor_daily_limit=5, ip_daily_limit=8)
    ip = "192.168.1.101"

    for _ in range(5):
        assert limiter.acquire_visitor_action("user:default:u1", client_ip=ip).allowed is True

    visitor_blocked = limiter.acquire_visitor_action("user:default:u1", client_ip=ip)
    assert visitor_blocked.allowed is False
    assert visitor_blocked.limit_type == "visitor_action"
    assert visitor_blocked.retry_after > 0

    for i in range(3):
        assert limiter.acquire_visitor_action(f"user:default:alt_{i}", client_ip=ip).allowed is True

    ip_blocked = limiter.acquire_visitor_action("user:default:alt_final", client_ip=ip)
    assert ip_blocked.allowed is False
    assert ip_blocked.limit_type == "ip_daily"
    assert ip_blocked.retry_after > 0


def test_global_gemini_ceiling_and_reservations():
    limiter = RateLimiter(host_daily_limit=5, visitor_daily_limit=100, ip_daily_limit=100)

    ok, res_id, _ = limiter.reserve_capacity(units=3)
    assert ok is True and res_id is not None

    assert limiter.acquire_global_gemini(units=2).allowed is True
    overflow = limiter.acquire_global_gemini(units=1)
    assert overflow.allowed is False
    assert overflow.limit_type == "host_daily"

    assert limiter.consume_reservation(res_id) is True
    released = limiter.release_reservation(res_id)
    assert released == 2
    assert limiter.acquire_global_gemini(units=2).allowed is True


def test_rate_limiter_reset():
    limiter = RateLimiter(host_daily_limit=1, visitor_daily_limit=1, ip_daily_limit=1)
    assert limiter.acquire_visitor_action("u1", client_ip="1.2.3.4").allowed is True
    assert limiter.acquire_visitor_action("u1", client_ip="1.2.3.4").allowed is False

    limiter.reset()
    assert limiter.acquire_visitor_action("u1", client_ip="1.2.3.4").allowed is True


def test_make_429_response():
    flask_app = Flask(__name__)
    with flask_app.app_context():
        resp, code = RateLimiter.make_429_response(retry_after=15, message="Custom limit reached")
        assert code == 429
        assert resp.status_code == 429
        assert resp.headers.get("Retry-After") == "15"
        json_data = resp.get_json()
        assert json_data["error"] == "rate_limit_exceeded"
        assert json_data["notice"] == "Quota reached"
        assert json_data["retry_after"] == 15
