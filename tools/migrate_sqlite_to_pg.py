"""Idempotent SQLite -> PostgreSQL ETL filtering out polluted test/junk rows.

Usage:
    python tools/migrate_sqlite_to_pg.py --sqlite-path app/data/marketing_os.db --pg-url postgresql://...
    python tools/migrate_sqlite_to_pg.py --sqlite-path app/data/marketing_os.db --pg-url postgresql://... --dry-run
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.grounding import is_grounded_source, is_valid_corpus_content
from app.db.backend import get_pg_connection, normalize_pg_url, safe_json_loads
from app.db.embeddings import embed_text, format_pgvector

_POLLUTED_MARKERS = ("pytest", "mock-test", "test-tenant-", "smoke-test", "tmp_path")


def _is_polluted(value: Optional[str]) -> bool:
    low = (value or "").strip().lower()
    return any(m in low for m in _POLLUTED_MARKERS)


def _fetch_sqlite_rows(conn: sqlite3.Connection, table: str) -> List[Dict[str, Any]]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if not exists:
        return []
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]


def migrate_sqlite_to_pg(
    sqlite_path: Path,
    pg_url: str,
    *,
    dry_run: bool = False,
    compute_embeddings: bool = False,
) -> Dict[str, Any]:
    """Copy clean, non-polluted records from SQLite into PostgreSQL idempotently."""
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite source database not found: {sqlite_path}")

    uri = f"{sqlite_path.resolve().as_uri()}?mode=ro"
    src = sqlite3.connect(uri, uri=True)
    src.row_factory = sqlite3.Row
    summary: Dict[str, Any] = {
        "dry_run": dry_run,
        "source_counts": {},
        "filtered_out": {},
        "loaded_counts": {},
    }
    try:
        tenants_raw = _fetch_sqlite_rows(src, "tenants")
        users_raw = _fetch_sqlite_rows(src, "users")
        ku_raw = _fetch_sqlite_rows(src, "knowledge_units")
        decisions_raw = _fetch_sqlite_rows(src, "decisions")
        reviews_raw = _fetch_sqlite_rows(src, "decision_reviews")
        threads_raw = _fetch_sqlite_rows(src, "threads")
        turns_raw = _fetch_sqlite_rows(src, "turns")
        memories_raw = _fetch_sqlite_rows(src, "memories")
        edges_raw = _fetch_sqlite_rows(src, "edges")
    finally:
        src.close()

    for name, rows in (
        ("tenants", tenants_raw),
        ("users", users_raw),
        ("knowledge_units", ku_raw),
        ("decisions", decisions_raw),
        ("decision_reviews", reviews_raw),
        ("threads", threads_raw),
        ("turns", turns_raw),
        ("memories", memories_raw),
        ("edges", edges_raw),
    ):
        summary["source_counts"][name] = len(rows)

    valid_tenant_ids: Set[str] = {"default", "global"}
    clean_tenants: List[Dict[str, Any]] = []
    for r in tenants_raw:
        tid = (r.get("id") or "").strip()
        if not tid or _is_polluted(tid) or _is_polluted(r.get("name")):
            continue
        valid_tenant_ids.add(tid)
        clean_tenants.append(r)

    clean_users = [
        r for r in users_raw
        if r.get("tenant_id") in valid_tenant_ids
        and r.get("username")
        and not _is_polluted(r.get("username"))
        and r.get("role") in ("viewer", "operator", "cmo_reviewer", "admin")
    ]

    clean_ku = []
    for r in ku_raw:
        tid = r.get("tenant_id") or "global"
        content = r.get("content") or ""
        enriched_by = r.get("enriched_by") or "system"
        source_url = r.get("source_url")
        if tid not in valid_tenant_ids or _is_polluted(r.get("id")):
            continue
        if not is_valid_corpus_content(content, min_len=10):
            continue
        if enriched_by in ("grounded_crawler", "verified_internal") and not is_grounded_source(enriched_by, source_url):
            continue
        clean_ku.append(r)

    clean_decisions = []
    valid_decision_ids: Set[str] = set()
    for r in decisions_raw:
        tid = r.get("tenant_id") or "default"
        goal = (r.get("goal_statement") or "").strip()
        if tid not in valid_tenant_ids or not goal or _is_polluted(r.get("id")) or _is_polluted(goal):
            continue
        valid_decision_ids.add(r["id"])
        clean_decisions.append(r)

    clean_reviews = [
        r for r in reviews_raw
        if (r.get("tenant_id") or "default") in valid_tenant_ids
        and r.get("decision_id") in valid_decision_ids
        and r.get("status") in ("approved", "rejected")
    ]

    clean_threads = []
    valid_thread_ids: Set[str] = set()
    for r in threads_raw:
        tid = r.get("tenant_id") or "default"
        if tid not in valid_tenant_ids or _is_polluted(r.get("id")) or _is_polluted(r.get("title")):
            continue
        valid_thread_ids.add(r["id"])
        clean_threads.append(r)

    clean_turns = [
        r for r in turns_raw
        if (r.get("tenant_id") or "default") in valid_tenant_ids
        and r.get("thread_id") in valid_thread_ids
        and (r.get("content") or "").strip()
    ]

    clean_memories = [
        r for r in memories_raw
        if (r.get("tenant_id") or "default") in valid_tenant_ids
        and not _is_polluted(r.get("id"))
        and (r.get("content") or "").strip()
        and r.get("tier", "episodic") in ("episodic", "semantic")
    ]

    clean_edges = [
        r for r in edges_raw
        if (r.get("tenant_id") or "global") in valid_tenant_ids
        and r.get("src") and r.get("rel") and r.get("dst") and r.get("namespace")
    ]

    clean_map = {
        "tenants": clean_tenants,
        "users": clean_users,
        "knowledge_units": clean_ku,
        "decisions": clean_decisions,
        "decision_reviews": clean_reviews,
        "threads": clean_threads,
        "turns": clean_turns,
        "memories": clean_memories,
        "edges": clean_edges,
    }
    for name, cleaned in clean_map.items():
        summary["filtered_out"][name] = summary["source_counts"][name] - len(cleaned)
        summary["loaded_counts"][name] = len(cleaned)

    if dry_run:
        return summary

    # Precompute optional embeddings BEFORE opening the PostgreSQL transaction.
    ku_vecs: Dict[str, Optional[str]] = {}
    mem_vecs: Dict[str, Optional[str]] = {}
    if compute_embeddings:
        for r in clean_ku:
            vec = embed_text(
                f"{r.get('organization', '')} {r.get('knowledge_class', '')} {r.get('content', '')}",
                task_type="RETRIEVAL_DOCUMENT",
            )
            ku_vecs[r["id"]] = format_pgvector(vec) if vec is not None else None
        for r in clean_memories:
            vec = embed_text(r["content"], task_type="RETRIEVAL_DOCUMENT")
            mem_vecs[r["id"]] = format_pgvector(vec) if vec is not None else None

    dst = get_pg_connection(url=normalize_pg_url(pg_url))
    try:
        dst.execute("BEGIN")
        for r in clean_tenants:
            if r.get("created_at"):
                dst.execute(
                    "INSERT INTO tenants (id, slug, name, industry, is_active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (r["id"], r.get("slug") or r["id"], r.get("name") or r["id"], r.get("industry") or "", bool(r.get("is_active", 1)), r["created_at"]),
                )
            else:
                dst.execute(
                    "INSERT INTO tenants (id, slug, name, industry, is_active) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (r["id"], r.get("slug") or r["id"], r.get("name") or r["id"], r.get("industry") or "", bool(r.get("is_active", 1))),
                )
        for r in clean_users:
            if r.get("created_at"):
                dst.execute(
                    "INSERT INTO users (id, tenant_id, username, password_hash, role, is_active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (r["id"], r["tenant_id"], r["username"], r["password_hash"], r["role"], bool(r.get("is_active", 1)), r["created_at"]),
                )
            else:
                dst.execute(
                    "INSERT INTO users (id, tenant_id, username, password_hash, role, is_active) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (r["id"], r["tenant_id"], r["username"], r["password_hash"], r["role"], bool(r.get("is_active", 1))),
                )
        for r in clean_ku:
            tid = r.get("tenant_id") or "global"
            vec_lit = ku_vecs.get(r["id"])
            if r.get("created_at"):
                dst.execute(
                    "INSERT INTO knowledge_units "
                    "(id, tenant_id, organization, knowledge_class, confidence, content, source_url, enriched_by, embedding, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?::vector, ?) ON CONFLICT (id) DO NOTHING",
                    (
                        r["id"], tid, r.get("organization") or "Your organization",
                        r.get("knowledge_class") or "positioning", r.get("confidence") or "medium",
                        r["content"], r.get("source_url"), r.get("enriched_by") or "system",
                        vec_lit, r["created_at"],
                    ),
                )
            else:
                dst.execute(
                    "INSERT INTO knowledge_units "
                    "(id, tenant_id, organization, knowledge_class, confidence, content, source_url, enriched_by, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?::vector) ON CONFLICT (id) DO NOTHING",
                    (
                        r["id"], tid, r.get("organization") or "Your organization",
                        r.get("knowledge_class") or "positioning", r.get("confidence") or "medium",
                        r["content"], r.get("source_url"), r.get("enriched_by") or "system",
                        vec_lit,
                    ),
                )
        for r in clean_decisions:
            ev = safe_json_loads(r.get("evidence_ids"), [])
            res_obj = safe_json_loads(r.get("result_json"), None)
            dst.execute(
                "INSERT INTO decisions "
                "(id, tenant_id, created_by, created_by_user_id, goal_statement, selected_option, confidence, escalated, "
                "reasoning_source, rationale, risks, escalation_reason, workflow_type, result_json, review_status, "
                "reviewed_by, latency_ms, total_wall_ms, retrieval_ms, attempts, prompt_tokens, completion_tokens, "
                "thoughts_tokens, total_tokens, finish_reason, served_model_verified, facts_retrieved, source, model, "
                "requested_model, fallback_used, evidence_ids, invalid_evidence_ids_count) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO NOTHING",
                (
                    r["id"],
                    r.get("tenant_id") or "default",
                    r.get("created_by"),
                    r.get("created_by_user_id"),
                    r["goal_statement"],
                    r.get("selected_option") or "",
                    r.get("confidence") or "Low",
                    bool(r.get("escalated", 0)),
                    r.get("reasoning_source") or "sqlite-etl",
                    r.get("rationale") or "",
                    r.get("risks") or "",
                    r.get("escalation_reason"),
                    r.get("workflow_type") or "legacy",
                    json.dumps(res_obj) if res_obj is not None else None,
                    r.get("review_status") or "unreviewed",
                    r.get("reviewed_by"),
                    r.get("latency_ms", 0.0),
                    r.get("total_wall_ms", 0.0),
                    r.get("retrieval_ms", 0.0),
                    r.get("attempts", 1),
                    r.get("prompt_tokens", 0),
                    r.get("completion_tokens", 0),
                    r.get("thoughts_tokens", 0),
                    r.get("total_tokens"),
                    r.get("finish_reason"),
                    bool(r.get("served_model_verified", 0)),
                    r.get("facts_retrieved", 0),
                    r.get("source") or "mock",
                    r.get("model") or "mock-fallback",
                    r.get("requested_model") or "gemini-3.8-flash",
                    bool(r.get("fallback_used", 0)),
                    json.dumps(ev if isinstance(ev, list) else []),
                    r.get("invalid_evidence_ids_count", 0),
                ),
            )
        for r in clean_reviews:
            dst.execute(
                "INSERT INTO decision_reviews "
                "(id, tenant_id, decision_id, status, reviewed_by, reviewer_user_id, reason, reviewed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
                (
                    r["id"],
                    r.get("tenant_id") or "default",
                    r["decision_id"],
                    r["status"],
                    r.get("reviewed_by") or "reviewer",
                    r.get("reviewer_user_id"),
                    r.get("reason") or "",
                    r.get("reviewed_at") or "1970-01-01T00:00:00+00:00",
                ),
            )
        for r in clean_threads:
            dst.execute(
                "INSERT INTO threads (id, tenant_id, user_id, namespace, title) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
                (r["id"], r.get("tenant_id") or "default", r.get("user_id"), r["namespace"], r.get("title") or ""),
            )
        for r in clean_turns:
            rec = safe_json_loads(r.get("recalled_ids"), [])
            dst.execute(
                "INSERT INTO turns (id, tenant_id, thread_id, role, content, recalled_ids) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
                (r["id"], r.get("tenant_id") or "default", r["thread_id"], r["role"], r["content"], json.dumps(rec if isinstance(rec, list) else [])),
            )
        for r in clean_memories:
            meta = safe_json_loads(r.get("metadata_json"), {})
            vec_lit = mem_vecs.get(r["id"])
            dst.execute(
                "INSERT INTO memories "
                "(id, tenant_id, user_id, namespace, tier, content, provenance, confidence, source_turn_id, metadata_json, hit_count, embedding, created_at, last_used_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?::vector, COALESCE(?, NOW()), ?) ON CONFLICT (id) DO NOTHING",
                (
                    r["id"],
                    r.get("tenant_id") or "default",
                    r.get("user_id"),
                    r["namespace"],
                    r.get("tier") or "episodic",
                    r["content"],
                    r.get("provenance") or "",
                    r.get("confidence") or "medium",
                    r.get("source_turn_id"),
                    json.dumps(meta if isinstance(meta, dict) else {}),
                    int(r.get("hit_count") or 0),
                    vec_lit,
                    r.get("created_at") or None,
                    r.get("last_used_at") or None,
                ),
            )
        for r in clean_edges:
            dst.execute(
                "INSERT INTO edges (id, tenant_id, src, rel, dst, namespace, provenance, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, NOW())) ON CONFLICT DO NOTHING",
                (
                    r["id"],
                    r.get("tenant_id") or "global",
                    r["src"],
                    r["rel"],
                    r["dst"],
                    r["namespace"],
                    r.get("provenance") or "",
                    r.get("created_at") or None,
                ),
            )
        dst.execute("COMMIT")
    except Exception:
        if dst.in_transaction:
            dst.rollback()
        raise
    finally:
        dst.close()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate clean SQLite data into PostgreSQL + pgvector.")
    parser.add_argument("--sqlite-path", required=True, type=Path, help="Path to source SQLite DB file.")
    parser.add_argument("--pg-url", required=True, help="Target PostgreSQL connection URL.")
    parser.add_argument("--dry-run", action="store_true", help="Filter and count rows without writing to Postgres.")
    parser.add_argument("--compute-embeddings", action="store_true", help="Populate pgvector embeddings during load.")
    args = parser.parse_args()
    result = migrate_sqlite_to_pg(
        args.sqlite_path,
        args.pg_url,
        dry_run=args.dry_run,
        compute_embeddings=args.compute_embeddings,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
