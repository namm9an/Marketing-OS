"""
Milestone 5 — CMO Weekly Executive Digest.

A LangGraph fan-out/aggregate subgraph. Unlike the single-agent supervisor graph in
workflow.py (where routing is deterministic and only one agent runs), the digest is
real multi-agent work: every agent in ACTIVE_AGENTS reads the same competitor evidence in
parallel and a synthesizer merges their briefs into one executive view.

    START -> load_facts -> [branding | pr | social | product_marketing | events]  (parallel)
                              -> synthesize -> END

`briefs` uses an operator.add reducer because the five workers write it concurrently.

Grounding rule: the LLM writes prose; **citations come from the database only**
(build_network / the `citations` payload). A synthesized sentence can never become a
cited source — that is what keeps the "100% grounded" claim honest.
"""

import json
import logging
import operator
import time
from collections import defaultdict
from typing import TypedDict, List, Dict, Any, Annotated, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END

from app.core.config import settings
from app.agents.base import ACTIVE_AGENTS, DEFAULT_PROVIDER, run_agent, _strip_code_fence
from app.core.metrics import metrics_registry
from app.core.otel import capture_context, current_trace_id, otel_context_scope
from app.core.primitives import now_iso, new_id
from app.core.schemas import DigestSchema
from app.core.evidence_capture import observe_retrieval
from app.core.exceptions import UpstreamProviderError
from app.core.grounding_verifier import verify_grounding
from app.core.telemetry import provider_metrics, aggregate_metrics
from app.db.database import get_competitor_facts
from app.memory.graph import shared_sku_links
from app.services.langfuse_service import build_tracing_callbacks
from app.services.llm_service import LLMService, current_quota_reservation, llm_api_key_scope, runtime_from_config

log = logging.getLogger(__name__)

# What each agent is asked to look for in the competitor evidence.
_DIGEST_LENS = {
    "branding": "how rivals are positioning and differentiating their brand",
    "pr": "rival announcements, narrative shifts, and media posture",
    "social": "rival community, developer-advocacy and social traction signals",
    "product_marketing": "rival hardware fleets, pricing moves, and packaging",
    "events": "rival field presence, sponsorships, and developer activations",
}


def _balance_facts(facts: List[Dict[str, Any]], limit: int = 40) -> List[Dict[str, Any]]:
    """Round-robin across organizations so >limit facts never starve tail competitors."""
    if len(facts) <= limit:
        return list(facts)
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    org_order: List[str] = []
    for f in facts:
        org = f.get("organization", "")
        if org not in buckets:
            org_order.append(org)
        buckets[org].append(f)
    selected: List[Dict[str, Any]] = []
    idx = 0
    while len(selected) < limit:
        progressed = False
        for org in org_order:
            if idx < len(buckets[org]):
                selected.append(buckets[org][idx])
                progressed = True
                if len(selected) >= limit:
                    break
        if not progressed:
            break
        idx += 1
    return selected


def _facts_block(facts: List[Dict[str, Any]], limit: int = 40) -> str:
    balanced = _balance_facts(facts, limit=limit)
    lines = []
    for f in balanced:
        id_prefix = f"[id: {f['id']}] " if f.get("id") else ""
        lines.append(
            f"- {id_prefix}[{f['organization']} / {f['knowledge_class']}] "
            f"(URL: {f.get('source_url', 'N/A')}): {f['content'][:240]}"
        )
    return "\n".join(lines)


class DigestState(TypedDict, total=False):
    provider: str
    request_id: Optional[str]
    tenant_id: Optional[str]
    target_org: Optional[str]
    target_industry: Optional[str]
    notice: Optional[str]
    telemetry: Dict[str, Any]
    retrieval_ms: float
    grounding: Dict[str, Any]
    facts: List[Dict[str, Any]]
    briefs: Annotated[List[Dict[str, Any]], operator.add]  # 5 parallel writers
    headline: str
    executive_summary: str
    competitor_movements: List[str]
    recommended_actions: List[str]


# --- Nodes -----------------------------------------------------------------------

def _load_facts(state: DigestState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Competitor Movement Filter — rival facts only, internal enterprise noise excluded."""
    with otel_context_scope(config, span_name="digest.load_facts"):
        t0 = time.perf_counter()
        facts = get_competitor_facts(
            target_org=state.get("target_org"),
            tenant_id=state.get("tenant_id"),
        )
        observe_retrieval("digest", "competitor_digest", facts)
        log.info(f"[Digest] loaded {len(facts)} grounded competitor facts")
        return {"facts": facts, "retrieval_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def _make_digest_worker(agent_type: str):
    """Each agent reads the same evidence through its own domain lens, in parallel."""
    def worker(state: DigestState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
        from app.core.auth import get_current_target_org

        with otel_context_scope(config, span_name=f"digest.{agent_type}", attributes={"assay.agent": agent_type}):
            lens = _DIGEST_LENS[agent_type]
            org = state.get("target_org") or get_current_target_org()
            req_id, res_id = runtime_from_config(config)
            goal = (
                f"WEEKLY COMPETITOR DIGEST. Review only the competitor evidence below and report "
                f"{lens}. Focus exclusively on rival movements — do not describe {org}'s own "
                f"activity. Be specific and name the competitors you are drawing from."
            )
            parsed = run_agent(
                agent_type,
                goal,
                provider=state.get("provider", DEFAULT_PROVIDER),
                extra_context=_facts_block(state.get("facts", [])),
                request_id=req_id or state.get("request_id"),
                reservation_id=res_id,
                tenant_id=state.get("tenant_id"),
                target_org=org,
                target_industry=state.get("target_industry"),
            )
            brief_data = {
                "agent": agent_type,
                "metrics": provider_metrics(parsed),
                "headline": parsed.get("selected_option", ""),
                "finding": parsed.get("statement", ""),
                "rationale": parsed.get("rationale", ""),
                "risks": parsed.get("risks", ""),
                "confidence": parsed.get("confidence", "High"),
                "evidence_ids": parsed.get("evidence_ids", []),
                "invalid_evidence_ids_count": parsed.get("invalid_evidence_ids_count", 0),
                "unsupported_claims_count": parsed.get("unsupported_claims_count", 0),
                "grounding": parsed.get("grounding", {}),
            }
            if parsed.get("notice"):
                brief_data["notice"] = parsed["notice"]
            return {"briefs": [brief_data]}
    worker.__name__ = f"digest_{agent_type}"
    return worker


def _synth_prompt(target_org: Optional[str] = None, target_industry: Optional[str] = None) -> str:
    from app.core.auth import get_current_target_industry, get_current_target_org

    org = target_org or get_current_target_org()
    industry = (target_industry or get_current_target_industry()).lower()
    return f"""You are the Chief of Staff to the CMO of {org}, an enterprise
{industry} provider. Five specialist marketing agents each reviewed the same grounded competitor
evidence. Merge their briefs into ONE executive digest for a CMO who has 3 minutes.

Rules: competitors only (Yotta, Neysa, Nebius, CoreWeave, RunPod, Together AI, Lambda Labs,
Crusoe, Hyperstack, Voltage Park, VAST Data, Foundry). Do not invent numbers, dates or URLs —
use only what appears in the evidence. Name specific rivals in each movement.

Return valid JSON only:
{{
  "headline": "one-line executive headline on the week's competitive picture",
  "executive_summary": "3-5 sentence cross-agent summary for the CMO",
  "competitor_movements": ["specific rival move, naming the competitor", "..."],
  "recommended_actions": ["concrete action {org} should take", "..."]
}}"""


def _fallback_digest(state: DigestState, notice: Optional[str] = None) -> Dict[str, Any]:
    """Deterministic, fully grounded digest — used when the LLM is unavailable or off-contract.

    Built from DB facts and the agents' own briefs, so the digest degrades to something
    true rather than to something invented.
    """
    facts = state.get("facts", [])
    by_org: Dict[str, int] = defaultdict(int)
    for f in facts:
        by_org[f["organization"]] += 1
    ranked = sorted(by_org.items(), key=lambda kv: kv[1], reverse=True)
    res = {
        "headline": f"{len(by_org)} rival platforms tracked across {len(facts)} grounded competitor facts",
        "executive_summary": (
            f"Cross-agent digest assembled from {len(state.get('briefs', []))} specialist briefs over "
            f"{len(facts)} sourced competitor facts. Deepest current coverage: "
            + ", ".join(f"{org} ({n})" for org, n in ranked[:5])
            + ". LLM synthesis was unavailable, so this summary is generated directly from the "
            "grounded knowledge base."
        ),
        "competitor_movements": [
            f"{org}: {n} tracked facts across pricing, hardware and positioning" for org, n in ranked[:6]
        ],
        "recommended_actions": [
            b["headline"] for b in state.get("briefs", []) if b.get("headline")
        ][:5],
    }
    if notice:
        res["notice"] = notice
    return res


def _synthesize(state: DigestState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="digest.synthesize"):
        briefs = state.get("briefs", [])
        briefs_block = "\n\n".join(
            f"[{b['agent'].upper()} AGENT] {b['headline']}\nFinding: {b['finding']}\nRationale: {b['rationale']}"
            for b in briefs
        )
        user_prompt = (
            f"COMPETITOR EVIDENCE:\n{_facts_block(state.get('facts', []))}\n\n"
            f"SPECIALIST AGENT BRIEFS:\n{briefs_block}\n\nProduce the CMO digest."
        )
        req_id, res_id = runtime_from_config(config)
        result = LLMService.generate(
            system_prompt=_synth_prompt(state.get("target_org"), state.get("target_industry")),
            user_prompt=user_prompt,
            provider=state.get("provider", DEFAULT_PROVIDER),
            request_id=req_id or state.get("request_id"),
            reservation_id=res_id,
            max_tokens=1600,
            response_schema=DigestSchema,
        )
        notice = result.get("notice")
        if result.get("source") == "mock":
            return {
                **_fallback_digest(state, notice=notice),
                "telemetry": provider_metrics(result),
                "grounding": {
                    "grounded": True,
                    "checked": 0,
                    "unsupported": [],
                    "unsupported_count": 0,
                    "vacuous": True,
                    "skipped": "mock",
                },
            }
        try:
            parsed = json.loads(_strip_code_fence(result["text"]))
            data = DigestSchema(**parsed).model_dump()
        except (ValueError, TypeError, KeyError, IndexError):
            raise UpstreamProviderError("Model output did not satisfy the digest schema") from None
        synth_text = "\n".join(
            [
                data.get("headline", ""),
                data.get("executive_summary", ""),
                *data.get("competitor_movements", []),
                *data.get("recommended_actions", []),
            ]
        )
        data["grounding"] = verify_grounding(synth_text, state.get("facts", []))
        data["telemetry"] = provider_metrics(result)
        if notice:
            data["notice"] = notice
        return data


def _build_digest_graph():
    builder = StateGraph(DigestState)
    builder.add_node("load_facts", _load_facts)
    builder.add_node("synthesize", _synthesize)
    builder.add_edge(START, "load_facts")
    for agent_type in ACTIVE_AGENTS:
        node = f"digest_{agent_type}"
        builder.add_node(node, _make_digest_worker(agent_type))
        builder.add_edge("load_facts", node)   # fan out (all active agents in one superstep)
        builder.add_edge(node, "synthesize")   # aggregate (waits for all of them)
    builder.add_edge("synthesize", END)
    return builder.compile()


_DIGEST_GRAPH = _build_digest_graph()


# --- Network map (pure DB projection — no LLM, therefore no hallucination) ----------

def build_network(
    target_org: Optional[str] = None,
    tenant_id: Optional[str] = None,
    facts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Node/link map for the CMO's interactive graph: enterprise hub, one node per rival.

    Edge weight = number of grounded facts we hold on that rival. Each node carries its
    own citations so a click can show rate cards and sources.

    Rival<->rival edges are *derived*, not asserted: M9.4's corpus graph links two rivals
    only when both are recorded offering the same GPU SKU, and the link names the SKUs so
    the CMO can check it. Inventing a bare `competes_with` edge would have been exactly
    the fabrication this project is built to avoid — which is why it stayed hub-and-spoke
    until there was a real shared attribute to join on.
    """
    from app.core.auth import get_current_target_org, get_current_tenant_id

    resolved_org = target_org or get_current_target_org()
    eff_tenant = tenant_id or get_current_tenant_id()
    if facts is None:
        facts = get_competitor_facts(target_org=resolved_org, tenant_id=eff_tenant)
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for f in facts:
        grouped[f["organization"]].append(f)

    nodes = [{
        "id": resolved_org,
        "name": resolved_org,
        "label": resolved_org,
        "group": "us",
        "fact_count": 0,
        "citations": [],
    }]
    links = []
    for org, org_facts in sorted(grouped.items(), key=lambda kv: len(kv[1]), reverse=True):
        nodes.append({
            "id": org,
            "group": "competitor",
            "fact_count": len(org_facts),
            "classes": sorted({f["knowledge_class"] for f in org_facts}),
            "citations": [
                {
                    "knowledge_class": f["knowledge_class"],
                    "content": f["content"][:400],
                    "source_url": f["source_url"],
                }
                for f in org_facts
            ],
        })
        links.append({"source": resolved_org, "target": org, "weight": len(org_facts),
                      "kind": "hub"})

    known = {n["id"] for n in nodes}
    links += [
        {**link, "kind": "shared_sku"}
        for link in shared_sku_links()
        if link["source"] in known and link["target"] in known
    ]
    return {
        "nodes": nodes,
        "links": links,
        "total_facts": len(facts),
        "center_name": resolved_org,
    }


def run_digest(
    provider: str = DEFAULT_PROVIDER,
    api_key: Optional[str] = None,
    client_ip: Optional[str] = None,
    request_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
) -> Dict[str, Any]:
    """Public entry point for POST /api/digest."""
    from app.core.auth import resolve_execution_scope

    eff_tenant, eff_org, eff_industry, _, _ = resolve_execution_scope(
        tenant_id=tenant_id,
        target_org=target_org,
        target_industry=target_industry,
    )
    req_id = request_id or new_id()
    active_trace = current_trace_id()
    config: Dict[str, Any] = {
        "configurable": {
            "request_id": req_id,
            "reservation_id": current_quota_reservation(),
            "otel_context": capture_context(),
        }
    }
    callbacks = build_tracing_callbacks(
        request_id=req_id,
        trace_id=active_trace,
        graph_name="digest",
        tenant_id=eff_tenant,
    )
    if callbacks:
        config["callbacks"] = callbacks
    t0 = time.perf_counter()
    with llm_api_key_scope(api_key):
        final = _DIGEST_GRAPH.invoke({
            "provider": provider,
            "briefs": [],
            "request_id": req_id,
            "tenant_id": eff_tenant,
            "target_org": eff_org,
            "target_industry": eff_industry,
        }, config=config)
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    network = build_network(target_org=eff_org, tenant_id=eff_tenant, facts=final.get("facts"))
    briefs = sorted(final.get("briefs", []), key=lambda b: b["agent"])
    telemetry = aggregate_metrics(
        [b.get("metrics", provider_metrics({})) for b in briefs]
        + [provider_metrics(final.get("telemetry", {}))],
        wall_ms=wall_ms,
        retrieval_ms=final.get("retrieval_ms", 0.0),
        request_id=req_id,
        trace_id=active_trace,
    )
    synth_grounding = dict(
        final.get(
            "grounding",
            {"grounded": True, "checked": 0, "unsupported": [], "unsupported_count": 0, "vacuous": True},
        )
    )
    worker_invalid = sum(int(b.get("invalid_evidence_ids_count", 0) or 0) for b in briefs)
    worker_unsupported = sum(int(b.get("unsupported_claims_count", 0) or 0) for b in briefs)
    total_unsupported = int(synth_grounding.get("unsupported_count", 0) or 0) + worker_unsupported
    digest_grounding = {
        **synth_grounding,
        "invalid_evidence_ids_count": worker_invalid,
        "worker_unsupported_claims_count": worker_unsupported,
        "total_unsupported_claims_count": total_unsupported,
        "grounded": bool(synth_grounding.get("grounded", True)) and worker_invalid == 0 and worker_unsupported == 0,
    }
    if not synth_grounding.get("skipped") and not synth_grounding.get("vacuous"):
        metrics_registry.record_grounding(
            "digest",
            grounded=digest_grounding["grounded"],
            rejected_claims=total_unsupported + worker_invalid,
        )
    res = {
        "success": True,
        "generated_at": now_iso(),
        "provider": provider,
        "headline": final.get("headline", ""),
        "executive_summary": final.get("executive_summary", ""),
        "competitor_movements": final.get("competitor_movements", []),
        "recommended_actions": final.get("recommended_actions", []),
        "agent_briefs": briefs,
        "metrics": telemetry,
        "grounding": digest_grounding,
        "network": network,
        # Citations are DB rows, never model output — this is the grounding guarantee.
        "citations": [
            {"organization": n["id"], "knowledge_class": c["knowledge_class"], "source_url": c["source_url"]}
            for n in network["nodes"] if n["group"] == "competitor"
            for c in n["citations"]
        ],
    }
    # Notice propagation: if synthesis or any worker was rate-limited or flagged grounding issues
    notice = final.get("notice")
    if not notice:
        for b in briefs:
            if b.get("notice"):
                notice = b["notice"]
                break
    if not notice and not digest_grounding["grounded"]:
        notice = (
            f"Grounding verifier flagged {total_unsupported} unverified claim(s) and "
            f"{worker_invalid} stripped citation(s); verify against the DB citations below."
        )
    if notice:
        res["notice"] = notice
    return res


if __name__ == "__main__":
    # Check that every active specialist contributes and citations concern competitors.
    out = run_digest()
    assert len(out["agent_briefs"]) == len(ACTIVE_AGENTS), out["agent_briefs"]
    assert out["headline"] and out["executive_summary"]
    assert out["network"]["total_facts"] > 0
    assert all(
        settings.TARGET_ORGANIZATION not in c["organization"]
        for c in out["citations"]
    )
    print("digest.py self-check OK:", out["headline"])
