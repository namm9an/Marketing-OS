"""
Scoped knowledge graph (Phase 9, M9.4) — design_doc.md §9.6.

The graph is a **retrieval** structure, not an admission policy. It raises recall on
what already passed the promotion gate; it never lowers the bar for getting in. It buys
two things:

1. **Multi-hop retention.** Branding remembers "never price-war against Nebius" and,
   separately, "developer-first tone on H100 posts". Keyword search treats those as
   unrelated. The corpus knows `Nebius --offers--> H100`, so a question about Nebius
   now reaches the H100 note two hops out.
2. **Auditable recall.** A traversal path is evidence you can read — `Nebius > H100 >
   RunPod` — which a similarity score is not. For a CMO-facing product that has to
   defend where a recommendation came from, that is a governance property.

**Scoping.** Edges carry a namespace exactly like memories, and traversal filters on it
at *every hop*, not just the seed. An agent walks shared ∪ its own private ∪ its own
joint. Another agent's anchor edges are invisible in both directions, so the "walk from
your memory into a shared fact, never from a shared fact into someone else's memory"
rule falls out of the namespace filter rather than needing separate enforcement.

**Corpus extraction is deterministic** — organisation comes from the `organization`
column (authoritative, not inferred) and SKUs from a fixed taxonomy. No LLM. A
fabricated edge is worse than a missing one, because a graph path *looks* like
evidence. LLM extraction stays permitted only for L1 memory nodes, which are gated.

ponytail: SQLite recursive CTEs, no Neo4j. 94 corpus facts, 13 organisations, hundreds
of memories — a graph database here would be pure ceremony.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional

from app.core.primitives import new_id
from app.db.backend import conn_dialect
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback
from app.memory.store import CORPUS_NS, validate_ns

log = logging.getLogger(__name__)

# The tracked taxonomy. Aliases map to the canonical entity name so "Yotta" and
# "Yotta Data Services" are one node.
_ORG_ALIASES = {
    "yotta": "Yotta Data Services", "neysa": "Neysa AI",
    "coreweave": "CoreWeave", "nebius": "Nebius", "lambda labs": "Lambda Labs",
    "runpod": "RunPod", "together ai": "Together AI", "crusoe": "Crusoe Cloud",
    "vast data": "VAST Data", "voltage park": "Voltage Park",
    "hyperstack": "Hyperstack", "foundry": "Foundry",
}
_SKUS = (
    "GB300", "GB200", "GH200", "B200", "H200", "H100", "A100",
    "L40S", "L40", "L4", "HGX", "RTX 4090",
)
def _compile_sku_pattern(sku: str) -> re.Pattern[str]:
    escaped = re.escape(sku).replace("\\ ", "\\s*")
    return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.I)


_SKU_PATTERNS = {sku: _compile_sku_pattern(sku) for sku in _SKUS}
_RATE_TOKEN_RE = re.compile(
    r"([$₹€£]\s*\d+(?:\.\d+)?(?:\s*/\s*[a-zA-Z]+)?|\b\d+(?:\.\d+)?\s*/\s*(?:hr|hour|mo|month|yr|year)\b)",
    re.I,
)

# A pricing row says a rival *lists a price*; anything else says they merely offer it.
# Both are read straight off knowledge_class — nothing is inferred.
_REL_FOR_CLASS = {"pricing": "prices"}
_DEFAULT_REL = "offers"

MEMORY_PREFIX = "mem:"
ANCHOR_REL = "anchored_to"


# --- Deterministic entity extraction ------------------------------------------------

def extract_entities(text: str) -> List[str]:
    """Canonical entity names mentioned in free text, in a stable order.

    ponytail: plain alias matching. It will occasionally over-match ("Azure AI Foundry"
    reads as Foundry), and that is an acceptable cost here — a stray anchor only nudges
    recall ordering *inside the agent's own scope*. It can never fabricate a citation,
    because citations come from DB rows, never from the graph.
    """
    low = (text or "").lower()
    found = [canon for alias, canon in _ORG_ALIASES.items() if alias in low]
    found += [sku for sku in _SKUS if _SKU_PATTERNS[sku].search(text or "")]
    return sorted(set(found), key=found.index)


def _extract_sku_rates(content: str, sku: str, all_skus: List[str]) -> List[str]:
    """Extract rates unambiguously associated with `sku` without cross-attributing sibling SKUs."""
    if len(all_skus) <= 1:
        rate_part = content.split(":", 1)[1] if ":" in content else content
        rates = _RATE_TOKEN_RE.findall(rate_part)
        return [r.strip() for r in rates if r.strip() and any(c.isdigit() for c in r)]

    segments = [seg.strip() for seg in re.split(r"[;\n|]+", content or "") if seg.strip()]
    refined: List[str] = []
    for seg in segments:
        seg_skus = [s for s in all_skus if _SKU_PATTERNS[s].search(seg)]
        if len(seg_skus) > 1 and "," in seg:
            refined.extend(part.strip() for part in seg.split(",") if part.strip())
        else:
            refined.append(seg)

    rates_out: List[str] = []
    for seg in refined:
        seg_skus = [s for s in all_skus if _SKU_PATTERNS[s].search(seg)]
        if seg_skus == [sku]:
            for r in _RATE_TOKEN_RE.findall(seg):
                clean = r.strip()
                if clean and clean not in rates_out and any(c.isdigit() for c in clean):
                    rates_out.append(clean)
    return rates_out


def _add_edge(
    conn,
    src: str,
    rel: str,
    dst: str,
    namespace: str,
    provenance: str = "",
    tenant_id: str = "global",
) -> None:
    if conn_dialect(conn) == "postgres":
        conn.execute(
            "INSERT INTO edges (id, tenant_id, src, rel, dst, namespace, provenance) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (tenant_id, src, rel, dst, namespace) DO NOTHING",
            (new_id(), tenant_id, src, rel, dst, namespace, provenance),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO edges (id, tenant_id, src, rel, dst, namespace, provenance) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (new_id(), tenant_id, src, rel, dst, namespace, provenance),
        )


def replace_corpus_edges(conn) -> int:
    """Rebuild source-derived edges inside the caller's write transaction."""
    grounded_filter = (
        "is_grounded = TRUE"
        if conn_dialect(conn) == "postgres"
        else "is_grounded_source(enriched_by, source_url)"
    )
    facts = conn.execute(
        f"SELECT id, organization, knowledge_class, content FROM knowledge_units "
        f"WHERE tenant_id = 'global' AND {grounded_filter} "
        "ORDER BY created_at DESC LIMIT 10000"
    ).fetchall()
    conn.execute("DELETE FROM edges WHERE namespace = ? AND tenant_id = 'global'", (CORPUS_NS,))

    aggregated_prices: Dict[tuple, Dict[str, Any]] = {}
    aggregated_other: Dict[tuple, List[str]] = {}

    for fact in facts:
        org = (fact["organization"] or "").strip()
        if not org:
            continue
        k_class = fact["knowledge_class"]
        rel = _REL_FOR_CLASS.get(k_class, _DEFAULT_REL)
        content = fact["content"]
        fact_id = fact["id"]
        skus = [e for e in extract_entities(content) if e in _SKUS]
        for sku in skus:
            key = (org, rel, sku)
            if k_class == "pricing":
                clean_rates = _extract_sku_rates(content, sku, skus)
                currency = "$" if "$" in content else ("₹" if ("₹" in content or "inr" in content.lower()) else "USD")
                unit = "/hr" if "/hr" in content.lower() else "on-demand"
                entry = aggregated_prices.get(key)
                if entry is None:
                    aggregated_prices[key] = {
                        "knowledge_unit_id": fact_id,
                        "source_fact_id": fact_id,
                        "source_fact_ids": [fact_id],
                        "fact_count": 1,
                        "rates": list(clean_rates[:8]),
                        "currency": currency,
                        "unit": unit,
                    }
                else:
                    if fact_id not in entry["source_fact_ids"]:
                        entry["source_fact_ids"].append(fact_id)
                        entry["fact_count"] = len(entry["source_fact_ids"])
                    for r in clean_rates:
                        if r not in entry["rates"] and len(entry["rates"]) < 8:
                            entry["rates"].append(r)
            else:
                token = f"knowledge_unit:{fact_id}"
                bucket = aggregated_other.setdefault(key, [])
                if token not in bucket:
                    bucket.append(token)

    for (org, rel, sku), entry in aggregated_prices.items():
        rates = entry["rates"]
        meta = {
            "knowledge_unit_id": entry["knowledge_unit_id"],
            "source_fact_id": entry["source_fact_id"],
            "source_fact_ids": entry["source_fact_ids"],
            "fact_count": entry["fact_count"],
            "amount": rates[0] if rates else None,
            "rates": rates,
            "currency": entry["currency"],
            "unit": entry["unit"],
        }
        _add_edge(conn, org, rel, sku, CORPUS_NS, provenance=json.dumps(meta), tenant_id="global")

    for (org, rel, sku), tokens in aggregated_other.items():
        _add_edge(conn, org, rel, sku, CORPUS_NS, provenance=",".join(tokens), tenant_id="global")

    total = conn.execute(
        "SELECT COUNT(*) AS n FROM edges WHERE namespace = ? AND tenant_id = 'global'", (CORPUS_NS,)
    ).fetchone()["n"]
    log.info(f"[Graph] corpus graph holds {total} edges over {len(facts)} sourced facts")
    return total


@retry_on_locked()
def rebuild_corpus_graph() -> int:
    """Replace the shared graph while preserving private memory anchors."""
    init_db()
    conn = get_connection()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            return replace_corpus_edges(conn)
    finally:
        conn.close()


def anchor_memory_conn(
    conn,
    memory_id: str,
    namespace: str,
    content: str,
    eff_tenant: str,
) -> List[str]:
    """Insert memory -> entity anchor edges inside the caller's active write transaction."""
    entities = extract_entities(content)
    if not entities:
        return []
    for entity in entities:
        _add_edge(
            conn,
            f"{MEMORY_PREFIX}{memory_id}",
            ANCHOR_REL,
            entity,
            namespace,
            provenance=f"memory:{memory_id}",
            tenant_id=eff_tenant,
        )
    return entities


@retry_on_locked()
def anchor_memory(
    memory_id: str,
    namespace: str,
    content: str,
    tenant_id: Optional[str] = None,
) -> List[str]:
    """Link a memory to the entities it names, inside its own namespace & tenant.

    Direction is memory -> entity. The edge lives in the memory's namespace and tenant_id,
    so no other agent or tenant can traverse it from either end.
    """
    from app.memory.store import _resolve_tenant

    validate_ns(namespace)
    eff_tenant = _resolve_tenant(namespace=namespace, tenant_id=tenant_id)
    if not extract_entities(content):
        return []
    init_db()
    conn = get_connection()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            entities = anchor_memory_conn(conn, memory_id, namespace, content, eff_tenant)
            conn.execute("COMMIT")
            return entities
        except BaseException:
            safe_rollback(conn)
            raise
    finally:
        conn.close()


# --- Scoped traversal ---------------------------------------------------------------

# Undirected walk (Nebius -> H100 -> RunPod needs to traverse the second edge backwards),
# depth-bounded, and `instr(w.path, s.b) = 0` stops it revisiting a node already on the
# path — which both kills cycles and keeps the path readable as evidence.
_TRAVERSE_SQL = """
WITH RECURSIVE
  scoped(a, rel, b) AS (
      SELECT src, rel, dst FROM edges WHERE namespace IN ({ns}) AND tenant_id IN ('global', ?)
      UNION ALL
      SELECT dst, rel, src FROM edges WHERE namespace IN ({ns}) AND tenant_id IN ('global', ?)
  ),
  walk(node, depth, path) AS (
      SELECT value, 0, value FROM json_each(?)
      UNION ALL
      SELECT s.b, w.depth + 1, w.path || ' > ' || s.b
      FROM walk w JOIN scoped s ON s.a = w.node
      WHERE w.depth < ? AND instr(' > ' || w.path || ' > ', ' > ' || s.b || ' > ') = 0
  )
SELECT node, MIN(depth) AS depth, path FROM walk WHERE depth > 0 GROUP BY node
"""


_TRAVERSE_SQL_PG = """
WITH RECURSIVE
  scoped(a, rel, b) AS (
      SELECT src, rel, dst FROM edges WHERE namespace = ANY(?::text[]) AND tenant_id IN ('global', ?)
      UNION ALL
      SELECT dst, rel, src FROM edges WHERE namespace = ANY(?::text[]) AND tenant_id IN ('global', ?)
  ),
  walk(node, depth, path, path_arr) AS (
      SELECT u.seed, 0, u.seed, ARRAY[u.seed]::text[]
      FROM unnest(?::text[]) AS u(seed)
      UNION ALL
      SELECT s.b, w.depth + 1, w.path || ' > ' || s.b, w.path_arr || s.b
      FROM walk w JOIN scoped s ON s.a = w.node
      WHERE w.depth < ? AND NOT (s.b = ANY(w.path_arr))
  )
SELECT DISTINCT ON (node) node, depth, path
FROM walk
WHERE depth > 0
ORDER BY node, depth ASC, path ASC
"""


def traverse(
    namespaces: List[str],
    seeds: List[str],
    depth: int = 2,
    tenant_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Nodes reachable from `seeds` within `depth` hops, restricted to `namespaces` and `tenant_id`.

    Each result carries the path that reached it — that path is the auditable evidence.
    """
    from app.memory.store import _resolve_tenant

    if not namespaces or not seeds:
        return []
    eff_tenant = _resolve_tenant(tenant_id=tenant_id)
    for ns in namespaces:
        validate_ns(ns)
        _resolve_tenant(namespace=ns, tenant_id=eff_tenant)
    init_db()
    conn = get_connection()
    try:
        if conn_dialect(conn) == "postgres":
            rows = conn.execute(
                _TRAVERSE_SQL_PG,
                (list(namespaces), eff_tenant, list(namespaces), eff_tenant, list(seeds), depth),
            ).fetchall()
        else:
            placeholders = ",".join("?" * len(namespaces))
            sql = _TRAVERSE_SQL.format(ns=placeholders)
            rows = conn.execute(
                sql, (*namespaces, eff_tenant, *namespaces, eff_tenant, json.dumps(seeds), depth)
            ).fetchall()
    finally:
        conn.close()
    return sorted((dict(r) for r in rows), key=lambda r: (r["depth"], r["node"]))


def recall_by_graph(
    namespaces: List[str],
    message: str,
    depth: int = 2,
    limit: int = 4,
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Memories reachable from the entities named in `message`, and how they were reached.

    This is the retention win: a note anchored to H100 surfaces for a question about
    Nebius, because the corpus knows Nebius offers H100.
    """
    seeds = extract_entities(message)
    if not seeds:
        return {"seeds": [], "memory_ids": [], "paths": []}

    reached = traverse(namespaces, seeds, depth=depth, tenant_id=tenant_id)
    memory_ids, paths = [], []
    for row in reached:
        if row["node"].startswith(MEMORY_PREFIX):
            memory_ids.append(row["node"][len(MEMORY_PREFIX):])
            paths.append({"memory_id": row["node"][len(MEMORY_PREFIX):],
                          "hops": row["depth"], "path": row["path"]})
    return {"seeds": seeds, "memory_ids": memory_ids[:limit], "paths": paths[:limit]}


# --- Corpus projection (completes the M5 hub-and-spoke ceiling) ----------------------

def shared_sku_links(min_shared: int = 1) -> List[Dict[str, Any]]:
    """Rival <-> rival links, derived rather than asserted.

    M5's network was hub-and-spoke because inventing a `competes_with` edge would have
    been fabrication. This is the honest version: two organisations are linked because
    the corpus graph shows both offering the same SKU, and the shared SKUs are named so
    the link can be checked.
    """
    init_db()
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT a.src AS org_a, b.src AS org_b, a.dst AS sku
            FROM edges a JOIN edges b
              ON a.dst = b.dst AND a.src < b.src
            WHERE a.namespace = ? AND b.namespace = ?
              AND a.tenant_id = 'global' AND b.tenant_id = 'global'
              AND a.rel IN ('offers', 'prices') AND b.rel IN ('offers', 'prices')
            """,
            (CORPUS_NS, CORPUS_NS),
        ).fetchall()
    finally:
        conn.close()

    pairs: Dict[tuple, set] = {}
    for r in rows:
        pairs.setdefault((r["org_a"], r["org_b"]), set()).add(r["sku"])
    return sorted(
        (
            {"source": a, "target": b, "shared": sorted(skus), "weight": len(skus)}
            for (a, b), skus in pairs.items()
            if len(skus) >= min_shared
        ),
        key=lambda link: (-link["weight"], link["source"], link["target"]),
    )


if __name__ == "__main__":
    # ponytail self-check: multi-hop recall works, and it stops at the namespace boundary.
    import tempfile
    from pathlib import Path
    from app.core.config import settings
    from app.db import database
    from app.memory import store

    _tmp = tempfile.TemporaryDirectory()
    settings.DB_PATH = Path(_tmp.name) / "graph_selfcheck.db"
    database.init_db(force=True)

    for org, content in (("Nebius", "Nebius H100 on-demand"), ("RunPod", "RunPod H100 pods")):
        database.save_knowledge_unit(
            id_str=new_id(), k_class="pricing", confidence="high", content=content,
            organization=org, source_url="https://example.com/", enriched_by="grounded_crawler",
        )
    assert rebuild_corpus_graph() == 2

    mine = store.add_memory(store.agent_ns("branding"), "developer-first tone on H100 posts")
    anchor_memory(mine, store.agent_ns("branding"), "developer-first tone on H100 posts")
    theirs = store.add_memory(store.agent_ns("pr"), "H100 counter-narrative angle")
    anchor_memory(theirs, store.agent_ns("pr"), "H100 counter-narrative angle")

    hit = recall_by_graph(store.readable_namespaces("branding"), "how do we answer Nebius?")
    assert hit["memory_ids"] == [mine], hit          # reached Nebius > H100 > mem
    assert theirs not in hit["memory_ids"], hit      # PR's anchor is out of scope
    assert shared_sku_links()[0]["shared"] == ["H100"]
    print("graph.py self-check OK:", hit["paths"])
