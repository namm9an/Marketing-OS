"""Redis 7 client pool seam for distributed sessions, rate limits, idempotency, and jobs.

Layer rule: may only import stdlib, optional redis, and app.core.config.
"""

from __future__ import annotations

import atexit
import logging
import threading
from typing import Any, Dict, Optional, Tuple

from app.core.config import settings
from app.core.otel import start_redis_span

log = logging.getLogger(__name__)

try:
    import redis

    _HAS_REDIS = True
except ImportError:  # pragma: no cover - optional in bare SQLite-only envs
    redis = None  # type: ignore[assignment]
    _HAS_REDIS = False

REDIS_ERRORS: Tuple[type, ...] = (redis.RedisError,) if (_HAS_REDIS and redis is not None) else ()

_CLIENT_LOCK = threading.RLock()
_CLIENTS: Dict[str, Any] = {}


def is_redis_enabled(url: Optional[str] = None) -> bool:
    """Return True when REDIS_URL is configured (redis:// or rediss://)."""
    raw = (settings.REDIS_URL if url is None else url) or ""
    low = raw.strip().lower()
    return low.startswith(("redis://", "rediss://", "unix://"))


def get_redis_client(url: Optional[str] = None) -> Any:
    """Return a cached thread-safe Redis client for the configured REDIS_URL."""
    if not _HAS_REDIS or redis is None:
        raise RuntimeError("REDIS_URL is configured, but the 'redis' package is not installed.")
    target = (settings.REDIS_URL if url is None else url).strip()
    if not target:
        raise RuntimeError("REDIS_URL is empty.")
    with _CLIENT_LOCK:
        client = _CLIENTS.get(target)
        if client is None:
            client = redis.Redis.from_url(
                target,
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=5.0,
                health_check_interval=30,
                retry_on_timeout=True,
            )
            _CLIENTS[target] = client
        return client


def check_redis_ready(url: Optional[str] = None) -> bool:
    """Verify Redis connectivity with PING; returns False without leaking DSN/secrets."""
    if not is_redis_enabled(url):
        return True
    try:
        client = get_redis_client(url)
        with start_redis_span("PING"):
            return bool(client.ping())
    except Exception as exc:
        log.warning("Redis readiness probe failed (%s)", type(exc).__name__)
        return False


def reset_redis_client() -> None:
    """Close and clear all cached Redis clients."""
    with _CLIENT_LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
    for client in clients:
        try:
            client.close()
        except Exception:
            log.debug("Ignoring error closing Redis client", exc_info=True)


atexit.register(reset_redis_client)
