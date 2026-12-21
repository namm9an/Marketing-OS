"""Explicit, idempotent database bootstrap CLI (never run on module import)."""

import argparse
import os
from contextlib import closing

from app.core.auth import DEFAULT_TENANT_ID, ensure_bootstrap_user
from app.core.config import settings
from app.db.backend import is_postgres
from app.db.checkpointer import ensure_checkpointer_setup
from app.db.database import get_connection, init_db
from app.db.grounded_seed import seed_grounded_knowledge
from app.memory.graph import CORPUS_NS, rebuild_corpus_graph


def bootstrap(rebuild_graph: bool = False) -> None:
    """Ensure DB directory, schema, checkpointer tables, default tenant/users, starter corpus, and graph."""
    if not is_postgres():
        settings.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    init_db()
    ensure_checkpointer_setup()
    ensure_bootstrap_user(
        settings.ADMIN_USER,
        settings.ADMIN_PASSWORD,
        role="admin",
        tenant_id=DEFAULT_TENANT_ID,
    )
    reviewer_user = (os.environ.get("REVIEWER_USER") or "").strip()
    reviewer_pass = os.environ.get("REVIEWER_PASSWORD") or ""
    if reviewer_user and reviewer_pass:
        ensure_bootstrap_user(
            reviewer_user,
            reviewer_pass,
            role="cmo_reviewer",
            tenant_id=DEFAULT_TENANT_ID,
        )
    seed_grounded_knowledge(only_if_empty=True)
    needs_graph = rebuild_graph
    if not needs_graph:
        with closing(get_connection()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM edges WHERE namespace = ? AND tenant_id = 'global'",
                (CORPUS_NS,),
            ).fetchone()
            needs_graph = (row["c"] if row else 0) == 0
    if needs_graph:
        rebuild_corpus_graph()


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize Marketing OS database and starter corpus.")
    parser.add_argument(
        "--rebuild-graph",
        action="store_true",
        help="Force rebuilding corpus:global graph edges even when edges already exist.",
    )
    args = parser.parse_args()
    bootstrap(rebuild_graph=args.rebuild_graph)


if __name__ == "__main__":
    main()
