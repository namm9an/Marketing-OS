"""
SQLite Database Layer & Persistence Service
"""

import os
import re
import sqlite3
import json
import logging
import threading
from typing import List, Dict, Any, Optional
from app.core.grounding import is_grounded_source, is_valid_corpus_content
from app.core.config import settings
from app.db.backend import (
    DB_ERRORS,
    conn_dialect,
    db_bool,
    get_pg_connection,
    is_postgres,
    is_transient_db_error,
    iso_str,
    safe_json_loads as _backend_safe_json_loads,
    sqlalchemy_pg_url,
)
from app.db.embeddings import embed_text, format_pgvector, reciprocal_rank_fusion

log = logging.getLogger(__name__)

# Words too generic to help retrieval — dropped before matching.
_STOPWORDS = {
    "the", "and", "for", "our", "with", "into", "from", "that", "this", "your",
    "against", "formulate", "develop", "create", "plan", "strategy", "goal",
    "position", "positioning", "marketing", "campaign", "brief", "about", "using",
    "make", "build", "help", "need", "want", "how", "what", "why", "give",
    "do", "does", "did", "their", "theirs", "them", "themselves", "which", "who",
    "whom", "whose", "rather", "than", "are", "is", "was", "were", "been", "being",
    "have", "has", "had", "providers", "provider", "vendors", "vendor", "on", "per",
}


def _keywords(text: str) -> List[str]:
    """Extract meaningful search terms from a goal sentence."""
    words = re.findall(r"[A-Za-z0-9]+", text.lower())
    seen, out = set(), []
    for w in words:
        if len(w) > 2 and w not in _STOPWORDS and w not in seen:
            seen.add(w)
            out.append(w)
    return out


_TAXONOMY_EXPANSIONS = {
    "blackwell": ["b200", "gb200", "gb300"],
    "hopper": ["h100", "h200", "gh200"],
    "ada": ["l40s", "l4", "rtx 4090"],
    "lovelace": ["l40s", "l4", "rtx 4090"],
    "consumer": ["rtx 4090", "l40", "l40s"],
    "rupee": ["inr", "rs", "pricing", "rate"],
    "rupees": ["inr", "rs", "pricing", "rate"],
    "hourly": ["hr", '"/hr"', "pricing", "rate"],
    "hour": ["hr", '"/hr"', "pricing", "rate"],
    "cost": ["pricing", "rate", "rate card"],
    "billing": ["pricing", "rate"],
    "pitch": ["positioning"],
    "cheapest": ["pricing", "rate", "rate card"],
    "rental": ["pricing", "cloud", "instance"],
    "capacity": ["pricing", "cloud"],
    "sells": ["pricing", "rate"],
    "india": ["sovereign", "meity", "india"],
    "indian": ["sovereign", "meity", "india"],
    "residency": ["sovereign", "india", "meity", "compliance"],
    "tagline": ["positioning", "official"],
    "describe": ["positioning", "official"],
    "enterprise": ["positioning", "official"],
    "buyers": ["positioning"],
    "buyer": ["positioning"],
    "target": ["positioning"],
    "rivals": ["positioning", "official"],
    "rival": ["positioning", "official"],
    "markets": ["positioning", "official"],
}


def _format_fts5_token(term: str) -> str:
    """Format a term or phrase into a quote-safe FTS5 token."""
    t = term.strip(" \"'")
    if not t:
        return ""
    escaped = t.replace('"', '""')
    return f'"{escaped}"'


def _expand_query_terms(
    query: str,
    expand_taxonomy: bool = True,
    target_org: Optional[str] = None,
) -> str:
    """Expand user query into a quote-safe disjunctive FTS5 MATCH expression."""
    raw_words = re.findall(r"[A-Za-z0-9_]+", (query or "").lower())
    terms: List[str] = []
    seen = set()
    dyn_org: Optional[str] = None
    for w in raw_words:
        if expand_taxonomy:
            expansions = _TAXONOMY_EXPANSIONS.get(w)
            if expansions is None and w in ("our", "own"):
                if dyn_org is None:
                    from app.core.auth import get_current_target_org
                    dyn_org = (target_org or get_current_target_org() or settings.TARGET_ORGANIZATION).strip().lower()
                expansions = [dyn_org] if dyn_org else []
            if expansions:
                for exp in expansions:
                    clean = exp.strip(" \"'")
                    if clean and clean not in seen:
                        seen.add(clean)
                        terms.append(clean)
        if w not in _STOPWORDS and len(w) >= 2 and w not in seen:
            seen.add(w)
            terms.append(w)
    if not terms:
        return ""
    formatted = [_format_fts5_token(t) for t in terms]
    return " OR ".join(f for f in formatted if f)


def _expand_pg_tsquery(
    query: str,
    expand_taxonomy: bool = True,
    target_org: Optional[str] = None,
) -> str:
    """Build a strictly sanitized PostgreSQL `to_tsquery('english', ...)` expression."""
    raw_words = re.findall(r"[a-z0-9_]+", (query or "").lower())
    groups: List[str] = []
    seen = set()
    dyn_org: Optional[str] = None

    def _add_term(raw: str) -> None:
        toks = re.findall(r"[a-z0-9_]+", (raw or "").lower())
        if not toks:
            return
        expr = toks[0] if len(toks) == 1 else "(" + " <-> ".join(toks) + ")"
        if expr not in seen:
            seen.add(expr)
            groups.append(expr)

    for w in raw_words:
        if expand_taxonomy:
            expansions = _TAXONOMY_EXPANSIONS.get(w)
            if expansions is None and w in ("our", "own"):
                if dyn_org is None:
                    from app.core.auth import get_current_target_org
                    dyn_org = (target_org or get_current_target_org() or settings.TARGET_ORGANIZATION).strip().lower()
                expansions = [dyn_org] if dyn_org else []
            if expansions:
                for exp in expansions:
                    _add_term(exp)
        if w not in _STOPWORDS and len(w) >= 2:
            _add_term(w)
    return " | ".join(groups)


_KU_COLUMNS = (
    "id, tenant_id, organization, knowledge_class, confidence, "
    "content, source_url, enriched_by, created_at"
)


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS tenants (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    industry TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    username TEXT NOT NULL,
    email TEXT,
    password_hash TEXT NOT NULL,
    password_changed_at TEXT,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'cmo_reviewer', 'admin')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_tenant_username ON users(tenant_id, lower(username));

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_by TEXT,
    created_by_user_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at REAL NOT NULL,
    used_at REAL
);
CREATE INDEX IF NOT EXISTS idx_pwd_reset_tenant ON password_reset_tokens(tenant_id);
CREATE INDEX IF NOT EXISTS idx_pwd_reset_user ON password_reset_tokens(user_id, used_at);
CREATE INDEX IF NOT EXISTS idx_pwd_reset_expires ON password_reset_tokens(expires_at);

CREATE TABLE IF NOT EXISTS user_recovery_codes (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    used_at REAL,
    UNIQUE (user_id, code_hash)
);
CREATE INDEX IF NOT EXISTS idx_recovery_codes_tenant ON user_recovery_codes(tenant_id);
CREATE INDEX IF NOT EXISTS idx_recovery_codes_user ON user_recovery_codes(user_id, used_at);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    created_by TEXT,
    created_by_user_id TEXT,
    goal_statement TEXT NOT NULL,
    selected_option TEXT NOT NULL,
    confidence TEXT NOT NULL,
    escalated INTEGER NOT NULL DEFAULT 0,
    reasoning_source TEXT NOT NULL,
    rationale TEXT NOT NULL,
    risks TEXT NOT NULL,
    escalation_reason TEXT,
    latency_ms REAL DEFAULT 0.0,
    total_wall_ms REAL DEFAULT 0.0,
    retrieval_ms REAL DEFAULT 0.0,
    attempts INTEGER DEFAULT 1,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    thoughts_tokens INTEGER DEFAULT 0,
    facts_retrieved INTEGER DEFAULT 0,
    source TEXT DEFAULT 'mock',
    model TEXT DEFAULT 'mock-fallback',
    requested_model TEXT DEFAULT 'gemini-3.8-flash',
    fallback_used INTEGER DEFAULT 0,
    evidence_ids TEXT DEFAULT '[]',
    invalid_evidence_ids_count INTEGER DEFAULT 0,
    request_id TEXT,
    trace_id TEXT,
    cost_usd REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_decisions_created ON decisions(created_at DESC);

CREATE TABLE IF NOT EXISTS decision_reviews (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    decision_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('approved', 'rejected')),
    reviewed_by TEXT NOT NULL,
    reviewer_user_id TEXT,
    reason TEXT NOT NULL,
    reviewed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_decision ON decision_reviews(decision_id);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    user_id TEXT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT 'viewer' CHECK (role IN ('viewer', 'operator', 'cmo_reviewer', 'admin')),
    csrf_token TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS endpoint_burst_hits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    ip TEXT NOT NULL,
    hit_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_endpoint_burst_lookup ON endpoint_burst_hits(bucket, ip, hit_at);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    tenant_id TEXT NOT NULL,
    user_scope TEXT NOT NULL,
    route_key TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('in_progress', 'completed')),
    status_code INTEGER,
    response_json TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (tenant_id, user_scope, route_key, idem_key)
);
CREATE INDEX IF NOT EXISTS idx_idempotency_expires ON idempotency_keys(expires_at);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT,
    username TEXT,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    progress_stage TEXT NOT NULL DEFAULT 'queued',
    result_json TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    started_at TEXT,
    finished_at TEXT,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_tenant_created ON jobs(tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS quota_visitor_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity TEXT NOT NULL,
    quota_day REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quota_visitor_identity ON quota_visitor_actions(identity, quota_day);
CREATE INDEX IF NOT EXISTS idx_quota_visitor_day ON quota_visitor_actions(quota_day);

CREATE TABLE IF NOT EXISTS quota_ip_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip TEXT NOT NULL,
    quota_day REAL NOT NULL,
    created_at REAL NOT NULL,
    request_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_quota_ip_day ON quota_ip_actions(ip, quota_day);
CREATE INDEX IF NOT EXISTS idx_quota_ip_created ON quota_ip_actions(ip, created_at);

CREATE TABLE IF NOT EXISTS quota_global_gemini_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quota_day REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quota_global_day ON quota_global_gemini_calls(quota_day);

CREATE TABLE IF NOT EXISTS quota_reservations (
    reservation_id TEXT PRIMARY KEY,
    quota_day REAL NOT NULL,
    units_reserved INTEGER NOT NULL,
    units_consumed INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quota_res_day ON quota_reservations(quota_day, expires_at);

CREATE TABLE IF NOT EXISTS login_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip TEXT NOT NULL,
    attempted_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_failures_ip ON login_failures(ip, attempted_at);
CREATE INDEX IF NOT EXISTS idx_login_failures_attempted_at ON login_failures(attempted_at);

CREATE TABLE IF NOT EXISTS knowledge_units (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'global',
    organization TEXT NOT NULL DEFAULT 'Your organization',
    knowledge_class TEXT NOT NULL,
    confidence TEXT NOT NULL,
    content TEXT NOT NULL,
    source_url TEXT,
    enriched_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ku_org_class ON knowledge_units(organization, knowledge_class);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_units_fts USING fts5(
    id UNINDEXED,
    organization,
    knowledge_class,
    content,
    tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS trg_ku_ai AFTER INSERT ON knowledge_units BEGIN
    DELETE FROM knowledge_units_fts WHERE id = new.id;
    INSERT INTO knowledge_units_fts(id, organization, knowledge_class, content)
    VALUES (new.id, new.organization, new.knowledge_class, new.content);
END;


CREATE TRIGGER IF NOT EXISTS trg_ku_ad AFTER DELETE ON knowledge_units BEGIN
    DELETE FROM knowledge_units_fts WHERE id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS trg_ku_au AFTER UPDATE ON knowledge_units BEGIN
    DELETE FROM knowledge_units_fts WHERE id = old.id;
    INSERT INTO knowledge_units_fts(id, organization, knowledge_class, content)
    VALUES (new.id, new.organization, new.knowledge_class, new.content);
END;

-- Phase 9 (M9.1): per-agent memory. Additive — nothing above changes.
-- `namespace` is the isolation boundary: 'agent:branding', 'triage:branding+pr',
-- 'corpus:global'. Every read is scoped by it; see app/memory/store.py.
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT,
    namespace TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'episodic',      -- episodic | semantic
    content TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT '',        -- which turn/user action produced it
    confidence TEXT NOT NULL DEFAULT 'medium',
    source_turn_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memories_ns ON memories(namespace);

CREATE TABLE IF NOT EXISTS lg_checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    type TEXT,
    checkpoint BLOB NOT NULL,
    metadata BLOB NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

CREATE TABLE IF NOT EXISTS lg_checkpoint_blobs (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    version TEXT NOT NULL,
    type TEXT NOT NULL,
    value BLOB,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);

CREATE TABLE IF NOT EXISTS lg_checkpoint_writes (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    type TEXT,
    value BLOB,
    task_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT,
    namespace TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_threads_ns ON threads(namespace);

CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    thread_id TEXT NOT NULL,
    role TEXT NOT NULL,                         -- user | agent
    content TEXT NOT NULL,
    recalled_ids TEXT NOT NULL DEFAULT '[]',    -- JSON list: what this turn recalled (visible recall)
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_turns_thread ON turns(thread_id);

-- Phase 9 (M9.4): the knowledge graph. `namespace` carries the same isolation rule as
-- memories — 'corpus:global' edges are shared, 'agent:*' / 'triage:*' edges are scoped,
-- and traversal filters on it at every hop. See app/memory/graph.py.
CREATE TABLE IF NOT EXISTS edges (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'global',
    src TEXT NOT NULL,
    rel TEXT NOT NULL,
    dst TEXT NOT NULL,
    namespace TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_edges_ns ON edges(namespace);

CREATE TABLE IF NOT EXISTS m2m_api_keys (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default' REFERENCES tenants(id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'cmo_reviewer', 'admin')),
    scopes_json TEXT NOT NULL DEFAULT '["read"]',
    daily_limit INTEGER NOT NULL DEFAULT 100 CHECK (daily_limit >= 1),
    burst_limit INTEGER NOT NULL DEFAULT 60 CHECK (burst_limit >= 1),
    created_by TEXT,
    created_by_user_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at REAL,
    revoked_at REAL,
    last_used_at REAL
);
CREATE INDEX IF NOT EXISTS idx_m2m_keys_tenant ON m2m_api_keys(tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS a2a_tasks (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default' REFERENCES tenants(id) ON DELETE RESTRICT,
    context_id TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('submitted', 'working', 'input-required', 'completed', 'canceled', 'failed')),
    created_by TEXT,
    created_by_user_id TEXT,
    checkpoint_thread_id TEXT,
    decision_id TEXT,
    status_message_json TEXT,
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    history_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_created ON a2a_tasks(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_state ON a2a_tasks(tenant_id, state);
"""

_INIT_LOCK = threading.RLock()
_INITIALIZED = False
_INITIALIZED_PATH: Optional[str] = None
_INITIALIZED_RAW_PATH: Optional[str] = None
_WAL_ENABLED_PATHS: set[str] = set()


def get_connection(
    timeout: float = 10.0,
    isolation_level: Optional[str] = "",
    *,
    check_same_thread: bool = True,
):
    if is_postgres():
        return get_pg_connection(timeout=timeout)
    db_path = settings.DB_PATH
    path_key = os.path.abspath(str(db_path))
    existed = db_path.is_file()
    if not existed:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    busy_ms = max(100, min(int(float(timeout) * 1000), 60000))
    conn = sqlite3.connect(
        str(db_path),
        timeout=max(0.1, float(timeout)),
        isolation_level=isolation_level,
        check_same_thread=check_same_thread,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.create_function("is_grounded_source", 2, is_grounded_source, deterministic=True)
        conn.execute(f"PRAGMA busy_timeout = {busy_ms};")
        if not existed or path_key not in _WAL_ENABLED_PATHS:
            mode = conn.execute("PRAGMA journal_mode = WAL;").fetchone()
            if mode and str(mode[0]).lower() == "wal":
                with _INIT_LOCK:
                    _WAL_ENABLED_PATHS.add(path_key)
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn
    except Exception:
        conn.close()
        raise


def safe_rollback(conn: Any) -> None:
    """Roll back only when a transaction is active so BEGIN IMMEDIATE lock errors are not masked."""
    if getattr(conn, "in_transaction", False):
        try:
            conn.execute("ROLLBACK")
        except DB_ERRORS:
            log.warning("Rollback failed during database recovery", exc_info=True)


def reset_db_state():
    """Clear initialization singletons and close pooled backend handles for test hermeticity."""
    global _INITIALIZED, _INITIALIZED_PATH, _INITIALIZED_RAW_PATH
    with _INIT_LOCK:
        _INITIALIZED = False
        _INITIALIZED_PATH = None
        _INITIALIZED_RAW_PATH = None
        _WAL_ENABLED_PATHS.clear()
    from app.db.backend import close_pg_pools
    from app.db.redis_client import reset_redis_client
    close_pg_pools()
    reset_redis_client()
    try:
        from app.db.checkpointer import reset_checkpointer_state
        reset_checkpointer_state()
    except Exception:
        log.debug("Ignoring checkpointer reset error", exc_info=True)


import functools
import random
import time


def retry_on_locked(max_retries: int = 5, base_delay: float = 0.05, backoff_factor: float = 2.0):
    """
    Decorator adding exponential backoff retry on transient SQLite lock/busy or
    PostgreSQL deadlock/serialization errors during concurrent bursts.
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            delay = base_delay
            last_exc = None
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except DB_ERRORS as e:
                    if is_transient_db_error(e):
                        last_exc = e
                        if attempt < max_retries - 1:
                            jitter = random.uniform(0.01, 0.05)
                            time.sleep(delay + jitter)
                            delay *= backoff_factor
                            continue
                    raise
            if last_exc:
                raise last_exc
        return wrapper
    return decorator


def _init_postgres_db() -> None:
    """Apply Alembic migrations (head) and ensure 'default' and 'global' tenants exist."""
    from pathlib import Path
    from alembic import command
    from alembic.config import Config

    alembic_ini = Path(__file__).resolve().parents[2] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.attributes["skip_logging_config"] = True
    cfg.attributes["database_url"] = sqlalchemy_pg_url(settings.DATABASE_URL)
    command.upgrade(cfg, "head")

    conn = get_pg_connection()
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO tenants (id, slug, name, industry, is_active) "
            "VALUES ('default', 'default', ?, ?, TRUE) ON CONFLICT (id) DO NOTHING",
            (settings.TARGET_ORGANIZATION, settings.TARGET_INDUSTRY),
        )
        conn.execute(
            "INSERT INTO tenants (id, slug, name, industry, is_active) "
            "VALUES ('global', 'global', 'Global Grounded Corpus', 'Shared Reference Corpus', FALSE) "
            "ON CONFLICT (id) DO NOTHING",
        )
        conn.execute("COMMIT")
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


@retry_on_locked()
def init_db(force: bool = False):
    global _INITIALIZED, _INITIALIZED_PATH, _INITIALIZED_RAW_PATH
    if is_postgres():
        target_key = f"pg:{settings.DATABASE_URL.strip()}"
        with _INIT_LOCK:
            if _INITIALIZED and _INITIALIZED_PATH == target_key and not force:
                return
            _init_postgres_db()
            _INITIALIZED = True
            _INITIALIZED_PATH = target_key
            _INITIALIZED_RAW_PATH = None
            log.info("[PostgreSQL DB] Schema migrated to head and initialized")
        return

    raw_path = str(settings.DB_PATH)
    if _INITIALIZED and _INITIALIZED_RAW_PATH == raw_path and not force:
        return
    target_path = str(settings.DB_PATH.resolve())
    with _INIT_LOCK:
        if _INITIALIZED and _INITIALIZED_PATH == target_path and not force:
            _INITIALIZED_RAW_PATH = raw_path
            return
        conn = get_connection()
        try:
            with conn:
                conn.executescript(SCHEMA)
                # Serialize inspection and ALTERs across workers, preserving all-or-nothing upgrades.
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute("PRAGMA table_info(decisions)")
                existing_cols = {row["name"] for row in cursor.fetchall()}
                telemetry_cols = {
                    "tenant_id": "TEXT NOT NULL DEFAULT 'default'",
                    "created_by": "TEXT",
                    "created_by_user_id": "TEXT",
                    "escalation_reason": "TEXT",
                    "total_tokens": "INTEGER",
                    "finish_reason": "TEXT",
                    "served_model_verified": "INTEGER DEFAULT 0",
                    "workflow_type": "TEXT NOT NULL DEFAULT 'legacy'",
                    "result_json": "TEXT",
                    "review_status": "TEXT NOT NULL DEFAULT 'unreviewed'",
                    "reviewed_by": "TEXT",
                    "reviewed_at": "TEXT",
                    "latency_ms": "REAL DEFAULT 0.0",
                    "total_wall_ms": "REAL DEFAULT 0.0",
                    "retrieval_ms": "REAL DEFAULT 0.0",
                    "attempts": "INTEGER DEFAULT 1",
                    "prompt_tokens": "INTEGER DEFAULT 0",
                    "completion_tokens": "INTEGER DEFAULT 0",
                    "thoughts_tokens": "INTEGER DEFAULT 0",
                    "facts_retrieved": "INTEGER DEFAULT 0",
                    "source": "TEXT DEFAULT 'mock'",
                    "model": "TEXT DEFAULT 'mock-fallback'",
                    "requested_model": "TEXT DEFAULT 'gemini-3.8-flash'",
                    "fallback_used": "INTEGER DEFAULT 0",
                    "evidence_ids": "TEXT DEFAULT '[]'",
                    "invalid_evidence_ids_count": "INTEGER DEFAULT 0",
                    "request_id": "TEXT",
                    "trace_id": "TEXT",
                    "cost_usd": "REAL",
                }
                for col, col_type in telemetry_cols.items():
                    if col not in existing_cols:
                        conn.execute(f"ALTER TABLE decisions ADD COLUMN {col} {col_type}")

                table_upgrades = {
                    "users": {
                        "email": "TEXT",
                        "password_changed_at": "TEXT",
                    },
                    "decision_reviews": {
                        "tenant_id": "TEXT NOT NULL DEFAULT 'default'",
                        "reviewer_user_id": "TEXT",
                    },
                    "sessions": {
                        "user_id": "TEXT",
                        "tenant_id": "TEXT NOT NULL DEFAULT 'default'",
                        "role": "TEXT NOT NULL DEFAULT 'viewer'",
                        "csrf_token": "TEXT",
                    },
                    "knowledge_units": {
                        "tenant_id": "TEXT NOT NULL DEFAULT 'global'",
                    },
                    "memories": {
                        "tenant_id": "TEXT NOT NULL DEFAULT 'default'",
                        "user_id": "TEXT",
                        "metadata_json": "TEXT NOT NULL DEFAULT '{}'",
                    },
                    "threads": {
                        "tenant_id": "TEXT NOT NULL DEFAULT 'default'",
                        "user_id": "TEXT",
                    },
                    "turns": {
                        "tenant_id": "TEXT NOT NULL DEFAULT 'default'",
                    },
                    "edges": {
                        "tenant_id": "TEXT NOT NULL DEFAULT 'global'",
                    },
                }
                for tbl, cols in table_upgrades.items():
                    tbl_existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                    for col, col_type in cols.items():
                        if col not in tbl_existing:
                            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_type}")

                # Replace legacy global edge uniqueness index with tenant-scoped uniqueness.
                conn.execute("DROP INDEX IF EXISTS idx_edges_unique")
                # Backfill any legacy non-corpus edges and non-grounded agent rows to 'default' tenant.
                conn.execute(
                    "UPDATE edges SET tenant_id = 'default' "
                    "WHERE tenant_id = 'global' AND namespace != 'corpus:global'"
                )
                conn.execute(
                    "UPDATE knowledge_units SET tenant_id = 'default' "
                    "WHERE tenant_id = 'global' AND NOT is_grounded_source(enriched_by, source_url)"
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_edges_tenant_unique "
                    "ON edges(tenant_id, src, rel, dst, namespace)"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_decisions_tenant_created ON decisions(tenant_id, created_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_decisions_tenant_request_id ON decisions(tenant_id, request_id) WHERE request_id IS NOT NULL")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_decisions_tenant_trace_id ON decisions(tenant_id, trace_id) WHERE trace_id IS NOT NULL")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_reviews_tenant_decision ON decision_reviews(tenant_id, decision_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_tenant_user ON sessions(tenant_id, user_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_ku_tenant ON knowledge_units(tenant_id, created_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_tenant_ns ON memories(tenant_id, namespace, created_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_threads_tenant_ns ON threads(tenant_id, namespace, created_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_tenant_thread ON turns(tenant_id, thread_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_tenant_ns ON edges(tenant_id, namespace)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_tenant_ns_dst ON edges(tenant_id, namespace, dst)")
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_tenant_email "
                    "ON users(tenant_id, lower(email)) WHERE email IS NOT NULL"
                )

                conn.execute(
                    "INSERT OR IGNORE INTO tenants (id, slug, name, industry, is_active) "
                    "VALUES ('default', 'default', ?, ?, 1)",
                    (settings.TARGET_ORGANIZATION, settings.TARGET_INDUSTRY),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO knowledge_units_fts(id, organization, knowledge_class, content)
                    SELECT id, organization, knowledge_class, content FROM knowledge_units
                    WHERE id NOT IN (SELECT id FROM knowledge_units_fts)
                    """
                )
            _INITIALIZED = True
            _INITIALIZED_PATH = target_path
            _INITIALIZED_RAW_PATH = raw_path
            log.info(f"[SQLite DB] Initialized at {settings.DB_PATH}")
        finally:
            conn.close()


def _redact_value(value):
    """Recursively redact credentials before JSON encoding."""
    from app.services.llm_service import redact_credentials

    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


def save_decision_conn(
    conn: sqlite3.Connection,
    *,
    decision_id: str,
    goal_statement: str,
    selected_option: str,
    confidence: str,
    escalated: bool,
    reasoning_source: str,
    rationale: str,
    risks: str,
    escalation_reason: Optional[str] = None,
    workflow_type: str = "legacy",
    result: Optional[Dict[str, Any]] = None,
    latency_ms: float = 0.0,
    total_wall_ms: float = 0.0,
    retrieval_ms: float = 0.0,
    attempts: int = 1,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    thoughts_tokens: int = 0,
    facts_retrieved: int = 0,
    source: str = "mock",
    model: str = "mock-fallback",
    requested_model: str = "gemini-3.8-flash",
    fallback_used: bool = False,
    evidence_ids: Optional[List[str]] = None,
    invalid_evidence_ids_count: int = 0,
    total_tokens: Optional[int] = None,
    finish_reason: Optional[str] = None,
    served_model_verified: bool = False,
    request_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    cost_usd: Optional[float] = None,
    tenant_id: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
) -> None:
    """Insert a decision (optionally with workflow_type + result_json) inside caller's transaction."""
    from app.core.auth import get_current_actor, get_current_tenant_id
    from app.core.otel import current_trace_id
    from app.services.llm_service import redact_credentials

    eff_tenant = tenant_id or get_current_tenant_id()
    dialect = conn_dialect(conn)
    ctx_user, ctx_uid = get_current_actor()
    eff_created_by = created_by if created_by is not None else ctx_user
    eff_created_uid = created_by_user_id if created_by_user_id is not None else ctx_uid
    eff_trace_id = trace_id or current_trace_id()
    safe_req_id = redact_credentials(request_id)[:64] if request_id else None
    evidence_ids_str = json.dumps(evidence_ids or [])
    result_json_str = json.dumps(_redact_value(result)) if result is not None else None
    safe_reason = redact_credentials(escalation_reason) if escalation_reason else None

    conn.execute(
        """
        INSERT INTO decisions
        (id, tenant_id, created_by, created_by_user_id, goal_statement, selected_option, confidence, escalated,
         reasoning_source, rationale, risks, escalation_reason, workflow_type, result_json,
         latency_ms, total_wall_ms, retrieval_ms, attempts, prompt_tokens,
         completion_tokens, thoughts_tokens, facts_retrieved, source, model, requested_model, fallback_used,
         evidence_ids, invalid_evidence_ids_count, review_status, total_tokens, finish_reason,
         served_model_verified, request_id, trace_id, cost_usd)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            decision_id,
            eff_tenant,
            eff_created_by,
            eff_created_uid,
            redact_credentials(goal_statement),
            redact_credentials(selected_option),
            confidence,
            db_bool(escalated, dialect),
            reasoning_source,
            redact_credentials(rationale),
            redact_credentials(risks),
            safe_reason,
            workflow_type or "legacy",
            result_json_str,
            float(latency_ms) if latency_ms is not None else None,
            float(total_wall_ms) if total_wall_ms is not None else None,
            float(retrieval_ms or 0.0),
            int(attempts) if attempts is not None else None,
            int(prompt_tokens) if prompt_tokens is not None else None,
            int(completion_tokens) if completion_tokens is not None else None,
            int(thoughts_tokens) if thoughts_tokens is not None else None,
            int(facts_retrieved or 0),
            str(source or "mock"),
            str(model or "mock-fallback"),
            str(requested_model or "gemini-3.8-flash"),
            db_bool(fallback_used, dialect),
            evidence_ids_str,
            int(invalid_evidence_ids_count or 0),
            "pending" if escalated else "unreviewed",
            total_tokens,
            finish_reason,
            db_bool(served_model_verified, dialect),
            safe_req_id,
            eff_trace_id,
            float(cost_usd) if cost_usd is not None else None,
        ),
    )


@retry_on_locked()
def save_decision(
    decision_id: str,
    goal_statement: str,
    selected_option: str,
    confidence: str,
    escalated: bool,
    reasoning_source: str,
    rationale: str,
    risks: str,
    escalation_reason: Optional[str] = None,
    workflow_type: str = "legacy",
    result: Optional[Dict[str, Any]] = None,
    latency_ms: float = 0.0,
    total_wall_ms: float = 0.0,
    retrieval_ms: float = 0.0,
    attempts: int = 1,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    thoughts_tokens: int = 0,
    facts_retrieved: int = 0,
    source: str = "mock",
    model: str = "mock-fallback",
    requested_model: str = "gemini-3.8-flash",
    fallback_used: bool = False,
    evidence_ids: Optional[List[str]] = None,
    invalid_evidence_ids_count: int = 0,
    total_tokens: Optional[int] = None,
    finish_reason: Optional[str] = None,
    served_model_verified: bool = False,
    request_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    cost_usd: Optional[float] = None,
    tenant_id: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
):
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        save_decision_conn(
            conn,
            decision_id=decision_id,
            goal_statement=goal_statement,
            selected_option=selected_option,
            confidence=confidence,
            escalated=escalated,
            reasoning_source=reasoning_source,
            rationale=rationale,
            risks=risks,
            escalation_reason=escalation_reason,
            workflow_type=workflow_type,
            result=result,
            latency_ms=latency_ms,
            total_wall_ms=total_wall_ms,
            retrieval_ms=retrieval_ms,
            attempts=attempts,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            thoughts_tokens=thoughts_tokens,
            facts_retrieved=facts_retrieved,
            source=source,
            model=model,
            requested_model=requested_model,
            fallback_used=fallback_used,
            evidence_ids=evidence_ids,
            invalid_evidence_ids_count=invalid_evidence_ids_count,
            total_tokens=total_tokens,
            finish_reason=finish_reason,
            served_model_verified=served_model_verified,
            request_id=request_id,
            trace_id=trace_id,
            cost_usd=cost_usd,
            tenant_id=tenant_id,
            created_by=created_by,
            created_by_user_id=created_by_user_id,
        )
        conn.execute("COMMIT")
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()

_DECISION_SUMMARY_COLUMNS = (
    "id, tenant_id, created_by, created_by_user_id, goal_statement, selected_option, "
    "confidence, escalated, reasoning_source, rationale, risks, escalation_reason, "
    "latency_ms, total_wall_ms, "
    "retrieval_ms, attempts, prompt_tokens, completion_tokens, thoughts_tokens, total_tokens, "
    "finish_reason, served_model_verified, facts_retrieved, source, model, requested_model, "
    "fallback_used, evidence_ids, invalid_evidence_ids_count, request_id, trace_id, cost_usd, workflow_type, review_status, "
    "reviewed_by, reviewed_at, created_at, "
    "(result_json IS NOT NULL) AS has_result_json"
)


def count_decisions(tenant_id: Optional[str] = None) -> int:
    from app.core.auth import get_current_tenant_id

    eff_tenant = tenant_id or get_current_tenant_id()
    init_db()
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM decisions WHERE tenant_id = ?",
            (eff_tenant,),
        ).fetchone()
        return int(row["c"]) if row else 0
    finally:
        conn.close()


def get_all_decisions(
    limit: Optional[int] = None,
    offset: int = 0,
    tenant_id: Optional[str] = None,
    include_result: bool = True,
) -> List[Dict[str, Any]]:
    from app.core.auth import get_current_tenant_id

    eff_tenant = tenant_id or get_current_tenant_id()
    cols = "*" if include_result else _DECISION_SUMMARY_COLUMNS
    init_db()
    conn = get_connection()
    try:
        order_col = "seq" if conn_dialect(conn) == "postgres" else "rowid"
        if limit is not None:
            cursor = conn.execute(
                f"SELECT {cols} FROM decisions WHERE tenant_id = ? ORDER BY created_at DESC, {order_col} DESC LIMIT ? OFFSET ?",
                (eff_tenant, limit, offset),
            )
        else:
            cursor = conn.execute(
                f"SELECT {cols} FROM decisions WHERE tenant_id = ? ORDER BY created_at DESC, {order_col} DESC",
                (eff_tenant,),
            )
        return [_decode_decision(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def _safe_json_loads(raw: Any, default: Any) -> Any:
    return _backend_safe_json_loads(raw, default)


def _decode_decision(row) -> Dict[str, Any]:
    decision = dict(row)
    decision.pop("seq", None)
    decision["fallback_used"] = bool(decision["fallback_used"])
    decision["served_model_verified"] = bool(decision["served_model_verified"])
    decision["escalated"] = bool(decision.get("escalated"))
    decision["created_at"] = iso_str(decision.get("created_at"))
    decision["reviewed_at"] = iso_str(decision.get("reviewed_at"))
    ev = _safe_json_loads(decision.get("evidence_ids"), [])
    decision["evidence_ids"] = ev if isinstance(ev, list) else []
    if "result_json" in decision:
        snapshot = decision.pop("result_json", None)
        parsed = _safe_json_loads(snapshot, None)
        decision["result"] = parsed
        decision["result_available"] = parsed is not None
    else:
        has_snapshot = bool(decision.pop("has_result_json", 0))
        decision["result"] = None
        decision["result_available"] = has_snapshot
    return decision


@retry_on_locked()
def _save_workflow_result_db(decision_id: str, workflow_type: str, payload_json: str, eff_tenant: str) -> int:
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE decisions SET workflow_type = ?, result_json = ? "
            "WHERE id = ? AND tenant_id = ? AND result_json IS NULL",
            (workflow_type, payload_json, decision_id, eff_tenant),
        )
        conn.execute("COMMIT")
        return cursor.rowcount
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def save_workflow_result(
    decision_id: str,
    workflow_type: str,
    result: Dict[str, Any],
    tenant_id: Optional[str] = None,
) -> None:
    """Persist the returned contract, rather than inventing a reconstruction from a title."""
    from app.core.auth import get_current_tenant_id
    from app.core.exceptions import PersistenceError

    eff_tenant = tenant_id or get_current_tenant_id()
    try:
        updated = _save_workflow_result_db(decision_id, workflow_type, json.dumps(_redact_value(result)), eff_tenant)
        if updated != 1:
            raise PersistenceError("The workflow result could not be stored")
    except DB_ERRORS as exc:
        raise PersistenceError("The workflow result could not be stored") from exc


def get_decision(decision_id: str, tenant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    from app.core.auth import get_current_tenant_id

    eff_tenant = tenant_id or get_current_tenant_id()
    init_db()
    conn = get_connection()
    try:
        order_col = "seq" if conn_dialect(conn) == "postgres" else "rowid"
        row = conn.execute(
            "SELECT * FROM decisions WHERE id = ? AND tenant_id = ?",
            (decision_id, eff_tenant),
        ).fetchone()
        if row is None:
            return None
        decision = _decode_decision(row)
        reviews = []
        for r in conn.execute(
            f"SELECT * FROM decision_reviews WHERE decision_id = ? AND tenant_id = ? ORDER BY {order_col}",
            (decision_id, eff_tenant),
        ):
            rd = dict(r)
            rd.pop("seq", None)
            rd["reviewed_at"] = iso_str(rd.get("reviewed_at"))
            reviews.append(rd)
        decision["reviews"] = reviews
        return decision
    finally:
        conn.close()


@retry_on_locked()
def _review_decision_db(
    decision_id: str,
    status: str,
    reviewed_by: str,
    reason: str,
    reviewer_user_id: Optional[str],
    eff_tenant: str,
    owner_username: Optional[str] = None,
    owner_user_id: Optional[str] = None,
) -> bool:
    from app.core.exceptions import MakerCheckerError
    from app.core.primitives import new_id, now_iso
    from app.services.llm_service import redact_credentials

    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, created_by, created_by_user_id FROM decisions WHERE id = ? AND tenant_id = ?",
            (decision_id, eff_tenant),
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return False
        candidate_uids = {u.strip() for u in (reviewer_user_id, owner_user_id) if isinstance(u, str) and u.strip()}
        candidate_names = {n.strip().lower() for n in (reviewed_by, owner_username) if isinstance(n, str) and n.strip()}
        same_uid = bool(
            row["created_by_user_id"]
            and str(row["created_by_user_id"]).strip() in candidate_uids
        )
        same_username = bool(
            row["created_by"]
            and str(row["created_by"]).strip().lower() in candidate_names
        )
        if same_uid or same_username:
            conn.execute("COMMIT")
            raise MakerCheckerError(
                "Maker-checker violation: operators cannot self-review their own decisions."
            )
        reviewed_at = now_iso()
        conn.execute(
            """
            INSERT INTO decision_reviews
                (id, tenant_id, decision_id, status, reviewed_by, reviewer_user_id, reason, reviewed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id(), eff_tenant, decision_id, status, reviewed_by, reviewer_user_id, redact_credentials(reason), reviewed_at),
        )
        conn.execute(
            "UPDATE decisions SET review_status = ?, reviewed_by = ?, reviewed_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (status, reviewed_by, reviewed_at, decision_id, eff_tenant),
        )
        conn.execute("COMMIT")
        return True
    except MakerCheckerError:
        raise
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def review_decision(
    decision_id: str,
    status: str,
    reviewed_by: str,
    reason: str = "",
    *,
    reviewer_user_id: Optional[str] = None,
    owner_username: Optional[str] = None,
    owner_user_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> bool:
    """Append an operator review; enforce maker-checker separation and tenant isolation."""
    from app.core.auth import get_current_tenant_id
    from app.core.exceptions import PersistenceError

    if status not in ("approved", "rejected"):
        raise ValueError("review status must be approved or rejected")
    eff_tenant = tenant_id or get_current_tenant_id()
    try:
        return _review_decision_db(
            decision_id,
            status,
            reviewed_by,
            reason,
            reviewer_user_id,
            eff_tenant,
            owner_username=owner_username,
            owner_user_id=owner_user_id,
        )
    except DB_ERRORS as exc:
        log.exception("Decision review persistence failed")
        raise PersistenceError("Could not persist decision review") from exc

@retry_on_locked()
def save_knowledge_unit(
    id_str: str,
    k_class: str,
    confidence: str,
    content: str,
    organization: Optional[str] = None,
    source_url: Optional[str] = None,
    enriched_by: str = "system",
    tenant_id: Optional[str] = None,
):
    from app.core.auth import GLOBAL_TENANT_ID, get_current_target_org, get_current_tenant_id
    from app.services.llm_service import redact_credentials

    if not content or not isinstance(content, str) or not content.strip():
        raise ValueError("knowledge_unit content must be non-empty")
    if enriched_by in ("grounded_crawler", "verified_internal"):
        if not is_grounded_source(enriched_by, source_url):
            raise ValueError(f"{enriched_by} knowledge units require a valid http(s) source_url")
        if not is_valid_corpus_content(content, min_len=10):
            raise ValueError(f"{enriched_by} knowledge unit content failed corpus quality validation")

    if organization is None:
        organization = get_current_target_org()
    if tenant_id is None:
        if enriched_by == "verified_internal" or k_class == "verified_internal":
            # First-party company/product facts stay isolated to the caller's tenant.
            eff_tenant = get_current_tenant_id()
        elif enriched_by in ("system", "grounded_seed", "crawler", "grounded_crawler") or is_grounded_source(enriched_by, source_url):
            eff_tenant = GLOBAL_TENANT_ID
        else:
            eff_tenant = get_current_tenant_id()
    else:
        eff_tenant = tenant_id
    init_db()
    safe_content = redact_credentials(content)
    use_pg = is_postgres()
    vec_literal: Optional[str] = None
    if use_pg:
        vec = embed_text(f"{organization} {k_class} {safe_content}", task_type="RETRIEVAL_DOCUMENT")
        if vec is not None:
            vec_literal = format_pgvector(vec)

    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT tenant_id FROM knowledge_units WHERE id = ?",
            (id_str,),
        ).fetchone()
        if existing is not None and existing["tenant_id"] != eff_tenant:
            safe_rollback(conn)
            raise ValueError(f"knowledge_unit id {id_str!r} belongs to another tenant")
        if conn_dialect(conn) == "postgres":
            cur = conn.execute(
                """
                INSERT INTO knowledge_units
                (id, tenant_id, organization, knowledge_class, confidence, content, source_url, enriched_by, embedding)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?::vector)
                ON CONFLICT (id) DO UPDATE SET
                    organization = EXCLUDED.organization,
                    knowledge_class = EXCLUDED.knowledge_class,
                    confidence = EXCLUDED.confidence,
                    content = EXCLUDED.content,
                    source_url = EXCLUDED.source_url,
                    enriched_by = EXCLUDED.enriched_by,
                    embedding = EXCLUDED.embedding
                WHERE knowledge_units.tenant_id = EXCLUDED.tenant_id
                """,
                (
                    id_str,
                    eff_tenant,
                    organization,
                    k_class,
                    confidence,
                    safe_content,
                    source_url,
                    enriched_by,
                    vec_literal,
                ),
            )
            if cur.rowcount == 0:
                safe_rollback(conn)
                raise ValueError(f"knowledge_unit id {id_str!r} belongs to another tenant")
        else:
            conn.execute(
                """
                INSERT OR REPLACE INTO knowledge_units
                (id, tenant_id, organization, knowledge_class, confidence, content, source_url, enriched_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_str,
                    eff_tenant,
                    organization,
                    k_class,
                    confidence,
                    safe_content,
                    source_url,
                    enriched_by,
                ),
            )
        conn.execute("COMMIT")
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def _decode_ku_row(row) -> Dict[str, Any]:
    out = dict(row)
    out["created_at"] = iso_str(out.get("created_at"))
    return out


def _search_knowledge_units_pg(
    conn,
    *,
    query: str,
    limit: int,
    sourced_only: bool,
    expand_taxonomy: bool,
    eff_tenant: str,
    target_org: Optional[str],
    q_vec: Optional[List[float]] = None,
) -> List[Dict[str, Any]]:
    from app.core.auth import GLOBAL_TENANT_ID
    from app.core.exceptions import PersistenceError

    grounded_clause = " AND is_grounded = TRUE" if sourced_only else ""
    grounded_clause_k = " AND k.is_grounded = TRUE" if sourced_only else ""
    if not query:
        rows = conn.execute(
            f"SELECT {_KU_COLUMNS} FROM knowledge_units WHERE tenant_id IN (?, ?){grounded_clause} "
            f"ORDER BY created_at DESC LIMIT ?",
            (GLOBAL_TENANT_ID, eff_tenant, limit),
        ).fetchall()
        return [_decode_ku_row(r) for r in rows]

    tsq = _expand_pg_tsquery(query, expand_taxonomy=expand_taxonomy, target_org=target_org)
    if not tsq:
        rows = conn.execute(
            f"SELECT {_KU_COLUMNS} FROM knowledge_units WHERE tenant_id IN (?, ?){grounded_clause} "
            f"ORDER BY created_at DESC LIMIT ?",
            (GLOBAL_TENANT_ID, eff_tenant, limit),
        ).fetchall()
        return [_decode_ku_row(r) for r in rows]

    hardware_text = query or ""
    if expand_taxonomy:
        for word in _keywords(hardware_text):
            hardware_text += " " + " ".join(_TAXONOMY_EXPANSIONS.get(word, []))
    hardware_terms = sorted(set(re.findall(
        r"\b(?:A100|B200|GB200|GB300|H100|H200|GH200|L40S?|L4|RTX\s*4090)\b",
        hardware_text, re.IGNORECASE,
    )))
    priority_expr = "1"
    if hardware_terms:
        matches = " OR ".join("k.content ILIKE ?" for _ in hardware_terms)
        priority_expr = f"CASE WHEN k.knowledge_class = 'hardware' AND ({matches}) THEN 0 ELSE 1 END"

    candidate_limit = max(limit * 3, 30)
    try:
        lex_rows = conn.execute(
            f"""
            SELECT {_KU_COLUMNS},
                   ({priority_expr}) AS hw_priority,
                   ts_rank_cd(k.search_vector, to_tsquery('english', ?)) AS rank
            FROM knowledge_units k
            WHERE k.search_vector @@ to_tsquery('english', ?)
              AND k.tenant_id IN (?, ?){grounded_clause_k}
            ORDER BY hw_priority ASC, rank DESC
            LIMIT ?
            """,
            (
                *[f"%{term}%" for term in hardware_terms],
                tsq,
                tsq,
                GLOBAL_TENANT_ID,
                eff_tenant,
                candidate_limit,
            ),
        ).fetchall()
    except DB_ERRORS as e:
        log.error("[PostgreSQL FTS] tsquery failed; refusing silent unranked fallback: %s", type(e).__name__)
        raise PersistenceError("Knowledge search index unavailable") from e

    # Semantic pgvector HNSW candidate search + weighted RRF.
    # Coverage gate: skip vector fusion during partial rollouts (< 80% embedded) so
    # un-embedded grounded rows are never outranked by a handful of newly-embedded rows.
    vec_rows: List[Any] = []
    if q_vec is not None:
        vec_lit = format_pgvector(q_vec)
        try:
            cov_row = conn.execute(
                f"SELECT COUNT(*) AS total, COUNT(embedding) AS embedded FROM knowledge_units k "
                f"WHERE k.tenant_id IN (?, ?){grounded_clause_k}",
                (GLOBAL_TENANT_ID, eff_tenant),
            ).fetchone()
            total_ku = int(cov_row["total"] or 0) if cov_row else 0
            emb_ku = int(cov_row["embedded"] or 0) if cov_row else 0
            if total_ku > 0 and emb_ku >= 0.8 * total_ku:
                vec_rows = conn.execute(
                    f"""
                    SELECT {_KU_COLUMNS},
                           ({priority_expr}) AS hw_priority
                    FROM knowledge_units k
                    WHERE k.embedding IS NOT NULL
                      AND k.tenant_id IN (?, ?){grounded_clause_k}
                    ORDER BY k.embedding <=> ?::vector ASC
                    LIMIT ?
                    """,
                    (
                        *[f"%{term}%" for term in hardware_terms],
                        GLOBAL_TENANT_ID,
                        eff_tenant,
                        vec_lit,
                        candidate_limit,
                    ),
                ).fetchall()
        except DB_ERRORS as exc:
            safe_rollback(conn)
            log.warning("[pgvector] Semantic query failed (%s); using lexical results", type(exc).__name__)
            vec_rows = []

    if not vec_rows:
        out = []
        for r in lex_rows[:limit]:
            d = _decode_ku_row(r)
            d.pop("hw_priority", None)
            out.append(d)
        return out

    by_id: Dict[str, Dict[str, Any]] = {}
    hw_map: Dict[str, int] = {}
    for r in lex_rows:
        d = _decode_ku_row(r)
        hw_map[d["id"]] = int(d.pop("hw_priority", 1))
        by_id[d["id"]] = d
    for r in vec_rows:
        d = _decode_ku_row(r)
        hw_val = int(d.pop("hw_priority", 1))
        if d["id"] not in by_id:
            by_id[d["id"]] = d
            hw_map[d["id"]] = hw_val
        else:
            hw_map[d["id"]] = min(hw_map[d["id"]], hw_val)

    fused_ids = reciprocal_rank_fusion(
        [r["id"] for r in lex_rows],
        [r["id"] for r in vec_rows],
        k=60,
        lexical_weight=1.0,
        vector_weight=0.5,
    )
    # Preserve explicit hardware SKU priority tier above non-hardware mentions.
    fused_ids.sort(key=lambda iid: hw_map.get(iid, 1))
    return [by_id[iid] for iid in fused_ids[:limit]]


def search_knowledge_units(
    query: str = "",
    limit: int = 15,
    sourced_only: bool = False,
    expand_taxonomy: bool = False,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Search knowledge units using FTS5 BM25 (SQLite) or tsvector + pgvector RRF (PostgreSQL).

    `sourced_only` restricts results to the crawled corpus (L0).
    `expand_taxonomy` applies deterministic domain expansion before search.
    """
    from app.core.auth import GLOBAL_TENANT_ID, get_current_tenant_id

    eff_tenant = tenant_id or get_current_tenant_id()
    init_db()
    # Compute embedding BEFORE checking out a pooled PG connection so slow HTTP never holds DB connections.
    q_vec = embed_text(query, task_type="RETRIEVAL_QUERY") if (query and is_postgres()) else None
    conn = get_connection()
    try:
        if conn_dialect(conn) == "postgres":
            return _search_knowledge_units_pg(
                conn,
                query=query,
                limit=limit,
                sourced_only=sourced_only,
                expand_taxonomy=expand_taxonomy,
                eff_tenant=eff_tenant,
                target_org=target_org,
                q_vec=q_vec,
            )
        agent_filter = " AND is_grounded_source(enriched_by, source_url)" if sourced_only else ""
        match_query = (
            _expand_query_terms(query, expand_taxonomy=expand_taxonomy, target_org=target_org)
            if query
            else ""
        )
        if not match_query:
            cursor = conn.execute(
                f"SELECT * FROM knowledge_units WHERE tenant_id IN (?, ?){agent_filter} ORDER BY created_at DESC LIMIT ?",
                (GLOBAL_TENANT_ID, eff_tenant, limit),
            )
            return [dict(row) for row in cursor.fetchall()]

        agent_filter_k = " AND is_grounded_source(k.enriched_by, k.source_url)" if sourced_only else ""
        # Keep an explicit SKU/family request ahead of generic GPU-page wording.
        # Ranking changes relevance only; it does not infer complete availability.
        hardware_text = query or ""
        if expand_taxonomy:
            for word in _keywords(hardware_text):
                hardware_text += " " + " ".join(_TAXONOMY_EXPANSIONS.get(word, []))
        hardware_terms = sorted(set(re.findall(
            r"\b(?:A100|B200|GB200|GB300|H100|H200|GH200|L40S?|L4|RTX\s*4090)\b",
            hardware_text, re.IGNORECASE,
        )))
        priority = ""
        if hardware_terms:
            matches = " OR ".join("k.content LIKE ?" for _ in hardware_terms)
            priority = f"CASE WHEN k.knowledge_class = 'hardware' AND ({matches}) THEN 0 ELSE 1 END, "
        sql = f"""
        SELECT k.id, k.tenant_id, k.organization, k.knowledge_class, k.confidence, k.content, k.source_url, k.enriched_by, k.created_at,
               bm25(knowledge_units_fts) AS rank
        FROM knowledge_units_fts fts
        JOIN knowledge_units k ON fts.id = k.id
        WHERE knowledge_units_fts MATCH ? AND k.tenant_id IN (?, ?){agent_filter_k}
        ORDER BY {priority}rank ASC
        LIMIT ?
        """
        try:
            cursor = conn.execute(
                sql,
                (match_query, GLOBAL_TENANT_ID, eff_tenant, *[f"%{term}%" for term in hardware_terms], limit),
            )
            return [dict(row) for row in cursor.fetchall()]
        except sqlite3.OperationalError as e:
            from app.core.exceptions import PersistenceError

            log.error("[FTS5] MATCH query failed; refusing silent unranked fallback: %s", type(e).__name__)
            raise PersistenceError("Knowledge search index unavailable") from e
    finally:
        conn.close()


def get_all_knowledge_units(
    tenant_id: Optional[str] = None,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Return all tenant-visible knowledge units without a silent 100-row cap."""
    from app.core.auth import GLOBAL_TENANT_ID, get_current_tenant_id

    eff_tenant = tenant_id or get_current_tenant_id()
    init_db()
    conn = get_connection()
    try:
        sql = f"SELECT {_KU_COLUMNS} FROM knowledge_units WHERE tenant_id IN (?, ?) ORDER BY created_at DESC, id ASC"
        params: List[Any] = [GLOBAL_TENANT_ID, eff_tenant]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        rows = conn.execute(sql, tuple(params)).fetchall()
        if conn_dialect(conn) == "postgres":
            return [_decode_ku_row(r) for r in rows]
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_competitor_facts(
    limit: int = 200,
    target_org: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The digest's 'Competitor Movement Filter': rival facts only, no internal target org or legacy noise."""
    from app.core.auth import GLOBAL_TENANT_ID, get_current_target_org, get_current_tenant_id

    if target_org is None:
        target_org = get_current_target_org()
    eff_tenant = tenant_id or get_current_tenant_id()
    init_db()
    conn = get_connection()
    try:
        if conn_dialect(conn) == "postgres":
            cursor = conn.execute(
                f"""
                SELECT {_KU_COLUMNS} FROM knowledge_units
                WHERE tenant_id IN (?, ?)
                  AND lower(trim(organization)) != lower(trim(?))
                  AND lower(trim(organization)) != lower(trim(?) || ' (us)')
                  AND organization NOT ILIKE '%(us)%'
                  AND enriched_by = 'grounded_crawler'
                  AND lower(coalesce(knowledge_class, '')) != 'verified_internal'
                  AND is_grounded = TRUE
                ORDER BY organization, knowledge_class
                LIMIT ?
                """,
                (GLOBAL_TENANT_ID, eff_tenant, target_org, target_org, limit),
            )
            return [_decode_ku_row(row) for row in cursor.fetchall()]
        cursor = conn.execute(
            """
            SELECT * FROM knowledge_units
            WHERE tenant_id IN (?, ?)
              AND lower(trim(organization)) != lower(trim(?))
              AND lower(trim(organization)) != lower(trim(?) || ' (us)')
              AND organization NOT LIKE '%(Us)%'
              AND enriched_by = 'grounded_crawler'
              AND lower(coalesce(knowledge_class, '')) != 'verified_internal'
              AND is_grounded_source(enriched_by, source_url)
            ORDER BY organization, knowledge_class
            LIMIT ?
            """,
            (GLOBAL_TENANT_ID, eff_tenant, target_org, target_org, limit),
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()
