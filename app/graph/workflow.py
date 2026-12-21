"""
Swarm Workflow Engine — a real LangGraph StateGraph (Milestone 5, Option 1).

Topology (supervisor pattern):

    START -> supervisor --(conditional route on active_agent)--> {branding|pr|social
             |product_marketing|events} -> governance -> END

The five worker nodes are generated from app.agents.base.AGENT_REGISTRY, so each
shows up as a distinct node in the LangSmith / LangFuse trace while sharing one
implementation (run_agent). Governance is a first-class node: it runs the CMO
escalation gate and persists the decision.

Observability:
- LangSmith: automatic. Set LANGSMITH_TRACING=true and LANGSMITH_API_KEY in the env;
  langgraph emits to it with zero code here.
- LangFuse: set LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY (+ LANGFUSE_HOST) and a
  CallbackHandler is attached per run. Absent keys -> no handler, no error.

ponytail: supervisor routes deterministically off the caller-supplied agent_type
(no LLM hop — there is nothing to decide for a single-agent request). The swarm
upgrade path (agents handing off to each other via Command(goto=...)) lands only
when a request must fan out across agents, e.g. the M5 CMO digest.
"""

import logging
import time
from typing import Dict, Any, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END

from app.agents.base import run_agent, AGENT_REGISTRY, DEFAULT_PROVIDER
from app.core.governance import evaluate_governance
from app.core.metrics import metrics_registry
from app.core.otel import capture_context, current_trace_id, otel_context_scope
from app.graph.chat import recall_scoped_memories
from app.graph.state import SwarmState
from app.db.database import save_decision
from app.services.langfuse_service import build_tracing_callbacks
from app.services.llm_service import current_quota_reservation, llm_api_key_scope, runtime_from_config
from app.core.telemetry import provider_metrics, persistence_metrics
from app.core.primitives import new_id
from app.core.exceptions import PersistenceError

log = logging.getLogger(__name__)


def _governance_check(
    confidence: str,
    risks: str = "",
    goal_statement: str = "",
    statement: str = "",
    rationale: str = "",
    invalid_evidence_ids_count: int = 0,
    unsupported_claims_count: int = 0,
) -> Tuple[bool, Optional[str]]:
    """Human-in-the-loop gate delegating to shared app.core.governance.evaluate_governance."""
    return evaluate_governance(
        confidence,
        texts=(goal_statement, statement, rationale),
        risks=risks,
        invalid_evidence_ids_count=invalid_evidence_ids_count,
        unsupported_claims_count=unsupported_claims_count,
    )


# --- Graph nodes -----------------------------------------------------------------

def _supervisor(state: SwarmState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Normalize the requested agent and hand off. Rejects unknown agents explicitly."""
    with otel_context_scope(config, span_name="workflow.supervisor"):
        active = (state.get("active_agent") or "branding").lower().strip()
        if active not in AGENT_REGISTRY:
            raise ValueError(f"unknown agent: {active!r}")
        log.info(f"[Supervisor] routing to '{active}' agent node")
        return {"active_agent": active}


def _make_worker(agent_type: str):
    """One worker body per registry entry — distinct traced node, shared implementation."""
    def worker(state: SwarmState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
        with otel_context_scope(config, span_name=f"workflow.{agent_type}", attributes={"assay.agent": agent_type}):
            req_id, res_id = runtime_from_config(config)
            tid = state.get("tenant_id")
            if agent_type == "social" and state.get("social_options") is not None:
                from app.core.social_schemas import SocialOptionsSchema
                from app.graph.social_content import run_social_content

                raw_opts = state.get("social_options") or {}
                opts = SocialOptionsSchema.model_validate(raw_opts)
                studio = run_social_content(
                    goal=state["goal_statement"],
                    content_type=opts.content_type,
                    audience_persona=opts.audience_persona,
                    custom_persona=opts.custom_persona.model_dump() if opts.custom_persona else None,
                    quality_mode=opts.quality_mode,
                    hitl_mode="post_hoc",
                    provider=state.get("provider", DEFAULT_PROVIDER),
                    request_id=req_id or state.get("request_id"),
                    tenant_id=tid,
                    target_org=state.get("target_org"),
                    target_industry=state.get("target_industry"),
                    created_by=state.get("created_by"),
                    created_by_user_id=state.get("created_by_user_id"),
                    voice_rules=opts.voice_rules.model_dump() if opts.voice_rules else None,
                    inline_briefs=[b.model_dump() for b in opts.inline_briefs],
                    include_cross_agent_lenses=opts.include_cross_agent_lenses,
                    standing_rules=opts.standing_rules,
                    save_standing_rules=opts.save_standing_rules,
                    _defer_persist=True,
                )
                deliv = studio.get("deliverable") or {}
                title = (
                    deliv.get("title")
                    or deliv.get("subject_line")
                    or deliv.get("topic_hook")
                    or deliv.get("hook_before_fold")
                    or f"Social Content ({opts.content_type})"
                )
                statement = (
                    deliv.get("summary")
                    or deliv.get("full_post")
                    or deliv.get("body_markdown")
                    or "\n".join(deliv.get("posts") or [])
                    or title
                )
                ver = studio.get("verification") or {}
                la = ver.get("layer_a") or {}
                gc = la.get("grounding_check") or {}
                cc = la.get("citation_check") or {}
                tel = studio.get("telemetry") or {}
                recalled_mems = store_recall_summary(agent_type, state["goal_statement"], tenant_id=tid)
                return {
                    "telemetry": provider_metrics(tel),
                    "selected_option": str(title)[:180],
                    "positioning_statement": str(statement),
                    "rationale": (studio.get("outline") or {}).get("hook_thesis") or f"Drafted {opts.content_type} for {opts.audience_persona}.",
                    "risks": "; ".join(ver.get("issues") or []) or "None identified",
                    "confidence": studio.get("confidence", "Low"),
                    "notice": studio.get("notice"),
                    "retrieval_ms": float(tel.get("retrieval_ms") or 0.0),
                    "facts_retrieved": int(studio.get("facts_retrieved") or 0),
                    "evidence_ids": list(studio.get("evidence_ids") or []),
                    "invalid_evidence_ids_count": int(cc.get("invalid_count") or 0),
                    "unsupported_claims_count": int(gc.get("unsupported_count") or 0),
                    "grounding": gc,
                    "recalled_memories": recalled_mems,
                    "content_studio": studio,
                }

            recalled = recall_scoped_memories(agent_type, state["goal_statement"], tenant_id=tid)
            memories = recalled["memories"]
            parsed = run_agent(
                agent_type,
                state["goal_statement"],
                provider=state.get("provider", DEFAULT_PROVIDER),
                request_id=req_id or state.get("request_id"),
                reservation_id=res_id,
                tenant_id=tid,
                target_org=state.get("target_org"),
                target_industry=state.get("target_industry"),
                memories=memories,
            )
            gc = parsed.get("grounding") or {}
            if gc and not gc.get("skipped") and not gc.get("vacuous"):
                metrics_registry.record_grounding(
                    "workflow",
                    grounded=bool(gc.get("grounded", True)) and int(parsed.get("invalid_evidence_ids_count", 0) or 0) == 0,
                    rejected_claims=int(parsed.get("unsupported_claims_count", 0) or 0)
                    + int(parsed.get("invalid_evidence_ids_count", 0) or 0),
                )
            return {
                "telemetry": provider_metrics(parsed),
                "selected_option": parsed.get("selected_option"),
                "positioning_statement": parsed.get("statement"),
                "rationale": parsed.get("rationale"),
                "risks": parsed.get("risks"),
                "confidence": parsed.get("confidence", "High"),
                "notice": parsed.get("notice"),
                "retrieval_ms": parsed.get("retrieval_ms", 0.0),
                "facts_retrieved": parsed.get("facts_retrieved", 0),
                "evidence_ids": parsed.get("evidence_ids", []),
                "invalid_evidence_ids_count": parsed.get("invalid_evidence_ids_count", 0),
                "unsupported_claims_count": parsed.get("unsupported_claims_count", 0),
                "grounding": gc,
                "recalled_memories": [
                    {"id": m["id"], "tier": m["tier"], "namespace": m["namespace"], "content": m["content"]}
                    for m in memories
                ],
            }
    worker.__name__ = f"{agent_type}_agent"
    return worker


def store_recall_summary(agent_type: str, query: str, tenant_id: Optional[str] = None) -> list:
    recalled = recall_scoped_memories(agent_type, query, tenant_id=tenant_id)
    return [
        {"id": m["id"], "tier": m["tier"], "namespace": m["namespace"], "content": m["content"]}
        for m in recalled["memories"]
    ]


def _governance(state: SwarmState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """CMO governance gate + decision persistence."""
    with otel_context_scope(config, span_name="workflow.governance"):
        confidence = state.get("confidence", "High")
        risks = state.get("risks", "")
        goal_statement = state.get("goal_statement", "")
        statement = state.get("positioning_statement", "")
        rationale = state.get("rationale", "")
        invalid_evidence_ids_count = int(state.get("invalid_evidence_ids_count", 0) or 0)
        unsupported_claims_count = int(state.get("unsupported_claims_count", 0) or 0)
        escalated, reason = _governance_check(
            confidence,
            risks=risks,
            goal_statement=goal_statement,
            statement=statement,
            rationale=rationale,
            invalid_evidence_ids_count=invalid_evidence_ids_count,
            unsupported_claims_count=unsupported_claims_count,
        )
        record_id = new_id()
        if not state.get("_defer_persist"):
            telemetry = provider_metrics(state.get("telemetry", {}))
            telemetry["retrieval_ms"] = state.get("retrieval_ms", 0.0)
            source = f"langgraph:{state.get('active_agent')}:{telemetry['model']}"
            try:
                save_decision(
                    decision_id=record_id,
                    goal_statement=goal_statement,
                    selected_option=state.get("selected_option") or "Strategy Brief",
                    confidence=confidence,
                    escalated=escalated,
                    reasoning_source=source,
                    rationale=rationale,
                    risks=risks or "None identified",
                    escalation_reason=reason,
                    **persistence_metrics(telemetry),
                    facts_retrieved=state.get("facts_retrieved", 0),
                    evidence_ids=state.get("evidence_ids", []),
                    invalid_evidence_ids_count=invalid_evidence_ids_count,
                    tenant_id=state.get("tenant_id"),
                    created_by=state.get("created_by"),
                    created_by_user_id=state.get("created_by_user_id"),
                )
            except Exception as db_err:
                raise PersistenceError("Could not persist the decision") from db_err
        return {"escalated": escalated, "escalation_reason": reason, "decision_id": record_id}


def _build_graph():
    builder = StateGraph(SwarmState)
    builder.add_node("supervisor", _supervisor)
    for agent_type in AGENT_REGISTRY:
        builder.add_node(agent_type, _make_worker(agent_type))
    builder.add_node("governance", _governance)

    builder.add_edge(START, "supervisor")
    builder.add_conditional_edges(
        "supervisor", lambda s: s["active_agent"], {at: at for at in AGENT_REGISTRY}
    )
    for agent_type in AGENT_REGISTRY:
        builder.add_edge(agent_type, "governance")
    builder.add_edge("governance", END)
    return builder.compile()


# Compiled once — the graph is stateless and reusable across requests.
_GRAPH = _build_graph()


class SwarmWorkflowEngine:
    """Public entry point. Same signature/response as the old router; now graph-backed."""

    graph = _GRAPH  # exposed for tests / visualization (graph.get_graph().draw_mermaid())

    def run(
        self,
        goal_statement: str,
        agent_type: str = "branding",
        provider: str = DEFAULT_PROVIDER,
        api_key: Optional[str] = None,
        client_ip: Optional[str] = None,
        request_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        target_org: Optional[str] = None,
        target_industry: Optional[str] = None,
        created_by: Optional[str] = None,
        created_by_user_id: Optional[str] = None,
        social_options: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        from app.core.auth import resolve_execution_scope

        eff_tenant, eff_org, eff_industry, eff_created_by, eff_created_uid = resolve_execution_scope(
            tenant_id=tenant_id,
            target_org=target_org,
            target_industry=target_industry,
            created_by=created_by,
            created_by_user_id=created_by_user_id,
        )

        initial: SwarmState = {
            "goal_statement": goal_statement,
            "active_agent": agent_type,
            "provider": provider,
            "messages": [],
            "knowledge_units": [],
            "request_id": request_id,
            "tenant_id": eff_tenant,
            "target_org": eff_org,
            "target_industry": eff_industry,
            "created_by": eff_created_by,
            "created_by_user_id": eff_created_uid,
            "social_options": social_options,
            "_defer_persist": True,
        }
        active_trace = current_trace_id()
        config: Dict[str, Any] = {
            "configurable": {
                "request_id": request_id,
                "reservation_id": current_quota_reservation(),
                "otel_context": capture_context(),
            }
        }
        callbacks = build_tracing_callbacks(
            request_id=request_id,
            trace_id=active_trace,
            graph_name="workflow",
            tenant_id=eff_tenant,
        )
        if callbacks:
            config["callbacks"] = callbacks

        t0 = time.perf_counter()
        with llm_api_key_scope(api_key):
            final = _GRAPH.invoke(initial, config=config)
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        selected_option = final.get("selected_option") or "Strategy Brief"
        confidence = final.get("confidence") or "High"
        active = final.get("active_agent", agent_type)
        telemetry = provider_metrics(final.get("telemetry", {}))
        telemetry["retrieval_ms"] = final.get("retrieval_ms", 0.0)
        telemetry["request_id"] = telemetry.get("request_id") or request_id
        telemetry["trace_id"] = telemetry.get("trace_id") or active_trace
        if telemetry.get("total_wall_ms") is None:
            telemetry["total_wall_ms"] = wall_ms
        decision_payload = {
            "id": final.get("decision_id"),
            "selected_option": selected_option,
            "confidence": confidence,
            "escalated": final.get("escalated", False),
            "escalation_reason": final.get("escalation_reason"),
            "reasoning_source": f"langgraph:{active}:{telemetry['model']}",
            "rationale": final.get("rationale") or "",
            "risks": final.get("risks") or "",
            **telemetry,
            "facts_retrieved": final.get("facts_retrieved", 0),
            "evidence_ids": final.get("evidence_ids", []),
            "invalid_evidence_ids_count": final.get("invalid_evidence_ids_count", 0),
            "unsupported_claims_count": final.get("unsupported_claims_count", 0),
        }
        res = {
            "success": True,
            "positioning": {
                "statement": final.get("positioning_statement") or "",
                "differentiation_basis": "Sovereign Neo-Cloud Platform",
                "state": "ACTIVE",
            },
            "decision": decision_payload,
            "metrics": {
                **telemetry,
                "facts_retrieved": decision_payload["facts_retrieved"],
                "evidence_ids": decision_payload["evidence_ids"],
                "invalid_evidence_ids_count": decision_payload["invalid_evidence_ids_count"],
                "unsupported_claims_count": decision_payload["unsupported_claims_count"],
            },
            "grounding": final.get("grounding", {}),
            "knowledge_units": [
                {
                    "class": "fact",
                    "confidence": confidence.lower(),
                    "content": f"{active} agent decision: {selected_option}",
                }
            ],
        }
        if final.get("notice"):
            res["notice"] = final["notice"]
        if final.get("content_studio") is not None:
            res["content_studio"] = final["content_studio"]
        res["goalStatement"] = goal_statement
        try:
            save_decision(
                decision_id=final["decision_id"],
                goal_statement=goal_statement,
                selected_option=selected_option,
                confidence=confidence,
                escalated=bool(final.get("escalated", False)),
                reasoning_source=decision_payload["reasoning_source"],
                rationale=decision_payload["rationale"],
                risks=decision_payload["risks"] or "None identified",
                escalation_reason=final.get("escalation_reason"),
                workflow_type="run",
                result=res,
                **persistence_metrics(telemetry),
                facts_retrieved=decision_payload["facts_retrieved"],
                evidence_ids=decision_payload["evidence_ids"],
                invalid_evidence_ids_count=decision_payload["invalid_evidence_ids_count"],
                tenant_id=eff_tenant,
                created_by=eff_created_by,
                created_by_user_id=eff_created_uid,
            )
        except Exception as db_err:
            raise PersistenceError("Could not persist the decision") from db_err
        return res


swarm_engine = SwarmWorkflowEngine()


if __name__ == "__main__":
    # ponytail self-check: graph compiles, routes to the named agent, governance runs.
    out = swarm_engine.run("Position B200 against Nebius on price", agent_type="pr")
    assert out["success"] and out["decision"]["id"], out
    assert out["decision"]["reasoning_source"].startswith("langgraph:pr:"), out
    # Escalation gate is exercised directly (mock LLM output is neither low-conf nor high-risk).
    assert _governance_check("Low", "")[0] is True
    assert _governance_check("High", "possible lawsuit")[0] is True
    assert _governance_check("High", "ordinary market risk")[0] is False
    print("workflow.py self-check OK:", out["decision"]["selected_option"])
