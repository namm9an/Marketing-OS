"""Dual-dialect database backend seam (SQLite fallback + PostgreSQL psycopg_pool).

Layer rule: may only import stdlib, optional psycopg/psycopg_pool, and app.core.config.
"""

from __future__ import annotations

import atexit
import datetime
import json
import logging
import sqlite3
import threading
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

from app.core.config import settings
from app.core.otel import start_db_span

log = logging.getLogger(__name__)

try:
    import psycopg
    import psycopg.pq
    import psycopg_pool

    _HAS_PSYCOPG = True
except ImportError:  # pragma: no cover - optional in bare SQLite-only envs
    psycopg = None  # type: ignore[assignment]
    psycopg_pool = None  # type: ignore[assignment]
    _HAS_PSYCOPG = False


def _build_error_tuples() -> Tuple[Tuple[type, ...], Tuple[type, ...], Tuple[type, ...]]:
    all_errs: List[type] = [sqlite3.Error]
    integ_errs: List[type] = [sqlite3.IntegrityError]
    op_errs: List[type] = [sqlite3.OperationalError]
    if _HAS_PSYCOPG and psycopg is not None and psycopg_pool is not None:
        all_errs.extend([psycopg.Error, psycopg_pool.PoolTimeout])
        integ_errs.append(psycopg.IntegrityError)
        op_errs.extend([psycopg.OperationalError, psycopg_pool.PoolTimeout])
    return tuple(all_errs), tuple(integ_errs), tuple(op_errs)


DB_ERRORS, DB_INTEGRITY_ERRORS, DB_OPERATIONAL_ERRORS = _build_error_tuples()


def is_postgres(url: Optional[str] = None) -> bool:
    """Return True when the effective DATABASE_URL targets PostgreSQL."""
    raw = (settings.DATABASE_URL if url is None else url) or ""
    low = raw.strip().lower()
    return low.startswith(("postgres://", "postgresql://", "postgresql+psycopg://"))


def normalize_pg_url(url: str) -> str:
    """Normalize PostgreSQL URLs to libpq/psycopg `postgresql://` form."""
    cleaned = (url or "").strip()
    if cleaned.startswith("postgresql+psycopg://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg://"):]
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://"):]
    return cleaned


def sqlalchemy_pg_url(url: str) -> str:
    """Normalize PostgreSQL URLs to SQLAlchemy/Alembic `postgresql+psycopg://` form."""
    cleaned = (url or "").strip()
    if cleaned.startswith("postgresql+psycopg://"):
        return cleaned
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://"):]
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://"):]
    return cleaned


def db_bool(value: Any, dialect: str) -> Any:
    """Encode a boolean cleanly for PostgreSQL BOOLEAN or SQLite INTEGER columns."""
    return bool(value) if dialect == "postgres" else (1 if value else 0)


def iso_str(value: Any) -> Optional[str]:
    """Normalize Postgres datetime values to UTC ISO-8601 strings; preserve str/None."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc).isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def safe_json_loads(raw: Any, default: Any) -> Any:
    """Decode JSON text or pass through already-decoded JSONB dict/list values safely."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def is_transient_db_error(exc: BaseException) -> bool:
    """Return True for retryable SQLite lock/busy or Postgres deadlock/serialization errors."""
    if isinstance(exc, sqlite3.OperationalError):
        msg = str(exc).lower()
        return "locked" in msg or "busy" in msg
    if _HAS_PSYCOPG and psycopg is not None:
        return isinstance(
            exc,
            (
                psycopg.errors.DeadlockDetected,
                psycopg.errors.SerializationFailure,
                psycopg.errors.LockNotAvailable,
            ),
        )
    return False


def conn_dialect(conn: Any) -> str:
    """Return 'postgres' for PgConnectionAdapter else 'sqlite'."""
    return getattr(conn, "dialect", "sqlite")


class HybridRow:
    """sqlite3.Row-compatible row supporting row['col'], row[0], dict(row), and unpacking."""

    __slots__ = ("_cols", "_vals", "_index")

    def __init__(self, cols: Tuple[str, ...], vals: Tuple[Any, ...], index: Dict[str, int]):
        self._cols = cols
        self._vals = vals
        self._index = index

    def keys(self) -> List[str]:
        return list(self._cols)

    def get(self, key: str, default: Any = None) -> Any:
        idx = self._index.get(key)
        return self._vals[idx] if idx is not None else default

    def __getitem__(self, key: Union[str, int, slice]) -> Any:
        if isinstance(key, str):
            idx = self._index.get(key)
            if idx is None:
                raise KeyError(key)
            return self._vals[idx]
        return self._vals[key]

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._index

    def __iter__(self) -> Iterator[Any]:
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __repr__(self) -> str:
        pairs = ", ".join(f"{k!r}: {v!r}" for k, v in zip(self._cols, self._vals))
        return f"HybridRow({{{pairs}}})"


def _hybrid_row_factory(cursor: Any):
    desc = cursor.description
    if desc is None:
        return lambda values: values
    cols = tuple(d.name if hasattr(d, "name") else d[0] for d in desc)
    index = {c: i for i, c in enumerate(cols)}
    return lambda values: HybridRow(cols, tuple(values), index)


def _qmark_to_pyformat(sql: str) -> str:
    """Convert `?` parameter markers outside SQL single-quoted literals to `%s` (escaping `%`)."""
    out: List[str] = []
    in_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == "%":
            out.append("%%")
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _normalize_tx_sql(sql: str) -> str:
    stripped = sql.strip()
    upper = stripped.upper().rstrip(";").strip()
    if upper == "BEGIN IMMEDIATE":
        return "BEGIN"
    return sql


class PgCursorAdapter:
    """Minimal sqlite3.Cursor-compatible wrapper over a psycopg cursor."""

    def __init__(self, cursor: Any):
        self._cur = cursor

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    @property
    def description(self) -> Any:
        return self._cur.description

    def fetchone(self) -> Optional[HybridRow]:
        return self._cur.fetchone()

    def fetchall(self) -> List[HybridRow]:
        return self._cur.fetchall()

    def fetchmany(self, size: Optional[int] = None) -> List[HybridRow]:
        return self._cur.fetchmany(size) if size is not None else self._cur.fetchmany()

    def __iter__(self) -> Iterator[HybridRow]:
        return iter(self._cur)


class PgConnectionAdapter:
    """sqlite3.Connection-compatible wrapper around a pooled psycopg 3 connection."""

    dialect = "postgres"

    def __init__(self, pool: Any, conn: Any):
        self._pool = pool
        self._conn = conn
        self._closed = False
        self.isolation_level: Optional[str] = None

    @property
    def in_transaction(self) -> bool:
        if self._closed or psycopg is None:
            return False
        status = self._conn.info.transaction_status
        return status in (
            psycopg.pq.TransactionStatus.INTRANS,
            psycopg.pq.TransactionStatus.INERROR,
        )

    def _prepare(self, sql: str) -> str:
        norm = _normalize_tx_sql(sql)
        return _qmark_to_pyformat(norm)

    def execute(self, sql: str, params: Optional[Sequence[Any]] = None) -> PgCursorAdapter:
        upper = sql.strip().upper().rstrip(";").strip()
        if upper == "COMMIT":
            with start_db_span("postgresql", "COMMIT"):
                self._conn.commit()
            return PgCursorAdapter(self._conn.cursor())
        if upper == "ROLLBACK":
            with start_db_span("postgresql", "ROLLBACK"):
                self._conn.rollback()
            return PgCursorAdapter(self._conn.cursor())
        cur = self._conn.cursor(row_factory=_hybrid_row_factory)
        with start_db_span("postgresql", sql):
            if params is None:
                cur.execute(self._prepare(sql))
            else:
                cur.execute(self._prepare(sql), tuple(params))
        return PgCursorAdapter(cur)

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> PgCursorAdapter:
        cur = self._conn.cursor(row_factory=_hybrid_row_factory)
        with start_db_span("postgresql", sql):
            cur.executemany(self._prepare(sql), seq_of_params)
        return PgCursorAdapter(cur)

    def commit(self) -> None:
        if not self._closed:
            self._conn.commit()

    def rollback(self) -> None:
        if not self._closed:
            self._conn.rollback()

    def close(self) -> None:
        if self._closed:
            return
        try:
            if self.in_transaction:
                self._conn.rollback()
        except Exception:
            log.debug("Ignoring rollback error while returning Postgres conn to pool", exc_info=True)
        self._closed = True
        try:
            self._pool.putconn(self._conn)
        except Exception:
            log.debug("Ignoring putconn error while closing Postgres adapter", exc_info=True)

    def __enter__(self) -> "PgConnectionAdapter":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        if exc_type is not None:
            try:
                self.rollback()
            except Exception:
                log.debug("Postgres rollback failed in context manager", exc_info=True)
        elif self.in_transaction:
            self.commit()
        return False


_POOL_LOCK = threading.RLock()
_POOLS: Dict[str, Any] = {}


def _get_or_create_pool(pg_url: str) -> Any:
    if not _HAS_PSYCOPG or psycopg_pool is None:
        raise RuntimeError(
            "PostgreSQL DATABASE_URL configured, but psycopg / psycopg_pool are not installed."
        )
    norm_url = normalize_pg_url(pg_url)
    with _POOL_LOCK:
        pool = _POOLS.get(norm_url)
        if pool is None or getattr(pool, "closed", False):
            pool = psycopg_pool.ConnectionPool(
                conninfo=norm_url,
                min_size=max(1, int(settings.PG_POOL_MIN)),
                max_size=max(max(1, int(settings.PG_POOL_MIN)), int(settings.PG_POOL_MAX)),
                kwargs={"autocommit": False},
                open=True,
                timeout=10.0,
            )
            _POOLS[norm_url] = pool
        return pool


def get_pg_connection(url: Optional[str] = None, timeout: float = 10.0) -> PgConnectionAdapter:
    """Acquire a pooled PostgreSQL connection wrapped with sqlite3-compatible ergonomics."""
    pg_url = normalize_pg_url(settings.DATABASE_URL if url is None else url)
    pool = _get_or_create_pool(pg_url)
    conn = pool.getconn(timeout=max(0.5, float(timeout)))
    return PgConnectionAdapter(pool, conn)


def close_pg_pools() -> None:
    """Close all cached PostgreSQL connection pools cleanly."""
    with _POOL_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        try:
            pool.close()
        except Exception:
            log.debug("Ignoring error while closing Postgres pool", exc_info=True)


def check_pg_ready(url: Optional[str] = None, timeout: float = 2.0) -> bool:
    """Verify PostgreSQL connectivity and core schema presence within `timeout` seconds."""
    if not _HAS_PSYCOPG or psycopg is None:
        log.error("PostgreSQL readiness check failed: psycopg is not installed")
        return False
    pg_url = normalize_pg_url(settings.DATABASE_URL if url is None else url)
    try:
        with psycopg.connect(pg_url, connect_timeout=max(1, int(round(timeout)))) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' "
                    "AND table_name IN ('decisions', 'sessions', 'knowledge_units')"
                )
                return len(cur.fetchall()) == 3
    except Exception:
        log.exception("PostgreSQL readiness probe failed")
        return False


atexit.register(close_pg_pools)
