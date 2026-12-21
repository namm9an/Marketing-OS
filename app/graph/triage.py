"""
The /triage bridge (Phase 9, M9.5) — design_doc.md §9.7.

    /triage branding pr   How do we answer the Nebius price cut?

    START -> prepare -> { view_a || view_b } -> merge -> remember -> END

Two agents answer one question together **without either one's memory touching the
other's**. Each reasons privately first — its own namespace plus the shared corpus, via
the same `recall_for()` the solo chat path uses — and the bridge merges the two *views*,
not the two memories.

The load-bearing decision is where the turn is written. It goes to `triage:branding+pr`
and to nowhere else. Writing back into both private namespaces would look helpful and
would re-create precisely the cross-contamination /triage exists to prevent, just delayed
by one turn: branding's memory would start containing PR's reasoning, and every later
solo branding answer would be built on it. The pair accumulates its own shared history
instead, which both members can read (`readable_namespaces` admits a joint namespace to
its members only) and no one else can.

Note what this means in practice: over time a pair gets better *as a pair* without either
agent's private voice drifting toward the other's.

> supermemory's v4 API has the same shape — it cannot query across containers in one
> request; you query separately and merge in application logic.

ponytail: exactly two agents. The merge prompt attributes two named positions and the
namespace algebra sorts two members; an n-way bridge is a different product decision
(who arbitrates disagreement?), not a loop bound to raise.
"""

import json
import logging
import operator
import time
from typing import Annotated, Any, Dict, List, Optional, Tuple, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END

from app.core.config import settings
from app.core.evidence_capture import observe_retrieval
from app.core.governance import evaluate_governance
from app.core.metrics import metrics_registry
from app.core.otel import capture_context, current_trace_id, otel_context_scope
from app.core.primitives import new_id
from app.agents.base import AGENT_REGISTRY, DEFAULT_PROVIDER, _strip_code_fence
from app.db.database import (
    get_connection,
    init_db,
    retry_on_locked,
    safe_rollback,
    save_decision,
    save_decision_conn,
    search_knowledge_units,
)
from app.core.exceptions import PersistenceError, UpstreamProviderError
from app.core.grounding_verifier import verify_grounding
from app.core.telemetry import provider_metrics, aggregate_metrics, persistence_metrics
from app.graph.chat import _FACT_RECALL, _facts_block, _history_block, _memory_block, recall_for
from app.memory import gate, store
from app.services.langfuse_service import build_tracing_callbacks
from app.services.llm_service import LLMService, current_quota_reservation, llm_api_key_scope, runtime_from_config

log = logging.getLogger(__name__)

def _view_contract(target_org: Optional[str] = None) -> str:
    from app.core.auth import get_current_target_org

    org = target_org or get_current_target_org()
    return f"""
You are one of TWO specialists answering the CMO of {org} together. Give YOUR
discipline's view only — the other specialist covers theirs, and a bridge will merge the two.

Reply in plain prose, 2-4 sentences. Lead with your actual position, not a preamble.

GROUNDED FACTS are crawled competitor intelligence with real source URLs; name the
organisation when you use one and never invent a price, date, number or URL. REMEMBERED
NOTES are standing instructions this CMO gave you earlier — follow them, but do not cite
them as evidence. If you would need something neither gives you, say so.
"""


def _merge_prompt(target_org: Optional[str] = None, target_industry: Optional[str] = None) -> str:
    from app.core.auth import get_current_target_industry, get_current_target_org

    org = target_org or get_current_target_org()
    industry = (target_industry or get_current_target_industry()).lower()
    return f"""You are the Chief of Staff to the CMO of {org}, an enterprise
{industry} provider. Two specialist agents answered the same question independently. Merge
their views into ONE answer the CMO can act on.

Rules:
- Attribute. Every substantive point must be traceable to the agent who made it.
- Where they disagree, say so plainly and name the trade-off. Do not average them into mush;
  a real disagreement between two specialists is information the CMO needs.
- Add no new facts, numbers, dates or URLs. You are merging, not researching.

Return valid JSON only:
{{
  "answer": "3-6 sentence merged answer for the CMO, attributing points to the agents by name",
  "agreements": ["point both agents support"],
  "tensions": ["where the two views pull against each other, and the trade-off"],
  "recommended_action": "the single next step"
}}"""


_TRIAGE_MERGE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "agreements": {"type": "array", "items": {"type": "string"}},
        "tensions": {"type": "array", "items": {"type": "string"}},
        "recommended_action": {"type": "string"},
    },
    "required": ["answer", "agreements", "tensions", "recommended_action"],
}


class TriageState(TypedDict, total=False):
    agents: List[str]                                     # exactly two, order as asked
    namespace: str                                        # triage:a+b — the ONLY write target
    thread_id: str
    message: str
    provider: str
    request_id: Optional[str]
    tenant_id: Optional[str]
    target_org: Optional[str]
    target_industry: Optional[str]
    created_by: Optional[str]
    created_by_user_id: Optional[str]
    notice: Optional[str]
    telemetry: Dict[str, Any]
    retrieval_ms: float
    user_turn_id: str
    history: List[Dict[str, Any]]
    shared_facts: List[Dict[str, Any]]
    views: Annotated[List[Dict[str, Any]], operator.add]  # 2 parallel writers
    merged: Dict[str, Any]
    grounding: Dict[str, Any]
    unsupported_claims_count: int
    memory_verdict: Dict[str, Any]
    confidence: str
    risks: str
    escalated: bool
    escalation_reason: Optional[str]
    decision_id: str
    _defer_persist: bool
    _new_thread: bool


# --- Nodes --------------------------------------------------------------------------

def _prepare(state: TriageState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Load prior thread history and fetch shared corpus facts once before parallel fan-out.

    When `_defer_persist` is True (standard `run_triage`), DB writes are deferred to one
    atomic post-LLM commit so failed provider calls never leave orphan threads/turns.
    """
    with otel_context_scope(config, span_name="triage.prepare"):
        t0 = time.perf_counter()
        tid = state.get("tenant_id")
        history = [] if state.get("_new_thread") else store.get_turns(state["thread_id"], tenant_id=tid)
        shared_facts = search_knowledge_units(
            query=state["message"],
            limit=_FACT_RECALL,
            sourced_only=True,
            expand_taxonomy=settings.RETRIEVAL_EXPAND_TAXONOMY,
            tenant_id=tid,
            target_org=state.get("target_org"),
        )
        observe_retrieval(f"triage:{'+'.join(sorted(state.get('agents', [])))}", state["message"], shared_facts)
        out: Dict[str, Any] = {
            "history": history,
            "shared_facts": shared_facts,
            "retrieval_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if not state.get("_defer_persist"):
            out["user_turn_id"] = store.add_turn(state["thread_id"], "user", state["message"], tenant_id=tid)
        return out


def _make_view_worker(index: int):
    """One agent reasoning privately. `index` picks which of the pair this node is."""
    def worker(state: TriageState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
        agent_type = state["agents"][index]
        with otel_context_scope(config, span_name=f"triage.view_{index}", attributes={"assay.agent": agent_type}):
            message = state["message"]
            tid = state.get("tenant_id")
            target_org = state.get("target_org")
            target_industry = state.get("target_industry")
            req_id, res_id = runtime_from_config(config)
            recall = recall_for(
                agent_type,
                message,
                tenant_id=tid,
                target_org=target_org,
                preloaded_facts=state.get("shared_facts"),
            )

            persona = AGENT_REGISTRY.render_persona(
                agent_type, target_org=target_org, target_industry=target_industry
            )
            result = LLMService.generate(
                system_prompt=persona + _view_contract(target_org),
                user_prompt=(
                    f"{_memory_block(recall['memories'])}\n\n"
                    f"{_facts_block(recall['facts'])}\n"
                    f"{_history_block(state.get('history', []))}\n"
                    f"The CMO asks: {message}"
                ),
                provider=state.get("provider", DEFAULT_PROVIDER),
                request_id=req_id or state.get("request_id"),
                reservation_id=res_id,
                temperature=0.5,
                max_tokens=700,
            )
            telemetry = provider_metrics(result)
            notice = result.get("notice")
            if result.get("source") == "mock":
                view = (
                    f"[{agent_type}] working from {len(recall['facts'])} sourced fact(s) and "
                    f"{len(recall['memories'])} remembered note(s); LLM synthesis unavailable."
                )
            else:
                view = result["text"].strip()
                if not view:
                    raise UpstreamProviderError("Model returned no specialist view")

            view_dict = {
                "agent": agent_type,
                "view": view,
                "metrics": telemetry,
                # Visible recall, per agent — the CMO can see the two were briefed differently.
                "recall": {
                    "memories": [
                        {"id": m["id"], "tier": m["tier"], "namespace": m["namespace"],
                         "content": m["content"]}
                        for m in recall["memories"]
                    ],
                    "facts": [
                        {"organization": f["organization"], "knowledge_class": f["knowledge_class"],
                         "content": f["content"][:300], "source_url": f.get("source_url")}
                        for f in recall["facts"]
                    ],
                    "graph": recall["graph_paths"],
                },
            }
            if notice:
                view_dict["notice"] = notice
            return {"views": [view_dict]}
    worker.__name__ = f"view_{index}"
    return worker


def _fallback_merge(views: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Degrade to something true: both views verbatim and attributed, merged by nobody.

    Same principle as the M5 digest fallback — losing the synthesis is acceptable, losing
    the attribution or inventing a consensus is not.
    """
    named = [v["agent"] for v in views]
    return {
        "answer": " ".join(f"{v['agent'].upper()}: {v['view']}" for v in views),
        "agreements": [],
        "tensions": [],
        "recommended_action": (
            f"Merged synthesis was unavailable — the {' and '.join(named)} views above are "
            f"unedited and attributed, so they can be reconciled by hand."
        ),
    }


def _merge(state: TriageState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Merge the two VIEWS. The two memories never meet — only their conclusions do."""
    with otel_context_scope(config, span_name="triage.merge"):
        views = sorted(state.get("views", []), key=lambda v: state["agents"].index(v["agent"]))
        block = "\n\n".join(f"[{v['agent'].upper()} AGENT]\n{v['view']}" for v in views)
        history_section = _history_block(state.get("history", []))
        req_id, res_id = runtime_from_config(config)
        result = LLMService.generate(
            system_prompt=_merge_prompt(state.get("target_org"), state.get("target_industry")),
            user_prompt=f"{history_section}The CMO asked: {state['message']}\n\nTHE TWO VIEWS:\n{block}\n\nMerge them.",
            provider=state.get("provider", DEFAULT_PROVIDER),
            request_id=req_id or state.get("request_id"),
            reservation_id=res_id,
            max_tokens=1200,
            response_schema=_TRIAGE_MERGE_SCHEMA,
        )
        notice = result.get("notice")
        if result.get("source") == "mock":
            return {
                "merged": _fallback_merge(views),
                "confidence": "Low",
                "notice": notice or "Running in local mock mode (GEMINI_API_KEY not configured).",
                "telemetry": provider_metrics(result),
                "grounding": {
                    "grounded": True,
                    "checked": 0,
                    "unsupported": [],
                    "unsupported_count": 0,
                    "vacuous": True,
                    "skipped": "mock",
                },
                "unsupported_claims_count": 0,
            }
        try:
            parsed = json.loads(_strip_code_fence(result["text"]))
            if not isinstance(parsed, dict):
                raise ValueError
        except (ValueError, TypeError, KeyError, IndexError):
            raise UpstreamProviderError("Model output did not satisfy the triage schema") from None
        if not isinstance(parsed.get("answer"), str) or not parsed["answer"].strip():
            raise UpstreamProviderError("Model output did not satisfy the triage schema")
        for key in ("agreements", "tensions"):
            value = parsed.get(key, [])
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise UpstreamProviderError("Model output did not satisfy the triage schema")
        if not isinstance(parsed.get("recommended_action", ""), str):
            raise UpstreamProviderError("Model output did not satisfy the triage schema")
        merged_payload = {
            "answer": parsed["answer"],
            "agreements": list(parsed.get("agreements") or []),
            "tensions": list(parsed.get("tensions") or []),
            "recommended_action": parsed.get("recommended_action", ""),
        }
        merged_text = "\n".join(
            [
                merged_payload["answer"],
                merged_payload["recommended_action"],
                *merged_payload["agreements"],
                *merged_payload["tensions"],
            ]
        )
        grounding = verify_grounding(merged_text, state.get("shared_facts", []))
        metrics_registry.record_grounding(
            "triage",
            grounded=bool(grounding.get("grounded", True)),
            rejected_claims=int(grounding.get("unsupported_count", 0) or 0),
        )
        res: Dict[str, Any] = {
            "telemetry": provider_metrics(result),
            "merged": merged_payload,
            "confidence": "High",
            "grounding": grounding,
            "unsupported_claims_count": grounding["unsupported_count"],
        }
        if notice:
            res["notice"] = notice
        return res


def _governance_check(
    confidence: str,
    message: str,
    merged: Dict[str, Any],
    views: List[Dict[str, Any]],
    risks: str = "",
    unsupported_claims_count: int = 0,
) -> Tuple[bool, Optional[str]]:
    """Human-in-the-loop gate delegating to shared app.core.governance.evaluate_governance."""
    views_text = " ".join(v.get("view", "") for v in views)
    tensions_text = " ".join(merged.get("tensions", []))
    answer_text = merged.get("answer", "")
    action_text = merged.get("recommended_action", "")
    return evaluate_governance(
        confidence,
        texts=(message, answer_text, action_text, tensions_text, views_text),
        risks=risks,
        unsupported_claims_count=unsupported_claims_count,
    )


def _governance(state: TriageState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """CMO governance gate + decision persistence for triage bridge."""
    with otel_context_scope(config, span_name="triage.governance"):
        views = state.get("views", [])
        confidence = state.get("confidence", "High")
        if any("degraded mode fallback" in v.get("view", "") for v in views):
            confidence = "Low"
        merged = state.get("merged", {})
        message = state.get("message", "")
        risks = state.get("risks", "")
        unsupported_claims_count = int(state.get("unsupported_claims_count", 0) or 0)
        escalated, reason = _governance_check(
            confidence, message, merged, views, risks, unsupported_claims_count=unsupported_claims_count
        )
        record_id = new_id()
        if not state.get("_defer_persist"):
            agents_label = "+".join(sorted(state.get("agents", [])))
            telemetry = aggregate_metrics(
                [v.get("metrics", provider_metrics({})) for v in views]
                + [provider_metrics(state.get("telemetry", {}))],
                retrieval_ms=state.get("retrieval_ms", 0.0),
                request_id=state.get("request_id"),
                trace_id=current_trace_id(),
            )
            source = f"langgraph:triage:{agents_label}:{telemetry['model']}"
            try:
                save_decision(
                    decision_id=record_id,
                    goal_statement=message,
                    selected_option=merged.get("recommended_action") or f"Triage Consensus ({agents_label})",
                    **persistence_metrics(telemetry),
                    confidence=confidence,
                    escalated=escalated,
                    reasoning_source=source,
                    rationale=merged.get("answer", "")[:500] if merged.get("answer") else f"Triage synthesis between {agents_label}",
                    risks="; ".join(merged.get("tensions", [])) or risks or "None identified",
                    escalation_reason=reason,
                    tenant_id=state.get("tenant_id"),
                    created_by=state.get("created_by"),
                    created_by_user_id=state.get("created_by_user_id"),
                )
            except Exception as db_err:
                raise PersistenceError("Could not persist the triage decision") from db_err
        return {
            "escalated": escalated,
            "escalation_reason": reason,
            "decision_id": record_id,
            "confidence": confidence,
        }


def _remember(state: TriageState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Write the turn to the JOINT namespace and nowhere else. §9.7 step 4.

    When `_defer_persist` is True, `run_triage()` commits thread + turns + joint memory +
    decision atomically after generation succeeds.
    """
    with otel_context_scope(config, span_name="triage.remember"):
        if state.get("_defer_persist"):
            return {}
        tid = state.get("tenant_id")
        store.add_turn(
            state["thread_id"], "agent", state["merged"]["answer"],
            recalled_ids=[m["id"] for v in state.get("views", []) for m in v["recall"]["memories"]],
            tenant_id=tid,
        )
        verdict = gate.admit(
            state["namespace"], "user", state["message"], turn_id=state.get("user_turn_id", ""),
            tenant_id=tid,
        )
        return {"memory_verdict": verdict}


def _build_triage_graph():
    builder = StateGraph(TriageState)
    builder.add_node("prepare", _prepare)
    builder.add_node("merge", _merge)
    builder.add_node("governance", _governance)
    builder.add_node("remember", _remember)
    builder.add_edge(START, "prepare")
    for index in (0, 1):
        node = f"view_{index}"
        builder.add_node(node, _make_view_worker(index))
        builder.add_edge("prepare", node)   # fan out — both run in one superstep
        builder.add_edge(node, "merge")     # aggregate — merge waits for both
    builder.add_edge("merge", "governance")
    builder.add_edge("governance", "remember")
    builder.add_edge("remember", END)
    return builder.compile()


_TRIAGE_GRAPH = _build_triage_graph()


# --- Public entry point -------------------------------------------------------------

@retry_on_locked()
def _commit_triage_turn(
    *,
    is_new_thread: bool,
    thread_id: str,
    namespace: str,
    agents: List[str],
    message: str,
    merged: Dict[str, Any],
    recalled_ids: List[str],
    decision_id: str,
    confidence: str,
    escalated: bool,
    escalation_reason: Optional[str],
    risks: str,
    telemetry: Dict[str, Any],
    res_template: Dict[str, Any],
    eff_tenant: str,
    eff_created_by: Optional[str],
    eff_created_uid: Optional[str],
) -> Dict[str, Any]:
    """Commit new thread (if any), user/agent turns, joint memory admission, and decision+result_json atomically."""
    agents_label = "+".join(sorted(agents))
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if is_new_thread:
            store.create_thread_conn(conn, thread_id, namespace, message, eff_tenant, user_id=eff_created_uid)
        user_turn_id = store.add_turn_conn(conn, thread_id, "user", message, [], eff_tenant=eff_tenant)
        store.add_turn_conn(
            conn, thread_id, "agent", merged.get("answer", ""), recalled_ids, eff_tenant=eff_tenant
        )
        verdict = gate.admit_conn(
            conn,
            namespace,
            "user",
            message,
            turn_id=user_turn_id,
            eff_tenant=eff_tenant,
            user_id=eff_created_uid,
        )
        res = {**res_template, "memory": verdict}
        save_decision_conn(
            conn,
            decision_id=decision_id,
            goal_statement=message,
            selected_option=merged.get("recommended_action") or f"Triage Consensus ({agents_label})",
            **persistence_metrics(telemetry),
            confidence=confidence,
            escalated=escalated,
            reasoning_source=f"langgraph:triage:{agents_label}:{telemetry['model']}",
            rationale=merged.get("answer", "")[:500] if merged.get("answer") else f"Triage synthesis between {agents_label}",
            risks="; ".join(merged.get("tensions", [])) or risks or "None identified",
            escalation_reason=escalation_reason,
            workflow_type="triage",
            result=res,
            tenant_id=eff_tenant,
            created_by=eff_created_by,
            created_by_user_id=eff_created_uid,
        )
        conn.execute("COMMIT")
        return res
    except BaseException:
        safe_rollback(conn)
        raise
    finally:
        conn.close()


def run_triage(
    agents: List[str],
    message: str,
    thread_id: Optional[str] = None,
    provider: str = DEFAULT_PROVIDER,
    api_key: Optional[str] = None,
    client_ip: Optional[str] = None,
    request_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """One /triage turn across exactly two agents."""
    from app.core.auth import resolve_execution_scope

    agents = [a.strip() for a in (agents or []) if a and a.strip()]
    if len(agents) != 2 or agents[0] == agents[1]:
        raise ValueError("/triage needs exactly two different agents")
    for agent in agents:
        if agent not in AGENT_REGISTRY:
            raise ValueError(f"unknown agent: {agent!r}")
    if not (message or "").strip():
        raise ValueError("message is required")

    eff_tenant, eff_org, eff_industry, eff_created_by, eff_created_uid = resolve_execution_scope(
        tenant_id=tenant_id,
        target_org=target_org,
        target_industry=target_industry,
        created_by=created_by,
        created_by_user_id=created_by_user_id,
    )

    clean_message = message.strip()
    namespace = store.triage_ns(*agents, tenant_id=eff_tenant)
    is_new_thread = False
    if thread_id:
        thread = store.get_thread(thread_id, tenant_id=eff_tenant)
        if thread is None:
            raise ValueError(f"unknown thread: {thread_id!r}")
        # A thread belongs to one pair. Continuing it under a different pair would file
        # one pair's history in another's namespace.
        if thread["namespace"] != namespace:
            raise ValueError(f"thread {thread_id!r} belongs to {thread['namespace']!r}")
    else:
        thread_id = new_id()
        is_new_thread = True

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
        graph_name="triage",
        tenant_id=eff_tenant,
    )
    if callbacks:
        config["callbacks"] = callbacks
    t0 = time.perf_counter()
    with llm_api_key_scope(api_key):
        final = _TRIAGE_GRAPH.invoke({
            "agents": agents,
            "namespace": namespace,
            "thread_id": thread_id,
            "message": clean_message,
            "provider": provider,
            "request_id": req_id,
            "tenant_id": eff_tenant,
            "target_org": eff_org,
            "target_industry": eff_industry,
            "created_by": eff_created_by,
            "created_by_user_id": eff_created_uid,
            "_defer_persist": True,
            "_new_thread": is_new_thread,
        }, config=config)
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    merged = final.get("merged", {})
    sorted_views = sorted(final.get("views", []), key=lambda v: agents.index(v["agent"]))
    telemetry = aggregate_metrics(
        [v.get("metrics", provider_metrics({})) for v in sorted_views]
        + [provider_metrics(final.get("telemetry", {}))],
        wall_ms=wall_ms,
        retrieval_ms=final.get("retrieval_ms", 0.0),
        request_id=req_id,
        trace_id=active_trace,
    )
    res_template: Dict[str, Any] = {
        "success": True,
        "agents": agents,
        "namespace": namespace,
        "thread_id": thread_id,
        "answer": merged.get("answer", ""),
        "metrics": telemetry,
        "agreements": merged.get("agreements", []),
        "tensions": merged.get("tensions", []),
        "recommended_action": merged.get("recommended_action", ""),
        # Each agent's own view and its own recall, kept separate and attributed.
        "views": sorted_views,
        "memory": {},
        "governance": {
            "escalated": final.get("escalated", False),
            "escalation_reason": final.get("escalation_reason"),
            "decision_id": final.get("decision_id"),
            "unsupported_claims_count": final.get("unsupported_claims_count", 0),
            "grounding": final.get("grounding", {}),
        },
        "escalated": final.get("escalated", False),
        "escalation_reason": final.get("escalation_reason"),
        "decision_id": final.get("decision_id"),
    }
    notice = final.get("notice")
    if not notice:
        for v in sorted_views:
            if v.get("notice"):
                notice = v["notice"]
                break
    if notice:
        res_template["notice"] = notice
    recalled_ids = [m["id"] for v in sorted_views for m in v["recall"]["memories"]]
    try:
        return _commit_triage_turn(
            is_new_thread=is_new_thread,
            thread_id=thread_id,
            namespace=namespace,
            agents=agents,
            message=clean_message,
            merged=merged,
            recalled_ids=recalled_ids,
            decision_id=final["decision_id"],
            confidence=final.get("confidence", "High"),
            escalated=bool(final.get("escalated", False)),
            escalation_reason=final.get("escalation_reason"),
            risks=final.get("risks", ""),
            telemetry=telemetry,
            res_template=res_template,
            eff_tenant=eff_tenant,
            eff_created_by=eff_created_by,
            eff_created_uid=eff_created_uid,
        )
    except Exception as db_err:
        raise PersistenceError("Could not persist the triage turn") from db_err


if __name__ == "__main__":
    # ponytail self-check: the joint turn is written to the pair, and to neither private side.
    import tempfile
    from pathlib import Path
    from app.core.config import settings
    from app.db import database

    _tmp = tempfile.TemporaryDirectory()
    settings.DB_PATH = Path(_tmp.name) / "triage_selfcheck.db"
    database.init_db(force=True)

    res = run_triage(["pr", "branding"], "never concede on price when Nebius cuts rates")
    assert res["namespace"] == "triage:branding+pr", res["namespace"]   # sorted, not as asked
    assert [v["agent"] for v in res["views"]] == ["pr", "branding"]     # attributed, as asked
    assert store.list_memories("triage:branding+pr"), "joint memory not written"
    assert not store.list_memories(store.agent_ns("branding")), "leaked into branding"
    assert not store.list_memories(store.agent_ns("pr")), "leaked into pr"
    print("triage.py self-check OK:", res["answer"][:90])
