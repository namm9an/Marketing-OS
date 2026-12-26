"""
Transactional SQLite-Backed Rate Limiter & Abuse Defense (Enterprise Hardening)
"""

import datetime
import logging
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
from flask import jsonify, Response

from app.core.exceptions import PersistenceError
from app.db.backend import conn_dialect, get_pg_connection, is_postgres
from app.db.database import retry_on_locked, safe_rollback as _safe_rollback
from app.db.redis_client import REDIS_ERRORS, get_redis_client, is_redis_enabled

log = logging.getLogger(__name__)

_LUA_BURST = """
local zkey = KEYS[1]
local now = tonumber(ARGV[1])
local cutoff = tonumber(ARGV[2])
local window = tonumber(ARGV[3])
local limit = tonumber(ARGV[4])
local member = ARGV[5]

redis.call('ZREMRANGEBYSCORE', zkey, '-inf', cutoff)
local cnt = redis.call('ZCARD', zkey)
if cnt >= limit then
  local first = redis.call('ZRANGE', zkey, 0, 0, 'WITHSCORES')
  local earliest = tonumber(first[2]) or now
  local retry = math.max(1, math.floor(window - (now - earliest)))
  return {0, retry}
end
redis.call('ZADD', zkey, now, member)
redis.call('PEXPIRE', zkey, math.max(1000, math.floor((window + 10) * 1000)))
return {1, 0}
"""

_LUA_VISITOR_ACQUIRE = """
local vhash = KEYS[1]
local vidx = KEYS[2]
local ihash = KEYS[3]
local vkey = ARGV[1]
local ipkey = ARGV[2]
local cost = tonumber(ARGV[3])
local vlimit = tonumber(ARGV[4])
local ilimit = tonumber(ARGV[5])
local max_buckets = tonumber(ARGV[6])
local now = tonumber(ARGV[7])
local ttl = tonumber(ARGV[8])

local vcount = tonumber(redis.call('HGET', vhash, vkey) or '0')
if vcount + cost > vlimit then
  return {0, 'visitor_action'}
end
if ipkey ~= '' then
  local icount = tonumber(redis.call('HGET', ihash, ipkey) or '0')
  if icount + cost > ilimit then
    return {0, 'ip_daily'}
  end
end

if max_buckets >= 0 and vcount == 0 then
  local total = redis.call('ZCARD', vidx)
  if total >= max_buckets then
    local excess = total - max_buckets + 1
    local old = redis.call('ZRANGE', vidx, 0, excess - 1)
    for _, ev in ipairs(old) do
      redis.call('HDEL', vhash, ev)
      redis.call('ZREM', vidx, ev)
    end
  end
  redis.call('ZADD', vidx, now, vkey)
  redis.call('EXPIRE', vidx, ttl)
end

redis.call('HINCRBY', vhash, vkey, cost)
redis.call('EXPIRE', vhash, ttl)
if ipkey ~= '' then
  redis.call('HINCRBY', ihash, ipkey, cost)
  redis.call('EXPIRE', ihash, ttl)
end
return {1, ''}
"""

_LUA_PRUNE_SUM_SNIPPET = """
local expired = redis.call('ZRANGEBYSCORE', res_idx, '-inf', now)
for _, rid in ipairs(expired) do
  redis.call('DEL', 'assay:q:res:' .. rid)
  redis.call('ZREM', res_idx, rid)
end
local committed = tonumber(redis.call('GET', gkey) or '0')
local reserved = 0
for _, rid in ipairs(redis.call('ZRANGE', res_idx, 0, -1)) do
  local rk = 'assay:q:res:' .. rid
  local r = tonumber(redis.call('HGET', rk, 'units_reserved') or '0')
  local c = tonumber(redis.call('HGET', rk, 'units_consumed') or '0')
  if r > c then reserved = reserved + (r - c) end
end
"""

_LUA_HAS_CAPACITY = f"""
local gkey = KEYS[1]
local res_idx = KEYS[2]
local now = tonumber(ARGV[1])
local req = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
{_LUA_PRUNE_SUM_SNIPPET}
if committed + reserved + req > limit then
  return 0
end
return 1
"""

_LUA_RESERVE = f"""
local gkey = KEYS[1]
local res_idx = KEYS[2]
local rkey = KEYS[3]
local res_id = ARGV[1]
local day = ARGV[2]
local units = tonumber(ARGV[3])
local limit = tonumber(ARGV[4])
local now = tonumber(ARGV[5])
local expires = tonumber(ARGV[6])
local day_ttl = tonumber(ARGV[7])
{_LUA_PRUNE_SUM_SNIPPET}
if committed + reserved + units > limit then
  return 0
end
redis.call('HSET', rkey, 'quota_day', day, 'units_reserved', units, 'units_consumed', 0, 'created_at', now, 'expires_at', expires)
local rttl = math.max(10, math.ceil(expires - now) + 60)
redis.call('EXPIRE', rkey, rttl)
redis.call('ZADD', res_idx, expires, res_id)
redis.call('EXPIRE', res_idx, day_ttl)
return 1
"""

_LUA_CONSUME_RES = """
local rkey = KEYS[1]
local res_id = ARGV[1]
local now = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])
local day_ttl = tonumber(ARGV[4])

if redis.call('EXISTS', rkey) == 0 then
  return 0
end
local expires = tonumber(redis.call('HGET', rkey, 'expires_at') or '0')
local day = redis.call('HGET', rkey, 'quota_day')
local res_idx = 'assay:q:res_idx:' .. tostring(day)
if expires <= now then
  redis.call('DEL', rkey)
  redis.call('ZREM', res_idx, res_id)
  return 0
end
local reserved = tonumber(redis.call('HGET', rkey, 'units_reserved') or '0')
local consumed = tonumber(redis.call('HGET', rkey, 'units_consumed') or '0')
if consumed >= reserved then
  return 0
end
local new_consumed = consumed + 1
local new_exp = math.max(expires, now + ttl)
local gkey = 'assay:q:global:' .. tostring(day)
redis.call('INCR', gkey)
redis.call('EXPIRE', gkey, day_ttl)
if new_consumed >= reserved then
  redis.call('DEL', rkey)
  redis.call('ZREM', res_idx, res_id)
else
  redis.call('HSET', rkey, 'units_consumed', new_consumed, 'expires_at', new_exp)
  redis.call('EXPIRE', rkey, math.max(10, math.ceil(new_exp - now) + 60))
  redis.call('ZADD', res_idx, new_exp, res_id)
  redis.call('EXPIRE', res_idx, day_ttl)
end
return 1
"""

_LUA_RELEASE_RES = """
local rkey = KEYS[1]
local res_id = ARGV[1]
if redis.call('EXISTS', rkey) == 0 then
  return 0
end
local day = redis.call('HGET', rkey, 'quota_day')
local reserved = tonumber(redis.call('HGET', rkey, 'units_reserved') or '0')
local consumed = tonumber(redis.call('HGET', rkey, 'units_consumed') or '0')
redis.call('DEL', rkey)
if day then
  redis.call('ZREM', 'assay:q:res_idx:' .. tostring(day), res_id)
end
local unused = reserved - consumed
if unused > 0 then return unused end
return 0
"""

_LUA_ACQUIRE_GLOBAL = f"""
local gkey = KEYS[1]
local res_idx = KEYS[2]
local units = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local day_ttl = tonumber(ARGV[4])
{_LUA_PRUNE_SUM_SNIPPET}
if committed + reserved + units > limit then
  return 0
end
redis.call('INCRBY', gkey, units)
redis.call('EXPIRE', gkey, day_ttl)
return 1
"""

try:
    import zoneinfo
    PT_TZ = zoneinfo.ZoneInfo("America/Los_Angeles")
except Exception:
    PT_TZ = datetime.timezone(datetime.timedelta(hours=-8))


def get_pt_day_boundaries(now: Optional[float] = None) -> Tuple[float, int]:
    """
    Compute current provider day start (timestamp) and seconds until reset (midnight PT).
    """
    t = time.time() if now is None else now
    dt = datetime.datetime.fromtimestamp(t, tz=PT_TZ)
    start_of_day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = start_of_day + datetime.timedelta(days=1)
    seconds_until_midnight = max(1, int((tomorrow - dt).total_seconds()))
    return start_of_day.timestamp(), seconds_until_midnight


@dataclass
class RateLimitResult:
    allowed: bool
    notice: Optional[str] = None
    retry_after: int = 0
    limit_type: Optional[str] = None


class RateLimiter:
    """
    Two-layer transactional SQLite-backed quota limiter:
    1. Visitor action quota: 10 frontend AI actions/day per visitor identity.
       (Tracked per browser session as a best-effort identity; true per-person limits require individual accounts).
       Client IP acts as a higher abuse ceiling (default 50/day) to catch session-rotation abuse.
    2. Global Gemini-call quota: 200 actual provider calls/day host-wide.
       Supports atomic fan-out reservations before workflow execution and deliberate release of unused units.

    State is stored authoritatively in SQLite (at settings.DB_PATH) using BEGIN IMMEDIATE transactions
    to serialize concurrent access across multiple WSGI worker processes on the same host.
    """

    def __init__(
        self,
        host_daily_limit: Optional[int] = None,
        visitor_daily_limit: Optional[int] = None,
        ip_daily_limit: Optional[int] = None,
        max_buckets: Optional[int] = 10000,
        db_path: Optional[Path] = None,
    ):
        self._host_daily_limit = host_daily_limit
        self._visitor_daily_limit = visitor_daily_limit
        self._ip_daily_limit = ip_daily_limit
        self.max_buckets = max_buckets
        self._db_path = db_path

    def _use_redis(self) -> bool:
        return self._db_path is None and is_redis_enabled()

    @property
    def db_path(self) -> Path:
        if self._db_path is not None:
            return self._db_path
        from app.core.config import settings
        return settings.DB_PATH

    def _get_conn(self, timeout: float = 10.0):
        from app.db.database import init_db
        init_db()
        if self._db_path is None and is_postgres():
            return get_pg_connection(timeout=timeout)
        conn = sqlite3.connect(str(self.db_path), timeout=timeout, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))};")
            conn.execute("PRAGMA synchronous = NORMAL;")
            return conn
        except Exception:
            conn.close()
            raise

    @property
    def host_daily_limit(self) -> int:
        if self._host_daily_limit is not None:
            return self._host_daily_limit
        try:
            from app.core.config import settings
            return getattr(settings, "GEMINI_DAILY_LIMIT", 200)
        except Exception:
            return 200

    @host_daily_limit.setter
    def host_daily_limit(self, val: int):
        self._host_daily_limit = val

    @property
    def visitor_daily_limit(self) -> int:
        if self._visitor_daily_limit is not None:
            return self._visitor_daily_limit
        try:
            from app.core.config import settings
            return getattr(settings, "VISITOR_DAILY_LIMIT", 10)
        except Exception:
            return 10

    @visitor_daily_limit.setter
    def visitor_daily_limit(self, val: int):
        self._visitor_daily_limit = val

    @property
    def ip_daily_limit(self) -> int:
        if self._ip_daily_limit is not None:
            return self._ip_daily_limit
        try:
            from app.core.config import settings
            return getattr(settings, "IP_DAILY_LIMIT", 50)
        except Exception:
            return 50

    @ip_daily_limit.setter
    def ip_daily_limit(self, val: int):
        self._ip_daily_limit = val

    @retry_on_locked()
    def reset(self) -> None:
        """Reset all rate limit tracking state (Redis or DB)."""
        if self._use_redis():
            client = get_redis_client()
            for pat in ("assay:q:*", "assay:burst:*"):
                for key in list(client.scan_iter(match=pat)):
                    client.delete(key)
            return
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM quota_visitor_actions")
            conn.execute("DELETE FROM quota_ip_actions")
            conn.execute("DELETE FROM quota_global_gemini_calls")
            conn.execute("DELETE FROM quota_reservations")
            conn.execute("DELETE FROM endpoint_burst_hits")
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    @retry_on_locked()
    def check_endpoint_burst(
        self,
        bucket: str,
        ip: str,
        limit: int,
        window_seconds: int = 60,
        now: Optional[float] = None,
    ) -> RateLimitResult:
        """Sliding-window per-IP burst limiter backed by SQLite across worker processes."""
        t = time.time() if now is None else now
        ip_key = ip.strip() if ip else "127.0.0.1"
        cutoff = t - window_seconds
        if self._use_redis():
            try:
                client = get_redis_client()
                member = f"{t:.6f}:{secrets.token_hex(4)}"
                res = client.eval(
                    _LUA_BURST,
                    1,
                    f"assay:burst:{bucket}:{ip_key}",
                    str(t),
                    str(cutoff),
                    str(window_seconds),
                    str(limit),
                    member,
                )
                if int(res[0]) == 1:
                    return RateLimitResult(allowed=True, notice=None, retry_after=0, limit_type=None)
                return RateLimitResult(
                    allowed=False,
                    notice="Quota reached",
                    retry_after=int(res[1]),
                    limit_type=f"burst:{bucket}",
                )
            except REDIS_ERRORS as exc:
                log.exception("Endpoint burst check failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn_dialect(conn) == "postgres":
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"assay:burst:{bucket}:{ip_key}",))
            conn.execute("DELETE FROM endpoint_burst_hits WHERE bucket = ? AND hit_at <= ?", (bucket, cutoff))
            rows = conn.execute(
                "SELECT hit_at FROM endpoint_burst_hits WHERE bucket = ? AND ip = ? AND hit_at > ? ORDER BY hit_at ASC",
                (bucket, ip_key, cutoff),
            ).fetchall()
            if len(rows) >= limit:
                earliest = rows[0]["hit_at"]
                retry_after = max(1, int(window_seconds - (t - earliest)))
                conn.execute("COMMIT")
                return RateLimitResult(
                    allowed=False,
                    notice="Quota reached",
                    retry_after=retry_after,
                    limit_type=f"burst:{bucket}",
                )
            conn.execute(
                "INSERT INTO endpoint_burst_hits (bucket, ip, hit_at) VALUES (?, ?, ?)",
                (bucket, ip_key, t),
            )
            conn.execute("COMMIT")
            return RateLimitResult(allowed=True, notice=None, retry_after=0, limit_type=None)
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    # --- Layer 1: Visitor Action Quota (10 actions / day, proportional to fan-out units) ---

    @retry_on_locked()
    def acquire_visitor_action(
        self,
        identity: str,
        client_ip: Optional[str] = None,
        now: Optional[float] = None,
        units: int = 1,
        visitor_limit_override: Optional[int] = None,
        ip_limit_override: Optional[int] = None,
    ) -> RateLimitResult:
        """
        Check and consume `units` visitor action credits in an atomic SQLite transaction.
        Exhaustion returns allowed=False with retry_after pointing to PT midnight reset.
        Enforces per-identity daily quota (default 10/day, or per-client M2M limit) and
        an IP abuse ceiling (settings.IP_DAILY_LIMIT, default 50/day, or M2M ceiling).
        """
        t = time.time() if now is None else now
        cost = max(1, int(units))
        effective_vlimit = max(1, int(visitor_limit_override)) if visitor_limit_override is not None else self.visitor_daily_limit
        effective_ilimit = max(1, int(ip_limit_override)) if ip_limit_override is not None else self.ip_daily_limit
        key = identity.strip() if identity else "anonymous"
        ip_key = client_ip.strip() if client_ip else None
        day_start_ts, retry_after = get_pt_day_boundaries(t)

        if self._use_redis():
            day_tag = str(int(day_start_ts))
            try:
                client = get_redis_client()
                res = client.eval(
                    _LUA_VISITOR_ACQUIRE,
                    3,
                    f"assay:q:visitor:{day_tag}",
                    f"assay:q:visitor_idx:{day_tag}",
                    f"assay:q:ip:{day_tag}",
                    key,
                    ip_key or "",
                    str(cost),
                    str(effective_vlimit),
                    str(effective_ilimit),
                    str(self.max_buckets if self.max_buckets is not None else -1),
                    str(t),
                    str(max(60, retry_after + 3600)),
                )
                if int(res[0]) == 1:
                    return RateLimitResult(allowed=True, notice=None, retry_after=0, limit_type=None)
                return RateLimitResult(
                    allowed=False,
                    notice="Quota reached",
                    retry_after=retry_after,
                    limit_type=str(res[1]),
                )
            except REDIS_ERRORS as exc:
                log.exception("Visitor quota check failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn_dialect(conn) == "postgres":
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"assay:visitor:{int(day_start_ts)}",))

            # 1. Prune outdated actions from previous quota days
            conn.execute("DELETE FROM quota_visitor_actions WHERE quota_day < ?", (day_start_ts,))
            conn.execute("DELETE FROM quota_ip_actions WHERE quota_day < ?", (day_start_ts,))

            # 2. Check visitor identity limit (proportional to workflow fan-out cost)
            cur = conn.execute(
                "SELECT COUNT(*) AS c FROM quota_visitor_actions WHERE identity = ? AND quota_day = ?",
                (key, day_start_ts),
            )
            v_count = cur.fetchone()["c"]
            if v_count + cost > effective_vlimit:
                conn.execute("COMMIT")
                return RateLimitResult(
                    allowed=False,
                    notice="Quota reached",
                    retry_after=retry_after,
                    limit_type="visitor_action",
                )

            # 3. Check IP abuse ceiling (catches session-rotation evasion)
            if ip_key:
                cur = conn.execute(
                    "SELECT COUNT(*) AS c FROM quota_ip_actions WHERE ip = ? AND quota_day = ?",
                    (ip_key, day_start_ts),
                )
                ip_count = cur.fetchone()["c"]
                if ip_count + cost > effective_ilimit:
                    conn.execute("COMMIT")
                    return RateLimitResult(
                        allowed=False,
                        notice="Quota reached",
                        retry_after=retry_after,
                        limit_type="ip_daily",
                    )

            # 4. Enforce cardinality bounding if configured
            if self.max_buckets is not None:
                cur = conn.execute(
                    "SELECT DISTINCT identity, MIN(created_at) AS first_seen FROM quota_visitor_actions WHERE quota_day = ? GROUP BY identity ORDER BY first_seen ASC",
                    (day_start_ts,),
                )
                identities = [r["identity"] for r in cur.fetchall()]
                if key not in identities and len(identities) >= self.max_buckets:
                    excess = len(identities) - self.max_buckets + 1
                    for evict_id in identities[:excess]:
                        conn.execute(
                            "DELETE FROM quota_visitor_actions WHERE identity = ? AND quota_day = ?",
                            (evict_id, day_start_ts),
                        )

            # 5. Insert proportional visitor action credits
            conn.executemany(
                "INSERT INTO quota_visitor_actions (identity, quota_day, created_at) VALUES (?, ?, ?)",
                ((key, day_start_ts, t) for _ in range(cost)),
            )
            if ip_key:
                conn.executemany(
                    "INSERT INTO quota_ip_actions (ip, quota_day, created_at, request_id) VALUES (?, ?, ?, NULL)",
                    ((ip_key, day_start_ts, t) for _ in range(cost)),
                )

            conn.execute("COMMIT")
            return RateLimitResult(allowed=True, notice=None, retry_after=0, limit_type=None)
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    # --- Layer 2: Global Gemini Quota (200 provider calls / day) & Atomic Reservations ---

    @retry_on_locked()
    def has_global_gemini_capacity(
        self, required_units: int = 1, now: Optional[float] = None
    ) -> Tuple[bool, int]:
        """
        Inspect whether the global Gemini quota has capacity for required_units calls,
        taking into account committed calls and active in-flight reservations across all workers.
        Returns (has_capacity, retry_after).
        """
        if isinstance(required_units, bool) or int(required_units) <= 0:
            return False, 1
        required_units = int(required_units)
        t = time.time() if now is None else now
        day_start_ts, retry_after = get_pt_day_boundaries(t)

        if self._use_redis():
            day_tag = str(int(day_start_ts))
            try:
                client = get_redis_client()
                ok = int(client.eval(
                    _LUA_HAS_CAPACITY,
                    2,
                    f"assay:q:global:{day_tag}",
                    f"assay:q:res_idx:{day_tag}",
                    str(t),
                    str(required_units),
                    str(self.host_daily_limit),
                ))
                return (True, 0) if ok == 1 else (False, retry_after)
            except REDIS_ERRORS as exc:
                log.exception("Global capacity check failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM quota_reservations WHERE expires_at <= ?", (t,))
            conn.execute("DELETE FROM quota_global_gemini_calls WHERE quota_day < ?", (day_start_ts,))

            cur = conn.execute(
                "SELECT COUNT(*) AS c FROM quota_global_gemini_calls WHERE quota_day = ?",
                (day_start_ts,),
            )
            committed = cur.fetchone()["c"]

            cur = conn.execute(
                "SELECT COALESCE(SUM(units_reserved - units_consumed), 0) AS res FROM quota_reservations WHERE quota_day = ? AND expires_at > ?",
                (day_start_ts, t),
            )
            reserved = cur.fetchone()["res"]

            in_use = committed + reserved
            conn.execute("COMMIT")

            if in_use + required_units > self.host_daily_limit:
                return False, retry_after
            return True, 0
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    @retry_on_locked()
    def reserve_capacity(
        self, units: int = 1, ttl_seconds: int = 300, now: Optional[float] = None
    ) -> Tuple[bool, Optional[str], int]:
        """
        Atomically reserve 'units' global Gemini-call credits before starting a workflow.
        Serializes competing workers using SQLite BEGIN IMMEDIATE.
        Returns (allowed, reservation_id, retry_after).
        """
        if isinstance(units, bool) or int(units) <= 0:
            return False, None, 1
        units = int(units)
        t = time.time() if now is None else now
        day_start_ts, retry_after = get_pt_day_boundaries(t)

        if self._use_redis():
            day_tag = str(int(day_start_ts))
            res_id = secrets.token_urlsafe(16)
            try:
                client = get_redis_client()
                ok = int(client.eval(
                    _LUA_RESERVE,
                    3,
                    f"assay:q:global:{day_tag}",
                    f"assay:q:res_idx:{day_tag}",
                    f"assay:q:res:{res_id}",
                    res_id,
                    day_tag,
                    str(units),
                    str(self.host_daily_limit),
                    str(t),
                    str(t + ttl_seconds),
                    str(max(3600, retry_after + 3600)),
                ))
                return (True, res_id, 0) if ok == 1 else (False, None, retry_after)
            except REDIS_ERRORS as exc:
                log.exception("Quota reserve_capacity failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn_dialect(conn) == "postgres":
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"assay:global:{int(day_start_ts)}",))
            conn.execute("DELETE FROM quota_reservations WHERE expires_at <= ?", (t,))
            conn.execute("DELETE FROM quota_global_gemini_calls WHERE quota_day < ?", (day_start_ts,))

            cur = conn.execute(
                "SELECT COUNT(*) AS c FROM quota_global_gemini_calls WHERE quota_day = ?",
                (day_start_ts,),
            )
            committed = cur.fetchone()["c"]

            cur = conn.execute(
                "SELECT COALESCE(SUM(units_reserved - units_consumed), 0) AS res FROM quota_reservations WHERE quota_day = ? AND expires_at > ?",
                (day_start_ts, t),
            )
            reserved = cur.fetchone()["res"]

            in_use = committed + reserved
            if in_use + units > self.host_daily_limit:
                conn.execute("COMMIT")
                return False, None, retry_after

            res_id = secrets.token_urlsafe(16)
            conn.execute(
                "INSERT INTO quota_reservations (reservation_id, quota_day, units_reserved, units_consumed, created_at, expires_at) VALUES (?, ?, ?, 0, ?, ?)",
                (res_id, day_start_ts, units, t, t + ttl_seconds),
            )
            conn.execute("COMMIT")
            return True, res_id, 0
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    @retry_on_locked()
    def consume_reservation(
        self, reservation_id: Optional[str], now: Optional[float] = None, ttl_seconds: int = 300
    ) -> bool:
        """
        Consume 1 unit against an active reservation immediately before an outbound request.
        Refreshes expires_at so multi-step fan-outs do not expire mid-flight, and appends
        to quota_global_gemini_calls in the same transaction.
        """
        if not reservation_id:
            return False
        t = time.time() if now is None else now

        if self._use_redis():
            _, retry_after = get_pt_day_boundaries(t)
            try:
                client = get_redis_client()
                ok = int(client.eval(
                    _LUA_CONSUME_RES,
                    1,
                    f"assay:q:res:{reservation_id}",
                    reservation_id,
                    str(t),
                    str(ttl_seconds),
                    str(max(3600, retry_after + 3600)),
                ))
                return ok == 1
            except REDIS_ERRORS as exc:
                log.exception("Quota consume_reservation failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM quota_reservations WHERE expires_at <= ?", (t,))

            for_update = " FOR UPDATE" if conn_dialect(conn) == "postgres" else ""
            cur = conn.execute(
                f"SELECT quota_day, units_reserved, units_consumed, expires_at FROM quota_reservations WHERE reservation_id = ? AND expires_at > ?{for_update}",
                (reservation_id, t),
            )
            row = cur.fetchone()
            if row and row["units_consumed"] < row["units_reserved"]:
                new_consumed = row["units_consumed"] + 1
                new_expires = max(float(row["expires_at"]), t + ttl_seconds)
                conn.execute(
                    "UPDATE quota_reservations SET units_consumed = ?, expires_at = ? WHERE reservation_id = ?",
                    (new_consumed, new_expires, reservation_id),
                )
                conn.execute(
                    "INSERT INTO quota_global_gemini_calls (quota_day, created_at) VALUES (?, ?)",
                    (row["quota_day"], t),
                )
                if new_consumed >= row["units_reserved"]:
                    conn.execute("DELETE FROM quota_reservations WHERE reservation_id = ?", (reservation_id,))
                conn.execute("COMMIT")
                return True

            conn.execute("COMMIT")
            return False
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    @retry_on_locked()
    def release_reservation(
        self, reservation_id: Optional[str], now: Optional[float] = None
    ) -> int:
        """
        Release unconsumed reserved units back to the global pool on workflow completion or failure.
        Returns the number of released units.
        """
        if not reservation_id:
            return 0

        if self._use_redis():
            try:
                client = get_redis_client()
                return int(client.eval(
                    _LUA_RELEASE_RES,
                    1,
                    f"assay:q:res:{reservation_id}",
                    reservation_id,
                ))
            except REDIS_ERRORS as exc:
                log.exception("Quota release_reservation failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "SELECT units_reserved, units_consumed FROM quota_reservations WHERE reservation_id = ?",
                (reservation_id,),
            )
            row = cur.fetchone()
            if row:
                unused = max(0, row["units_reserved"] - row["units_consumed"])
                conn.execute("DELETE FROM quota_reservations WHERE reservation_id = ?", (reservation_id,))
                conn.execute("COMMIT")
                return unused

            conn.execute("COMMIT")
            return 0
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    @retry_on_locked()
    def acquire_global_gemini(
        self, units: int = 1, now: Optional[float] = None
    ) -> RateLimitResult:
        """
        Consume 'units' global Gemini-call credits (each internal call consumes 1).
        Respects active reservations. Does NOT deduplicate across multi-agent workflows.
        """
        if isinstance(units, bool) or int(units) <= 0:
            return RateLimitResult(
                allowed=False,
                notice="Invalid quota unit count",
                retry_after=1,
                limit_type="invalid_units",
            )
        units = int(units)
        t = time.time() if now is None else now
        day_start_ts, retry_after = get_pt_day_boundaries(t)

        if self._use_redis():
            day_tag = str(int(day_start_ts))
            try:
                client = get_redis_client()
                ok = int(client.eval(
                    _LUA_ACQUIRE_GLOBAL,
                    2,
                    f"assay:q:global:{day_tag}",
                    f"assay:q:res_idx:{day_tag}",
                    str(units),
                    str(self.host_daily_limit),
                    str(t),
                    str(max(3600, retry_after + 3600)),
                ))
                if ok == 1:
                    return RateLimitResult(allowed=True, notice=None, retry_after=0, limit_type=None)
                return RateLimitResult(
                    allowed=False,
                    notice="Quota reached",
                    retry_after=retry_after,
                    limit_type="host_daily",
                )
            except REDIS_ERRORS as exc:
                log.exception("Global quota acquire failed due to Redis error")
                raise PersistenceError("Rate limiter unavailable") from exc

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn_dialect(conn) == "postgres":
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"assay:global:{int(day_start_ts)}",))
            conn.execute("DELETE FROM quota_reservations WHERE expires_at <= ?", (t,))
            conn.execute("DELETE FROM quota_global_gemini_calls WHERE quota_day < ?", (day_start_ts,))

            cur = conn.execute(
                "SELECT COUNT(*) AS c FROM quota_global_gemini_calls WHERE quota_day = ?",
                (day_start_ts,),
            )
            committed = cur.fetchone()["c"]

            cur = conn.execute(
                "SELECT COALESCE(SUM(units_reserved - units_consumed), 0) AS res FROM quota_reservations WHERE quota_day = ? AND expires_at > ?",
                (day_start_ts, t),
            )
            reserved = cur.fetchone()["res"]

            if committed + reserved + units > self.host_daily_limit:
                conn.execute("COMMIT")
                return RateLimitResult(
                    allowed=False,
                    notice="Quota reached",
                    retry_after=retry_after,
                    limit_type="host_daily",
                )

            conn.executemany(
                "INSERT INTO quota_global_gemini_calls (quota_day, created_at) VALUES (?, ?)",
                ((day_start_ts, t) for _ in range(units)),
            )

            conn.execute("COMMIT")
            return RateLimitResult(allowed=True, notice=None, retry_after=0, limit_type=None)
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    # --- Backward-Compatible Properties reading directly from SQLite ---

    @property
    def _global_gemini_calls(self) -> List[float]:
        day_start_ts, _ = get_pt_day_boundaries()
        if self._use_redis():
            client = get_redis_client()
            count = int(client.get(f"assay:q:global:{int(day_start_ts)}") or 0)
            return [day_start_ts] * count
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT created_at FROM quota_global_gemini_calls WHERE quota_day = ? ORDER BY created_at ASC",
                (day_start_ts,),
            ).fetchall()
            return [row["created_at"] for row in rows]
        finally:
            conn.close()

    @property
    def _visitor_daily_actions(self) -> Dict[str, List[float]]:
        day_start_ts, _ = get_pt_day_boundaries()
        if self._use_redis():
            client = get_redis_client()
            raw = client.hgetall(f"assay:q:visitor:{int(day_start_ts)}")
            return {k: [day_start_ts] * int(v) for k, v in raw.items()}
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT identity, created_at FROM quota_visitor_actions WHERE quota_day = ? ORDER BY created_at ASC",
                (day_start_ts,),
            ).fetchall()
            res: Dict[str, List[float]] = {}
            for row in rows:
                res.setdefault(row["identity"], []).append(row["created_at"])
            return res
        finally:
            conn.close()

    @property
    def _ip_daily_actions(self) -> Dict[str, List[float]]:
        day_start_ts, _ = get_pt_day_boundaries()
        if self._use_redis():
            client = get_redis_client()
            raw = client.hgetall(f"assay:q:ip:{int(day_start_ts)}")
            return {k: [day_start_ts] * int(v) for k, v in raw.items()}
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT ip, created_at FROM quota_ip_actions WHERE quota_day = ? ORDER BY created_at ASC",
                (day_start_ts,),
            ).fetchall()
            res: Dict[str, List[float]] = {}
            for row in rows:
                res.setdefault(row["ip"], []).append(row["created_at"])
            return res
        finally:
            conn.close()

    @property
    def _active_reservations(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        if self._use_redis():
            day_start_ts, _ = get_pt_day_boundaries(now)
            client = get_redis_client()
            out: Dict[str, Dict[str, Any]] = {}
            for rid in client.zrangebyscore(f"assay:q:res_idx:{int(day_start_ts)}", now, "+inf"):
                h = client.hgetall(f"assay:q:res:{rid}")
                if h:
                    out[rid] = {
                        "units_reserved": int(h["units_reserved"]),
                        "units_consumed": int(h["units_consumed"]),
                        "created_at": float(h["created_at"]),
                        "expires_at": float(h["expires_at"]),
                    }
            return out
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM quota_reservations WHERE expires_at > ?",
                (now,),
            ).fetchall()
            return {
                row["reservation_id"]: {
                    "units_reserved": row["units_reserved"],
                    "units_consumed": row["units_consumed"],
                    "created_at": row["created_at"],
                    "expires_at": row["expires_at"],
                }
                for row in rows
            }
        finally:
            conn.close()

    @staticmethod
    def make_429_response(retry_after: int, message: str = "Rate limit exceeded") -> Tuple[Response, int]:
        """Construct a structured HTTP 429 response with Retry-After header and unified error fields."""
        from flask import g, has_request_context

        payload: Dict[str, Any] = {
            "error": "rate_limit_exceeded",
            "message": message,
            "status": 429,
            "notice": "Quota reached",
            "retry_after": retry_after,
        }
        if has_request_context():
            payload["request_id"] = getattr(g, "request_id", None)
        resp = jsonify(payload)
        resp.status_code = 429
        resp.headers["Retry-After"] = str(retry_after)
        return resp, 429


# Global singleton instance
rate_limiter = RateLimiter()
