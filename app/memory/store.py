"""
Namespace-scoped memory store (Phase 9, M9.1) — design_doc.md §9.4, §9.10.

This module is the isolation boundary. Everything else in Phase 9 (the promotion
gate, the chat layer, the graph, /triage) reads and writes through it, so the rule
"an agent sees shared ∪ its own private ∪ its own joint, and never another agent's
private memory" is enforced in exactly one place instead of at every call site.

Namespaces are deterministic strings derived from IDs we already hold, so the right
namespace is always reconstructible at query time without a lookup:

    corpus:global           shared grounded layer (L0)
    agent:branding          one agent's private memory (L1)
    triage:branding+pr      one agent *pair's* joint memory (L2), members sorted

Shaped after supermemory's containerTag deliberately: the backend stays SQLite, but
`add(namespace, ...)` / `search(namespaces, ...)` is the same interface an external
memory engine exposes, so adopting one later is a backend swap, not a redesign.

ponytail: keyword scoring reuses the retrieval already written for knowledge_units.
No embeddings — add vectors (or FTS5 first) only when keyword recall measurably fails.
"""

import json
import re
from typing import Any, Dict, List, Optional

from app.core.primitives import new_id
from app.db.backend import DB_ERRORS, conn_dialect, is_postgres, iso_str, safe_json_loads
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback
from app.db.database import _keywords as keywords  # same tokenizer the corpus retrieval uses
from app.db.embeddings import embed_text, format_pgvector, reciprocal_rank_fusion

_MEMORY_COLUMNS = (
    "id, tenant_id, user_id, namespace, tier, content, provenance, confidence, "
    "source_turn_id, metadata_json, hit_count, created_at, last_used_at"
)
_TURN_COLUMNS = "id, tenant_id, thread_id, role, content, recalled_ids, created_at"

CORPUS_NS = "corpus:global"
TIERS = ("episodic", "semantic")
_MAX_SEARCH_CANDIDATES = 500

# design_doc.md §9.4. Strict namespace schema: optional tenant:<id>: prefix + corpus:<name>, agent:<name>, or triage:<a>+<b>
_NAMESPACE_RE = re.compile(
    r"^(?:tenant:[a-zA-Z0-9_-]+:)?(?:corpus:[a-zA-Z0-9_-]+|agent:[a-zA-Z0-9_-]+|triage:[a-zA-Z0-9_-]+(?:\+[a-zA-Z0-9_-]+)+)$"
)
_TENANT_PREFIX_RE = re.compile(r"^tenant:([a-zA-Z0-9_-]+):(.*)$")


def _strip_tenant_prefix(namespace: str) -> tuple[Optional[str], str]:
    m = _TENANT_PREFIX_RE.match(namespace or "")
    if m:
        return m.group(1), m.group(2)
    return None, namespace


def ns_tenant(namespace: str) -> Optional[str]:
    """Return the tenant id encoded in a `tenant:<id>:...` namespace, or None."""
    tid, _ = _strip_tenant_prefix(namespace)
    return tid


def _resolve_tenant(namespace: Optional[str] = None, tenant_id: Optional[str] = None) -> str:
    """Resolve effective tenant_id and reject cross-tenant or unprefixed private namespace mismatches."""
    from app.core.auth import DEFAULT_TENANT_ID, get_current_tenant_id

    eff = tenant_id or get_current_tenant_id() or DEFAULT_TENANT_ID
    if namespace:
        ns_tid, bare = _strip_tenant_prefix(namespace)
        if ns_tid is not None and ns_tid != eff:
            raise ValueError(f"cross-tenant namespace mismatch: {namespace!r} for tenant {eff!r}")
        if ns_tid is None and eff != DEFAULT_TENANT_ID and not bare.startswith("corpus:"):
            raise ValueError(f"unprefixed private namespace {namespace!r} is forbidden for tenant {eff!r}")
    return eff


# --- Namespace algebra -------------------------------------------------------------

def agent_ns(agent_type: str, tenant_id: Optional[str] = None) -> str:
    from app.core.auth import DEFAULT_TENANT_ID, get_current_tenant_id

    if not agent_type or not re.match(r"^[a-zA-Z0-9_-]+$", agent_type):
        raise ValueError(f"invalid agent_type: {agent_type!r}")
    tid = tenant_id if tenant_id is not None else get_current_tenant_id()
    if tid and tid != DEFAULT_TENANT_ID:
        if not re.match(r"^[a-zA-Z0-9_-]+$", tid):
            raise ValueError(f"invalid tenant_id: {tid!r}")
        return f"tenant:{tid}:agent:{agent_type}"
    return f"agent:{agent_type}"


def scoped_agent_ns(tenant_id: str, agent_type: str) -> str:
    """Always return canonical `tenant:<id>:agent:<name>` namespace string."""
    if not tenant_id or not re.match(r"^[a-zA-Z0-9_-]+$", tenant_id):
        raise ValueError(f"invalid tenant_id: {tenant_id!r}")
    if not agent_type or not re.match(r"^[a-zA-Z0-9_-]+$", agent_type):
        raise ValueError(f"invalid agent_type: {agent_type!r}")
    return f"tenant:{tenant_id}:agent:{agent_type}"


def triage_ns(a: str, b: str, tenant_id: Optional[str] = None) -> str:
    """Members are sorted so the pair tag is stable whichever order they were named."""
    from app.core.auth import DEFAULT_TENANT_ID, get_current_tenant_id

    if not a or not b or not re.match(r"^[a-zA-Z0-9_-]+$", a) or not re.match(r"^[a-zA-Z0-9_-]+$", b):
        raise ValueError(f"invalid agent names in triage_ns: {a!r}, {b!r}")
    if a == b:
        raise ValueError(f"triage requires two distinct agents, got {a!r} and {b!r}")
    pair = "triage:" + "+".join(sorted([a, b]))
    tid = tenant_id if tenant_id is not None else get_current_tenant_id()
    if tid and tid != DEFAULT_TENANT_ID:
        if not re.match(r"^[a-zA-Z0-9_-]+$", tid):
            raise ValueError(f"invalid tenant_id: {tid!r}")
        return f"tenant:{tid}:{pair}"
    return pair


def ns_members(namespace: str) -> set:
    """Which agents own this namespace. Empty for the shared corpus."""
    if not namespace or not isinstance(namespace, str):
        return set()
    _, bare = _strip_tenant_prefix(namespace)
    if bare.startswith("agent:"):
        member = bare[len("agent:"):]
        return {member} if member else set()
    if bare.startswith("triage:"):
        return {m for m in bare[len("triage:"):].split("+") if m}
    return set()


def validate_ns(namespace: str) -> str:
    if not namespace or not isinstance(namespace, str) or not _NAMESPACE_RE.match(namespace):
        raise ValueError(f"invalid namespace: {namespace!r}")
    return namespace


def readable_namespaces(agent_type: str, tenant_id: Optional[str] = None) -> List[str]:
    """The scope one agent may read: shared ∪ own private ∪ own joint (strictly tenant-scoped).

    Joint namespaces are matched by *exact membership*, never by substring. A
    `LIKE '%pr%'` would hand the PR agent `triage:product_marketing+social`, which is
    precisely the leak /triage exists to prevent.
    """
    if not agent_type or not re.match(r"^[a-zA-Z0-9_-]+$", agent_type):
        raise ValueError(f"invalid agent_type: {agent_type!r}")
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    own = agent_ns(agent_type, tenant_id=eff_tenant)
    validate_ns(own)
    triage_like = f"tenant:{eff_tenant}:triage:%" if eff_tenant != "default" else "triage:%"
    init_db()
    conn = get_connection()
    try:
        mem_rows = conn.execute(
            "SELECT DISTINCT namespace FROM memories WHERE tenant_id = ? AND namespace LIKE ?",
            (eff_tenant, triage_like),
        ).fetchall()
        edge_rows = conn.execute(
            "SELECT DISTINCT namespace FROM edges WHERE tenant_id = ? AND namespace LIKE ?",
            (eff_tenant, triage_like),
        ).fetchall()
        thread_rows = conn.execute(
            "SELECT DISTINCT namespace FROM threads WHERE tenant_id = ? AND namespace LIKE ?",
            (eff_tenant, triage_like),
        ).fetchall()
        all_triage = (
            {r["namespace"] for r in mem_rows}
            | {r["namespace"] for r in edge_rows}
            | {r["namespace"] for r in thread_rows}
        )
    finally:
        conn.close()
    joint = [ns for ns in all_triage if agent_type in ns_members(ns)]
    return [CORPUS_NS, own] + sorted(joint)


# --- Memories ----------------------------------------------------------------------

def _encode_metadata(metadata: Optional[Dict[str, Any]]) -> str:
    from app.services.llm_service import redact_credentials

    if not metadata:
        return "{}"
    cleaned: Dict[str, Any] = {}
    for k, v in metadata.items():
        if v is None:
            continue
        cleaned[str(k)] = redact_credentials(v) if isinstance(v, str) else v
    return json.dumps(cleaned, sort_keys=True)


def _decode_memory_row(row) -> Dict[str, Any]:
    out = dict(row)
    out["created_at"] = iso_str(out.get("created_at"))
    out["last_used_at"] = iso_str(out.get("last_used_at"))
    raw = out.get("metadata_json")
    parsed = safe_json_loads(raw, {})
    out["metadata"] = parsed if isinstance(parsed, dict) else {}
    out["metadata_json"] = json.dumps(out["metadata"], sort_keys=True)
    return out


def _add_memory_conn(
    conn,
    namespace: str,
    content: str,
    *,
    tier: str = "episodic",
    provenance: str = "",
    confidence: str = "medium",
    source_turn_id: Optional[str] = None,
    eff_tenant: str = "default",
    user_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    from app.services.llm_service import redact_credentials

    validate_ns(namespace)
    if tier not in TIERS:
        raise ValueError(f"invalid tier: {tier!r}")
    if not content or not isinstance(content, str) or not content.strip():
        raise ValueError("memory content must be non-empty text")
    mem_id = new_id()
    safe_content = redact_credentials(content.strip())
    enc_meta = _encode_metadata(metadata)
    if conn_dialect(conn) == "postgres":
        vec = embed_text(safe_content, task_type="RETRIEVAL_DOCUMENT")
        vec_lit = format_pgvector(vec) if vec is not None else None
        conn.execute(
            """
            INSERT INTO memories
                (id, tenant_id, user_id, namespace, tier, content, provenance, confidence, source_turn_id, metadata_json, embedding)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?::vector)
            """,
            (
                mem_id,
                eff_tenant,
                user_id,
                namespace,
                tier,
                safe_content,
                provenance,
                confidence,
                source_turn_id,
                enc_meta,
                vec_lit,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO memories
                (id, tenant_id, user_id, namespace, tier, content, provenance, confidence, source_turn_id, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mem_id,
                eff_tenant,
                user_id,
                namespace,
                tier,
                safe_content,
                provenance,
                confidence,
                source_turn_id,
                enc_meta,
            ),
        )
    return mem_id


@retry_on_locked()
def add_memory(
    namespace: str,
    content: str,
    tier: str = "episodic",
    provenance: str = "",
    confidence: str = "medium",
    source_turn_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    from app.core.auth import get_current_actor

    validate_ns(namespace)
    eff_tenant = _resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    if user_id is None:
        _, user_id = get_current_actor()
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        mem_id = _add_memory_conn(
            conn,
            namespace,
            content,
            tier=tier,
            provenance=provenance,
            confidence=confidence,
            source_turn_id=source_turn_id,
            eff_tenant=eff_tenant,
            user_id=user_id,
            metadata=metadata,
        )
        conn.execute("COMMIT")
        return mem_id
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def add_standing_rule(
    agent_type: str,
    rule_text: str,
    *,
    persona_id: Optional[str] = None,
    content_type: Optional[str] = None,
    role: str = "user",
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
    source_turn_id: Optional[str] = None,
    conn=None,
) -> str:
    """Persist a user-authored persona/format standing voice rule in `agent:<agent_type>`."""
    if role != "user":
        raise ValueError("standing voice rules require role == 'user'")
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    namespace = agent_ns(agent_type, tenant_id=eff_tenant)
    metadata: Dict[str, Any] = {"kind": "standing_rule"}
    if persona_id:
        metadata["persona_id"] = persona_id.strip().lower()
    if content_type:
        metadata["content_type"] = content_type.strip().lower()
    if conn is not None:
        return _add_memory_conn(
            conn,
            namespace,
            rule_text,
            tier="semantic",
            provenance="user:standing_rule",
            confidence="high",
            source_turn_id=source_turn_id,
            eff_tenant=eff_tenant,
            user_id=user_id,
            metadata=metadata,
        )
    return add_memory(
        namespace,
        rule_text,
        tier="semantic",
        provenance="user:standing_rule",
        confidence="high",
        source_turn_id=source_turn_id,
        tenant_id=tenant_id,
        user_id=user_id,
        metadata=metadata,
    )


def recall_persona_rules(
    agent_type: str,
    *,
    persona_id: Optional[str] = None,
    content_type: Optional[str] = None,
    tenant_id: Optional[str] = None,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Return user standing voice rules matching persona/format in `agent:<agent_type>`."""
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    namespace = agent_ns(agent_type, tenant_id=eff_tenant)
    validate_ns(namespace)
    norm_persona = persona_id.strip().lower() if persona_id else None
    norm_type = content_type.strip().lower() if content_type else None
    init_db()
    conn = get_connection()
    try:
        rows = [
            _decode_memory_row(r)
            for r in conn.execute(
                f"SELECT {_MEMORY_COLUMNS} FROM memories WHERE tenant_id = ? AND namespace = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (eff_tenant, namespace, _MAX_SEARCH_CANDIDATES),
            ).fetchall()
        ]
    finally:
        conn.close()

    matched = []
    for r in rows:
        meta = r.get("metadata", {})
        is_standing = meta.get("kind") == "standing_rule" or r.get("provenance") == "user:standing_rule"
        if not is_standing:
            continue
        r_persona = meta.get("persona_id")
        r_type = meta.get("content_type")
        if r_persona and norm_persona and r_persona != norm_persona:
            continue
        if r_persona and not norm_persona:
            continue
        if r_type and norm_type and r_type != norm_type:
            continue
        specificity = (2 if (r_persona and r_persona == norm_persona) else 0) + (
            1 if (r_type and r_type == norm_type) else 0
        )
        matched.append((specificity, r))
    matched.sort(key=lambda pair: pair[0], reverse=True)
    return [r for _, r in matched[:limit]]


@retry_on_locked()
def search_memories(
    namespaces: List[str],
    query: str = "",
    limit: int = 5,
    tenant_id: Optional[str] = None,
    persona_id: Optional[str] = None,
    content_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Recall within an explicit namespace list — callers pass readable_namespaces().

    Semantic memories outrank episodic ones at equal keyword score: a distilled
    preference is worth more at recall time than the raw turn it came from.
    """
    if not namespaces:
        return []
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    for ns in namespaces:
        validate_ns(ns)
        _resolve_tenant(namespace=ns, tenant_id=eff_tenant)
    init_db()
    terms = keywords(query) if query else []
    norm_persona = persona_id.strip().lower() if persona_id else None
    norm_type = content_type.strip().lower() if content_type else None
    placeholders = ",".join("?" * len(namespaces))
    conn = get_connection()
    conn.isolation_level = None
    try:
        if terms:
            candidates = [
                _decode_memory_row(r)
                for r in conn.execute(
                    f"""SELECT {_MEMORY_COLUMNS} FROM memories WHERE tenant_id = ? AND namespace IN ({placeholders})
                        ORDER BY created_at DESC LIMIT ?""",
                    (eff_tenant, *namespaces, _MAX_SEARCH_CANDIDATES),
                ).fetchall()
            ]
            term_patterns = [re.compile(rf"\b{re.escape(t)}\b", re.I) for t in terms]
            scored = []
            for r in candidates:
                blob = r["content"]
                hits = sum(1 for pat in term_patterns if pat.search(blob))
                meta = r.get("metadata", {})
                persona_hit = bool(norm_persona and meta.get("persona_id") == norm_persona)
                format_hit = bool(norm_type and meta.get("content_type") == norm_type)
                if hits > 0 or persona_hit or format_hit:
                    meta_boost = (2 if persona_hit else 0) + (1 if format_hit else 0)
                    scored.append(((hits + meta_boost, r["tier"] == "semantic"), r))
            scored.sort(key=lambda item: item[0], reverse=True)
            lex_rows = [r for _, r in scored]

            if conn_dialect(conn) == "postgres" and is_postgres():
                vec_rows: List[Dict[str, Any]] = []
                q_vec = embed_text(query, task_type="RETRIEVAL_QUERY")
                if q_vec is not None:
                    vec_lit = format_pgvector(q_vec)
                    try:
                        vec_rows = [
                            _decode_memory_row(r)
                            for r in conn.execute(
                                f"""SELECT {_MEMORY_COLUMNS} FROM memories
                                    WHERE tenant_id = ? AND namespace IN ({placeholders})
                                      AND embedding IS NOT NULL
                                    ORDER BY embedding <=> ?::vector ASC LIMIT ?""",
                                (eff_tenant, *namespaces, vec_lit, max(limit * 3, 15)),
                            ).fetchall()
                        ]
                    except DB_ERRORS:
                        safe_rollback(conn)
                        vec_rows = []
                if vec_rows:
                    by_id = {r["id"]: r for r in lex_rows}
                    for r in vec_rows:
                        by_id.setdefault(r["id"], r)
                    fused = reciprocal_rank_fusion(
                        [r["id"] for r in lex_rows],
                        [r["id"] for r in vec_rows],
                        k=60,
                    )
                    rows = [by_id[rid] for rid in fused[:limit]]
                else:
                    rows = lex_rows[:limit]
            else:
                rows = lex_rows[:limit]
        else:
            rows = [
                _decode_memory_row(r)
                for r in conn.execute(
                    f"""SELECT {_MEMORY_COLUMNS} FROM memories WHERE tenant_id = ? AND namespace IN ({placeholders})
                        ORDER BY created_at DESC LIMIT ?""",
                    (eff_tenant, *namespaces, limit),
                ).fetchall()
            ]

        # Only genuine keyword matches count as usage signals; empty/stopword queries must not
        # inflate hit_count or trigger episodic -> semantic promotions.
        if rows and terms:
            row_ids = [r["id"] for r in rows]
            id_placeholders = ",".join("?" * len(row_ids))
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    "UPDATE memories SET hit_count = hit_count + 1, last_used_at = CURRENT_TIMESTAMP "
                    "WHERE id = ? AND tenant_id = ?",
                    [(rid, eff_tenant) for rid in row_ids],
                )
                # Automatic promotion heuristic: episodic -> semantic when hit_count >= 3
                # Strictly scoped to recalled rows in authorized tenant & namespaces
                conn.execute(
                    f"UPDATE memories SET tier = 'semantic' WHERE tenant_id = ? AND tier = 'episodic' "
                    f"AND hit_count >= 3 AND id IN ({id_placeholders})",
                    (eff_tenant, *row_ids),
                )
                conn.execute("COMMIT")
            except BaseException:
                safe_rollback(conn)
                raise
            for r in rows:
                r["hit_count"] = r.get("hit_count", 0) + 1
                if r.get("tier") == "episodic" and r["hit_count"] >= 3:
                    r["tier"] = "semantic"
        return rows
    finally:
        conn.close()


def get_memories(
    memory_ids: List[str],
    namespaces: List[str],
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Fetch memories by id, **still restricted to `namespaces` and `tenant_id`**.

    The graph layer reaches memories by traversal rather than by keyword, so it hands
    back ids. Re-applying the namespace + tenant filter here means the isolation rule is enforced
    on the way out too, and a bug in traversal scoping cannot turn into a leak.
    """
    if not memory_ids or not namespaces:
        return []
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    for ns in namespaces:
        validate_ns(ns)
        _resolve_tenant(namespace=ns, tenant_id=eff_tenant)
    init_db()
    conn = get_connection()
    try:
        rows = conn.execute(
            f"""SELECT {_MEMORY_COLUMNS} FROM memories
                WHERE tenant_id = ?
                  AND id IN ({','.join('?' * len(memory_ids))})
                  AND namespace IN ({','.join('?' * len(namespaces))})""",
            (eff_tenant, *memory_ids, *namespaces),
        ).fetchall()
    finally:
        conn.close()
    by_id = {r["id"]: _decode_memory_row(r) for r in rows}
    return [by_id[m] for m in memory_ids if m in by_id]  # caller's order = relevance order


@retry_on_locked()
def promote_memory(
    memory_id: str,
    tier: str = "semantic",
    tenant_id: Optional[str] = None,
) -> None:
    """Move a memory up a tier. Repetition is the only thing that triggers this (M9.2)."""
    if tier not in TIERS:
        raise ValueError(f"invalid tier: {tier!r}")
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE memories SET tier = ? WHERE id = ? AND tenant_id = ?",
            (tier, memory_id, eff_tenant),
        )
        conn.execute("COMMIT")
    except Exception:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def list_memories(
    namespace: str,
    limit: int = 100,
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Everything in one namespace, newest first. For the UI's memory inspector."""
    validate_ns(namespace)
    eff_tenant = _resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    init_db()
    conn = get_connection()
    try:
        return [
            _decode_memory_row(r)
            for r in conn.execute(
                f"SELECT {_MEMORY_COLUMNS} FROM memories WHERE tenant_id = ? AND namespace = ? ORDER BY created_at DESC LIMIT ?",
                (eff_tenant, namespace, limit),
            ).fetchall()
        ]
    finally:
        conn.close()


# --- Threads & turns ---------------------------------------------------------------

def create_thread_conn(
    conn,
    thread_id: str,
    namespace: str,
    title: str,
    eff_tenant: str,
    user_id: Optional[str] = None,
) -> str:
    """Insert a thread row inside the caller's open write transaction."""
    from app.services.llm_service import redact_credentials

    validate_ns(namespace)
    safe_title = redact_credentials(title)[:120]
    conn.execute(
        "INSERT INTO threads (id, tenant_id, user_id, namespace, title) VALUES (?, ?, ?, ?, ?)",
        (thread_id, eff_tenant, user_id, namespace, safe_title),
    )
    return thread_id


@retry_on_locked()
def create_thread(
    namespace: str,
    title: str = "",
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> str:
    from app.core.auth import get_current_actor

    validate_ns(namespace)
    eff_tenant = _resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    if user_id is None:
        _, user_id = get_current_actor()
    init_db()
    thread_id = new_id()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        create_thread_conn(conn, thread_id, namespace, title, eff_tenant, user_id=user_id)
        conn.execute("COMMIT")
    except BaseException:
        safe_rollback(conn)
        raise
    finally:
        conn.close()
    return thread_id


def get_thread(thread_id: str, tenant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    init_db()
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM threads WHERE id = ? AND tenant_id = ?",
            (thread_id, eff_tenant),
        ).fetchone()
        if not row:
            return None
        out = dict(row)
        out["created_at"] = iso_str(out.get("created_at"))
        return out
    finally:
        conn.close()


def list_threads(
    namespace: str,
    limit: int = 50,
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    validate_ns(namespace)
    eff_tenant = _resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    init_db()
    conn = get_connection()
    try:
        out_rows = []
        for r in conn.execute(
            "SELECT * FROM threads WHERE tenant_id = ? AND namespace = ? ORDER BY created_at DESC LIMIT ?",
            (eff_tenant, namespace, limit),
        ).fetchall():
            d = dict(r)
            d["created_at"] = iso_str(d.get("created_at"))
            out_rows.append(d)
        return out_rows
    finally:
        conn.close()


def add_turn_conn(
    conn,
    thread_id: str,
    role: str,
    content: str,
    recalled_ids: Optional[List[str]] = None,
    eff_tenant: str = "default",
) -> str:
    """Insert a turn row inside the caller's open write transaction."""
    from app.services.llm_service import redact_credentials

    turn_id = new_id()
    owner = conn.execute(
        "SELECT tenant_id FROM threads WHERE id = ?",
        (thread_id,),
    ).fetchone()
    if owner is not None and owner["tenant_id"] != eff_tenant:
        raise ValueError(f"unknown thread: {thread_id!r}")
    conn.execute(
        "INSERT INTO turns (id, tenant_id, thread_id, role, content, recalled_ids) VALUES (?, ?, ?, ?, ?, ?)",
        (turn_id, eff_tenant, thread_id, role, redact_credentials(content), json.dumps(recalled_ids or [])),
    )
    return turn_id


@retry_on_locked()
def add_turn(
    thread_id: str,
    role: str,
    content: str,
    recalled_ids: Optional[List[str]] = None,
    tenant_id: Optional[str] = None,
) -> str:
    """`recalled_ids` is what made this turn's context — the audit trail behind visible recall."""
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        turn_id = add_turn_conn(conn, thread_id, role, content, recalled_ids=recalled_ids, eff_tenant=eff_tenant)
        conn.execute("COMMIT")
        return turn_id
    except BaseException:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def get_turns(
    thread_id: str,
    limit: Optional[int] = None,
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Chronological — this is the conversation history fed back to the LLM."""
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    init_db()
    conn = get_connection()
    try:
        order_col = "seq" if conn_dialect(conn) == "postgres" else "rowid"
        if limit is not None:
            total_turns = conn.execute(
                "SELECT COUNT(*) AS c FROM turns WHERE thread_id = ? AND tenant_id = ?",
                (thread_id, eff_tenant),
            ).fetchone()["c"]
            offset = max(0, total_turns - limit)
            rows = conn.execute(
                f"SELECT {_TURN_COLUMNS} FROM turns WHERE thread_id = ? AND tenant_id = ? "
                f"ORDER BY created_at ASC, {order_col} ASC LIMIT ? OFFSET ?",
                (thread_id, eff_tenant, limit, offset),
            ).fetchall()
            start_num = offset + 1
        else:
            rows = conn.execute(
                f"SELECT {_TURN_COLUMNS} FROM turns WHERE thread_id = ? AND tenant_id = ? "
                f"ORDER BY created_at ASC, {order_col} ASC",
                (thread_id, eff_tenant),
            ).fetchall()
            start_num = 1
    finally:
        conn.close()
    out = []
    for idx, r in enumerate(rows):
        turn = dict(r)
        turn["created_at"] = iso_str(turn.get("created_at"))
        turn["turn_number"] = start_num + idx
        parsed = safe_json_loads(turn.get("recalled_ids"), [])
        turn["recalled_ids"] = parsed if isinstance(parsed, list) else []
        out.append(turn)
    return out


if __name__ == "__main__":
    # ponytail self-check: the isolation rule holds, including the pr ⊂ product_marketing trap.
    # Runs against a throwaway DB — memories are user-facing, so a self-check must not seed
    # the real one. Full coverage lives in tests/test_memory_store.py.
    import tempfile
    from pathlib import Path
    from app.core.config import settings
    from app.db import database

    _tmp = tempfile.TemporaryDirectory()
    settings.DB_PATH = Path(_tmp.name) / "selfcheck.db"
    database.init_db(force=True)

    assert triage_ns("pr", "branding") == triage_ns("branding", "pr") == "triage:branding+pr"
    add_memory(triage_ns("product_marketing", "social"), "joint note")
    assert "triage:product_marketing+social" not in readable_namespaces("pr")
    assert "triage:product_marketing+social" in readable_namespaces("social")
    assert readable_namespaces("branding")[:2] == [CORPUS_NS, "agent:branding"]

    add_memory(agent_ns("branding"), "CMO rejected price-war framing for Nebius", tier="semantic")
    assert not search_memories(readable_namespaces("pr"), "price-war Nebius")
    assert search_memories(readable_namespaces("branding"), "price-war Nebius")
    print("store.py self-check OK")
