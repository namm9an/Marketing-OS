"""
The promotion gate (Phase 9, M9.2) — design_doc.md §9.5.

Decides what a conversation turn is allowed to leave behind. Without this, an agent
writes its own prose back into its own memory and reads it next session as fact —
*temporal memory contamination*, where each decision made on poisoned memory produces
further poisoned memories. **This project has already hit that bug once:** M5 needed
`enriched_by NOT LIKE '%agent%'` in get_competitor_facts() to stop agent output being
cited back as grounded intelligence. The gate is the same guarantee for L1.

Two rules do the work:

1. **Only the user's own turns are candidates.** Model output is never a candidate,
   whatever it says. This one line is the whole contamination defence.
2. **Only three kinds of user signal are admitted** — corrections, stated preferences,
   and ratified decisions. Questions and chatter are discarded.

Promotion episodic -> semantic requires **repetition** (the standard 3-occurrence
heuristic), never a single mention.

ponytail: the classifier is deterministic keyword matching, not an LLM call. Two
reasons. An LLM deciding what to remember reintroduces exactly the non-determinism
the gate exists to remove, and the error costs are asymmetric — a missed memory is
recoverable (the user restates it), an admitted hallucination is not. So the patterns
are deliberately tight and it under-admits on purpose. Upgrade to a classifier call
only if real transcripts show it dropping signal the user then has to repeat.
"""

import re
from typing import Any, Dict, List, Optional

from app.core.primitives import new_id
from app.db.database import _keywords as keywords, retry_on_locked
from app.memory import graph, store

# Rule 2. Checked in this order — the first match wins, most specific first.
_CATEGORY_PATTERNS = (
    (
        "correction",
        re.compile(
            r"(^no\b|\b(don'?t|do not|never|stop|avoid|wrong|incorrect|"
            r"instead of|rather than|not\s+[^,.!?\n]+\s*,?\s*but)\b)",
            re.I,
        ),
    ),
    (
        "decision",
        re.compile(
            r"\b(approved?|ratified?|signed? off|go with|going with|"
            r"we(?:'ve| have) decided|decided|decided on|ship it|lock\s+(?:it|this|that\s+)?in|lock in)\b",
            re.I,
        ),
    ),
    (
        "preference",
        re.compile(
            r"\b(prefer(?:s|ence)?|always|from now on|going forward|remember that|"
            r"make sure|keep it|our (?:tone|voice|style|brand|line)|"
            r"we (?:want|like|need)|tone should|positioning should|developer-first)\b",
            re.I,
        ),
    ),
)

# Corrections and ratified decisions are the CMO speaking; preferences are softer.
_CONFIDENCE = {"correction": "high", "decision": "high", "preference": "medium"}

_MIN_LENGTH = 12          # "ok", "thanks", "yes please" carry nothing
_PROMOTE_AFTER = 3        # occurrences before episodic -> semantic
_DUPLICATE_OVERLAP = 0.6  # share of the smaller keyword set
_MIN_SHARED_TERMS = 2


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower().rstrip(".!")


def classify(role: str, content: str) -> Optional[str]:
    """Return the admitted category, or None if this turn leaves no memory."""
    if role != "user":
        return None  # rule 1 — the contamination defence
    text = (content or "").strip()
    if len(text) < _MIN_LENGTH:
        return None
    # Questions ask — they do not assert standing corrections, decisions, or preferences.
    if text.endswith("?"):
        return None
    for category, pattern in _CATEGORY_PATTERNS:
        if pattern.search(text):
            return category
    return None


def _near_duplicates(
    namespace: str,
    content: str,
    tenant_id: Optional[str] = None,
    *,
    conn=None,
) -> List[Dict[str, Any]]:
    """Prior memories in this namespace saying substantially the same thing."""
    terms = set(keywords(content))
    if not terms:
        return []
    eff_tenant = store._resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    own_conn = conn is None
    if own_conn:
        store.init_db()
        conn = store.get_connection()
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, tier, content FROM memories "
                "WHERE tenant_id = ? AND namespace = ? ORDER BY created_at DESC",
                (eff_tenant, namespace),
            ).fetchall()
        ]
    finally:
        if own_conn:
            conn.close()
    out = []
    for row in rows:
        other = set(keywords(row["content"]))
        shared = terms & other
        if len(shared) < _MIN_SHARED_TERMS:
            continue
        if len(shared) / min(len(terms), len(other)) >= _DUPLICATE_OVERLAP:
            out.append(row)
    return out


def admit_conn(
    conn,
    namespace: str,
    role: str,
    content: str,
    *,
    turn_id: str = "",
    eff_tenant: str = "default",
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run promotion gate admission + anchoring inside the caller's active write transaction."""
    from app.core.auth import get_current_actor
    from app.services.llm_service import redact_credentials

    store.validate_ns(namespace)
    if role != "user":
        return {
            "admitted": False,
            "reason": "model prose is strictly blocked from memory (role != 'user')",
            "memory_id": None,
        }

    category = classify(role, content)
    if category is None:
        return {"admitted": False, "reason": "not user-sourced signal", "memory_id": None}

    if user_id is None:
        _, user_id = get_current_actor()
    clean_content = redact_credentials(content.strip())
    provenance = f"user:{category}:{turn_id}" if turn_id else f"user:{category}"

    dupes = _near_duplicates(namespace, content, tenant_id=eff_tenant, conn=conn)
    exact = next((d for d in dupes if _norm(d["content"]) == _norm(clean_content)), None)
    if exact:
        # Restating something verbatim IS the repetition signal — increment hit_count
        # and promote in place rather than accumulating identical rows.
        conn.execute(
            "UPDATE memories SET hit_count = hit_count + 1, "
            "last_used_at = datetime('now'), tier = 'semantic' "
            "WHERE id = ? AND tenant_id = ?",
            (exact["id"], eff_tenant),
        )
        return {
            "admitted": True,
            "reason": f"{category} restated — promoted to semantic",
            "memory_id": exact["id"],
            "tier": "semantic",
            "category": category,
        }

    tier = "semantic" if len(dupes) + 1 >= _PROMOTE_AFTER else "episodic"
    memory_id = new_id()
    conn.execute(
        """
        INSERT INTO memories
            (id, tenant_id, user_id, namespace, tier, content, provenance, confidence, source_turn_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            memory_id,
            eff_tenant,
            user_id,
            namespace,
            tier,
            clean_content,
            provenance,
            _CONFIDENCE[category],
            turn_id or None,
        ),
    )
    # M9.4: link the new memory to the entities it names inside the same atomic transaction.
    anchors = graph.anchor_memory_conn(conn, memory_id, namespace, content, eff_tenant)

    reason = f"{category} admitted"
    if tier == "semantic":
        reason += f" (recurring, {len(dupes) + 1} occurrences — promoted)"
    return {
        "admitted": True,
        "reason": reason,
        "memory_id": memory_id,
        "tier": tier,
        "category": category,
        "anchors": anchors,
    }


@retry_on_locked()
def admit(
    namespace: str,
    role: str,
    content: str,
    turn_id: str = "",
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one turn past the gate. Writes at most one memory, only to `namespace`.

    Duplicate check, memory write/promotion, and graph anchoring execute in one atomic
    BEGIN IMMEDIATE transaction so concurrent turns cannot race and failed anchoring
    never leaves an orphaned memory row behind.
    """
    store.validate_ns(namespace)
    eff_tenant = store._resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    if role != "user":
        return {
            "admitted": False,
            "reason": "model prose is strictly blocked from memory (role != 'user')",
            "memory_id": None,
        }

    if classify(role, content) is None:
        return {"admitted": False, "reason": "not user-sourced signal", "memory_id": None}

    store.init_db()
    conn = store.get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            verdict = admit_conn(
                conn,
                namespace,
                role,
                content,
                turn_id=turn_id,
                eff_tenant=eff_tenant,
            )
            conn.execute("COMMIT")
            return verdict
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


if __name__ == "__main__":
    # ponytail self-check: rule 1 holds and repetition promotes. Throwaway DB — see store.py.
    import tempfile
    from pathlib import Path
    from app.core.config import settings
    from app.db import database

    _tmp = tempfile.TemporaryDirectory()
    settings.DB_PATH = Path(_tmp.name) / "gate_selfcheck.db"
    database.init_db(force=True)

    ns = store.agent_ns("branding")
    assert classify("agent", "Our positioning should always lead with sovereignty.") is None
    assert classify("user", "never frame this as a price war") == "correction"
    assert classify("user", "what tone should we use for the launch?") is None

    assert admit(ns, "agent", "I always recommend a developer-first tone.")["admitted"] is False
    for i in range(3):
        verdict = admit(ns, "user", f"always keep the B200 launch tone developer-first ({i})")
    assert verdict["tier"] == "semantic", verdict
    print("gate.py self-check OK:", verdict["reason"])
