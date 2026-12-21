"""
Per-agent conversation layer (Phase 9, M9.3) — design_doc.md §9.8.

Until now `/api/run` was a stateless one-shot: a form in, one JSON verdict out, and
`SwarmState.messages` was initialised to `[]` and never written. This is the layer that
makes "click an agent and talk to *that* agent and its memory" true.

    START -> recall -> respond -> remember -> END

- **recall** loads the thread's prior turns, then retrieves from two clearly separated
  sources: the agent's own memory scope (shared ∪ own private ∪ own joint — never
  another agent's) and the grounded corpus (crawler-sourced rows only).
- **respond** answers in prose as that agent's persona.
- **remember** persists the agent turn and runs the user's message past the promotion
  gate. The reply is not a candidate for memory; only the user's message is.

Recall is **visible**: every reply reports which memories and which sourced facts it
drew on. That follows Claude's memory design (explicit, inspectable recall) over
ChatGPT's silent always-on injection — for a product whose output a CMO has to defend,
being able to see where a recommendation came from is a governance feature, and it is
consistent with the escalation gate already in the supervisor graph.

ponytail: a three-node linear graph rather than a plain function, for two concrete
reasons — each node becomes its own span in LangSmith/LangFuse (the observability the
Option 1 migration was for, and chat is where the agents will actually be used), and
M9.5's /triage bridge fans these same nodes out across two agents.
"""

import logging
import time
from typing import TypedDict, List, Dict, Any, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END

from app.core.config import settings
from app.core.evidence_capture import observe_retrieval
from app.core.governance import evaluate_governance
from app.core.metrics import metrics_registry
from app.core.otel import capture_context, current_trace_id, otel_context_scope
from app.core.primitives import new_id
from app.agents.base import AGENT_REGISTRY, DEFAULT_PROVIDER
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
from app.core.telemetry import provider_metrics, persistence_metrics
from app.memory import gate, graph, store
from app.services.langfuse_service import build_tracing_callbacks
from app.services.llm_service import LLMService, current_quota_reservation, llm_api_key_scope, runtime_from_config

log = logging.getLogger(__name__)

_HISTORY_TURNS = 12   # ponytail: fixed window. Summarise older turns only if threads get long.
_MEMORY_RECALL = 6
_FACT_RECALL = 5
_GRAPH_RECALL = 3     # extra memories reached by traversal rather than by keyword
_GRAPH_DEPTH = 2      # memory -> entity -> related entity -> memory

def _chat_contract(target_org: Optional[str] = None) -> str:
    from app.core.auth import get_current_target_org

    org = target_org or get_current_target_org()
    return f"""
You are in a live conversation with the CMO of {org}. Reply in plain prose — no JSON,
no headings, no bullet lists unless you are asked for one. Be direct and specific; two to five
sentences unless the question genuinely needs more.

Your context comes from two sources and they are NOT equal:
- GROUNDED FACTS are crawled competitor intelligence carrying real source URLs. Name the
  organisation when you use one. Never invent a price, date, number or URL that is not there.
- REMEMBERED NOTES are things this CMO told you in earlier sessions. They are standing
  instructions about how to work — not facts about the world, and not to be cited as evidence.

If neither gives you what you need, say so plainly instead of filling the gap.
"""


class ChatState(TypedDict, total=False):
    agent_type: str
    namespace: str       # where memory is WRITTEN (agent:x for solo, triage:a+b in M9.5)
    thread_id: str
    message: str
    provider: str
    request_id: Optional[str]
    tenant_id: Optional[str]
    target_org: Optional[str]
    target_industry: Optional[str]
    created_by: Optional[str]
    created_by_user_id: Optional[str]
    audience_persona: Optional[str]
    content_type: Optional[str]
    save_standing_rule: Optional[bool]
    persona_rules: List[Dict[str, Any]]
    notice: Optional[str]
    telemetry: Dict[str, Any]
    retrieval_ms: float
    user_turn_id: str
    history: List[Dict[str, Any]]
    memories: List[Dict[str, Any]]
    facts: List[Dict[str, Any]]
    graph_paths: List[Dict[str, Any]]
    reply: str
    memory_verdict: Dict[str, Any]
    confidence: str
    risks: str
    grounding: Dict[str, Any]
    unsupported_claims_count: int
    escalated: bool
    escalation_reason: Optional[str]
    decision_id: str
    _defer_persist: bool
    _new_thread: bool


# --- Context blocks ---------------------------------------------------------------

def _memory_block(memories: List[Dict[str, Any]]) -> str:
    if not memories:
        return "REMEMBERED NOTES: none yet — this is an early session."
    return "REMEMBERED NOTES (standing instructions from the CMO):\n" + "\n".join(
        f"- [{m['tier']}] {m['content']}" for m in memories
    )


def _facts_block(facts: List[Dict[str, Any]]) -> str:
    if not facts:
        return "GROUNDED FACTS: none matched this question."
    return "GROUNDED FACTS (crawled, sourced):\n" + "\n".join(
        f"- [{f['organization']}] (URL: {f.get('source_url') or 'N/A'}): {f['content'][:300]}"
        for f in facts
    )


def _condense_older_turns(turns: List[Dict[str, Any]], max_chars: int = 2000) -> str:
    """Condense historical turns into a bounded concise background context summary."""
    condensed_items = []
    for idx, t in enumerate(turns, start=1):
        turn_num = t.get("turn_number", idx)
        role_label = "CMO" if t.get("role") == "user" else "YOU"
        content = (t.get("content") or "").strip().replace("\n", " ")
        if len(content) > 150:
            content = content[:147] + "..."
        condensed_items.append(f"Turn {turn_num} [{role_label}]: {content}")
    joined = "\n".join(condensed_items)
    if len(joined) > max_chars and len(condensed_items) > 15:
        head = "\n".join(condensed_items[:5])
        tail = "\n".join(condensed_items[-10:])
        omitted = len(condensed_items) - 15
        joined = f"{head}\n... [{omitted} older turns omitted for brevity] ...\n{tail}"
    return joined


def _history_block(history: List[Dict[str, Any]]) -> str:
    if not history:
        return ""
    if len(history) <= _HISTORY_TURNS:
        lines = "\n".join(
            f"{'CMO' if t.get('role') == 'user' else 'YOU'}: {t.get('content', '')}" for t in history
        )
        return f"\nCONVERSATION SO FAR:\n{lines}\n"

    # History exceeds 12 turns: partition into older turns (1..N-12) and active window (N-11..N)
    older_turns = history[:-_HISTORY_TURNS]
    active_turns = history[-_HISTORY_TURNS:]

    first_turn_num = older_turns[0].get("turn_number", 1)
    last_turn_num = older_turns[-1].get("turn_number", len(older_turns))

    condensed_summary = _condense_older_turns(older_turns)
    bg_block = (
        f"<background_context>\n"
        f"Summary of prior conversation (Turns {first_turn_num} to {last_turn_num}):\n"
        f"{condensed_summary}\n"
        f"</background_context>"
    )
    active_lines = "\n".join(
        f"{'CMO' if t.get('role') == 'user' else 'YOU'}: {t.get('content', '')}" for t in active_turns
    )
    return f"\n{bg_block}\n\nACTIVE CONVERSATION (Recent 12 turns):\n{active_lines}\n"


# --- Nodes ------------------------------------------------------------------------

def recall_scoped_memories(
    agent_type: str,
    query: str,
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Recall memories strictly inside `agent_type`'s readable scope (shared ∪ own private ∪ own joint).

    Shared by solo chat, /triage workers, and /api/run so the isolation boundary is enforced once.
    """
    scope = store.readable_namespaces(agent_type, tenant_id=tenant_id)
    memories = store.search_memories(scope, query, limit=_MEMORY_RECALL, tenant_id=tenant_id)

    # M9.4: keyword recall only finds notes that share wording with the question. The
    # graph finds notes that share *subject matter* — "developer-first tone on H100
    # posts" surfaces for a question about Nebius, because the corpus knows Nebius
    # offers H100. Same scope, so this widens recall without widening access.
    hop = graph.recall_by_graph(scope, query, depth=_GRAPH_DEPTH, limit=_GRAPH_RECALL, tenant_id=tenant_id)
    known = {m["id"] for m in memories}
    extra = [m for m in hop["memory_ids"] if m not in known]
    memories += store.get_memories(extra, scope, tenant_id=tenant_id)
    paths = [p for p in hop["paths"] if p["memory_id"] in set(extra)]
    return {"memories": memories, "graph_paths": paths, "graph_extra_count": len(extra)}


def recall_for(
    agent_type: str,
    message: str,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    preloaded_facts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """What one agent may draw on for one message: its own scope, and nothing else.

    Shared with the /triage bridge (M9.5), where each agent reasons privately before the
    merge. Keeping it in one function means "shared ∪ own private ∪ own joint" is decided
    once — a second copy of this scoping logic is exactly how the two would drift apart.
    """
    mem_recall = recall_scoped_memories(agent_type, message, tenant_id=tenant_id)
    memories = mem_recall["memories"]
    paths = mem_recall["graph_paths"]

    if preloaded_facts is not None:
        facts = list(preloaded_facts)
    else:
        facts = search_knowledge_units(
            query=message,
            limit=_FACT_RECALL,
            sourced_only=True,
            expand_taxonomy=settings.RETRIEVAL_EXPAND_TAXONOMY,
            tenant_id=tenant_id,
            target_org=target_org,
        )
        observe_retrieval(agent_type, message, facts)
    log.info(
        f"[Recall/{agent_type}] {len(memories)} memories ({mem_recall['graph_extra_count']} via graph), "
        f"{len(facts)} facts"
    )
    return {"memories": memories, "facts": facts, "graph_paths": paths}


def _recall(state: ChatState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Load history and retrieve from memory + corpus.

    When `_defer_persist` is True (standard `run_chat`), DB writes are deferred to one
    atomic post-LLM commit so failed provider calls never leave orphan threads/turns.
    """
    with otel_context_scope(config, span_name="chat.recall", attributes={"assay.agent": state.get("agent_type")}):
        t0 = time.perf_counter()
        tid = state.get("tenant_id")
        history = [] if state.get("_new_thread") else store.get_turns(state["thread_id"], tenant_id=tid)
        out: Dict[str, Any] = {
            "history": history,
            **recall_for(state["agent_type"], state["message"], tenant_id=tid, target_org=state.get("target_org")),
        }
        if state["agent_type"] == "social":
            out["persona_rules"] = store.recall_persona_rules(
                "social",
                persona_id=state.get("audience_persona"),
                content_type=state.get("content_type"),
                tenant_id=tid,
                limit=8,
            )
        else:
            out["persona_rules"] = []
        out["retrieval_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if not state.get("_defer_persist"):
            out["user_turn_id"] = store.add_turn(state["thread_id"], "user", state["message"], tenant_id=tid)
        return out


def _fallback_reply(state: ChatState) -> str:
    """Deterministic grounded reply for when the LLM is unavailable.

    Same principle as the M5 digest fallback: degrade to something true, assembled from
    the database, rather than to something invented.
    """
    facts, memories = state.get("facts", []), state.get("memories", [])
    parts = [
        f"On \"{state['message'][:120]}\" I can work from "
        f"{len(facts)} sourced fact(s) and {len(memories)} remembered note(s)."
    ]
    if facts:
        parts.append("Grounded: " + "; ".join(
            f"{f['organization']} — {f['content'][:140]}" for f in facts[:3]
        ))
    if memories:
        parts.append("Remembered: " + "; ".join(m["content"][:120] for m in memories[:3]))
    parts.append("(LLM synthesis is unavailable, so this is assembled directly from the "
                 "knowledge base rather than written.)")
    return " ".join(parts)


def _respond(state: ChatState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="chat.respond", attributes={"assay.agent": state.get("agent_type")}):
        agent_type = state["agent_type"]
        req_id, res_id = runtime_from_config(config)
        persona = AGENT_REGISTRY.render_persona(
            agent_type,
            target_org=state.get("target_org"),
            target_industry=state.get("target_industry"),
        )
        if agent_type == "social" and (state.get("audience_persona") or state.get("persona_rules")):
            from app.agents.personas import render_persona_directive, resolve_persona

            rule_texts = [r["content"] for r in (state.get("persona_rules") or []) if r.get("content")]
            if state.get("audience_persona"):
                p_profile = resolve_persona(state["audience_persona"])
                persona += "\n" + render_persona_directive(p_profile, standing_rules=rule_texts)
            elif rule_texts:
                persona += "\nStanding user voice rules:\n" + "\n".join(f"- {r}" for r in rule_texts)
            if state.get("content_type"):
                persona += f"\nTarget deliverable format: {state['content_type']}"
        user_prompt = (
            f"{_memory_block(state.get('memories', []))}\n\n"
            f"{_facts_block(state.get('facts', []))}\n"
            f"{_history_block(state.get('history', []))}\n"
            f"CMO's message: {state['message']}"
        )
        result = LLMService.generate(
            system_prompt=persona + _chat_contract(state.get("target_org")),
            user_prompt=user_prompt,
            provider=state.get("provider", DEFAULT_PROVIDER),
            request_id=req_id or state.get("request_id"),
            reservation_id=res_id,
            temperature=0.5,
            max_tokens=900,
        )
        notice = result.get("notice")
        if result.get("source") == "mock":
            return {
                "reply": _fallback_reply(state),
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
        reply_text = result.get("text", "").strip()
        if not reply_text:
            raise UpstreamProviderError("Model returned no chat answer")
        grounding = verify_grounding(reply_text, state.get("facts", []))
        metrics_registry.record_grounding(
            "chat",
            grounded=bool(grounding.get("grounded", True)),
            rejected_claims=int(grounding.get("unsupported_count", 0) or 0),
        )
        resp: Dict[str, Any] = {
            "reply": reply_text,
            "confidence": "High",
            "telemetry": provider_metrics(result),
            "grounding": grounding,
            "unsupported_claims_count": grounding["unsupported_count"],
        }
        if notice:
            resp["notice"] = notice
        return resp


def _remember(state: ChatState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Persist the agent turn, then run the CMO's message past the promotion gate.

    When `_defer_persist` is True, `run_chat()` commits thread + turns + memory + decision
    atomically after generation succeeds.
    """
    with otel_context_scope(config, span_name="chat.remember"):
        if state.get("_defer_persist"):
            return {}
        tid = state.get("tenant_id")
        store.add_turn(
            state["thread_id"], "agent", state["reply"],
            recalled_ids=[m["id"] for m in state.get("memories", [])],
            tenant_id=tid,
        )
        verdict = gate.admit(
            state["namespace"], "user", state["message"], turn_id=state.get("user_turn_id", ""),
            tenant_id=tid,
        )
        return {"memory_verdict": verdict}


def _governance_check(
    confidence: str,
    message: str,
    reply: str,
    risks: str = "",
    unsupported_claims_count: int = 0,
) -> Tuple[bool, Optional[str]]:
    """Human-in-the-loop gate delegating to shared app.core.governance.evaluate_governance."""
    return evaluate_governance(
        confidence,
        texts=(message, reply),
        risks=risks,
        unsupported_claims_count=unsupported_claims_count,
    )


def _governance(state: ChatState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """CMO governance gate + decision persistence for chat."""
    with otel_context_scope(config, span_name="chat.governance"):
        confidence = state.get("confidence", "High")
        risks = state.get("risks", "")
        message = state.get("message", "")
        reply = state.get("reply", "")
        unsupported_claims_count = int(state.get("unsupported_claims_count", 0) or 0)
        escalated, reason = _governance_check(
            confidence, message, reply, risks, unsupported_claims_count=unsupported_claims_count
        )
        record_id = new_id()
        if not state.get("_defer_persist"):
            agent_type = state.get("agent_type", "branding")
            telemetry = provider_metrics(state.get("telemetry", {}))
            telemetry["retrieval_ms"] = state.get("retrieval_ms", 0.0)
            source = f"langgraph:chat:{agent_type}:{telemetry['model']}"
            try:
                save_decision(
                    decision_id=record_id,
                    goal_statement=message,
                    selected_option=f"Chat Turn ({agent_type})",
                    **persistence_metrics(telemetry),
                    confidence=confidence,
                    escalated=escalated,
                    reasoning_source=source,
                    rationale=reply[:500] if reply else f"Chat consultation with {agent_type}",
                    risks=risks or "None identified",
                    escalation_reason=reason,
                    tenant_id=state.get("tenant_id"),
                    created_by=state.get("created_by"),
                    created_by_user_id=state.get("created_by_user_id"),
                )
            except Exception as db_err:
                raise PersistenceError("Could not persist the chat decision") from db_err
        return {
            "escalated": escalated,
            "escalation_reason": reason,
            "decision_id": record_id,
            "confidence": confidence,
            "risks": risks,
        }


def _build_chat_graph():
    builder = StateGraph(ChatState)
    builder.add_node("recall", _recall)
    builder.add_node("respond", _respond)
    builder.add_node("governance", _governance)
    builder.add_node("remember", _remember)
    builder.add_edge(START, "recall")
    builder.add_edge("recall", "respond")
    builder.add_edge("respond", "governance")
    builder.add_edge("governance", "remember")
    builder.add_edge("remember", END)
    return builder.compile()


_CHAT_GRAPH = _build_chat_graph()


# --- Public entry point -----------------------------------------------------------

@retry_on_locked()
def _commit_chat_turn(
    *,
    is_new_thread: bool,
    thread_id: str,
    namespace: str,
    agent_type: str,
    message: str,
    reply: str,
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
    audience_persona: Optional[str] = None,
    content_type: Optional[str] = None,
    save_standing_rule: bool = False,
) -> Dict[str, Any]:
    """Commit new thread (if any), user/agent turns, memory admission, and decision+result_json atomically."""
    init_db()
    conn = get_connection(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if is_new_thread:
            store.create_thread_conn(conn, thread_id, namespace, message, eff_tenant, user_id=eff_created_uid)
        user_turn_id = store.add_turn_conn(conn, thread_id, "user", message, [], eff_tenant=eff_tenant)
        store.add_turn_conn(conn, thread_id, "agent", reply, recalled_ids, eff_tenant=eff_tenant)
        verdict = gate.admit_conn(
            conn,
            namespace,
            "user",
            message,
            turn_id=user_turn_id,
            eff_tenant=eff_tenant,
            user_id=eff_created_uid,
        )
        if save_standing_rule and agent_type == "social":
            rule_id = store.add_standing_rule(
                "social",
                message,
                persona_id=audience_persona,
                content_type=content_type,
                role="user",
                tenant_id=eff_tenant,
                user_id=eff_created_uid,
                source_turn_id=user_turn_id,
                conn=conn,
            )
            verdict = {**verdict, "standing_rule_id": rule_id}
        res = {**res_template, "memory": verdict}
        save_decision_conn(
            conn,
            decision_id=decision_id,
            goal_statement=message,
            selected_option=f"Chat Turn ({agent_type})",
            **persistence_metrics(telemetry),
            confidence=confidence,
            escalated=escalated,
            reasoning_source=f"langgraph:chat:{agent_type}:{telemetry['model']}",
            rationale=reply[:500] if reply else f"Chat consultation with {agent_type}",
            risks=risks or "None identified",
            escalation_reason=escalation_reason,
            workflow_type="chat",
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


def run_chat(
    agent_type: str,
    message: str,
    thread_id: Optional[str] = None,
    provider: str = DEFAULT_PROVIDER,
    namespace: Optional[str] = None,
    api_key: Optional[str] = None,
    client_ip: Optional[str] = None,
    request_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
    audience_persona: Optional[str] = None,
    content_type: Optional[str] = None,
    save_standing_rule: bool = False,
) -> Dict[str, Any]:
    """One conversational turn with one agent. Creates the thread on first message."""
    from app.core.auth import resolve_execution_scope

    if agent_type not in AGENT_REGISTRY:
        raise ValueError(f"unknown agent: {agent_type!r}")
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
    namespace = namespace or store.agent_ns(agent_type, tenant_id=eff_tenant)
    if namespace not in store.readable_namespaces(agent_type, tenant_id=eff_tenant):
        raise ValueError("namespace is not readable by the selected agent")
    is_new_thread = False
    if thread_id:
        thread = store.get_thread(thread_id, tenant_id=eff_tenant)
        if thread is None:
            raise ValueError(f"unknown thread: {thread_id!r}")
        if thread["namespace"] != namespace:
            raise ValueError("thread does not belong to the selected agent namespace")
    else:
        thread_id = new_id()
        is_new_thread = True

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
        graph_name="chat",
        tenant_id=eff_tenant,
    )
    if callbacks:
        config["callbacks"] = callbacks
    t0 = time.perf_counter()
    with llm_api_key_scope(api_key):
        final = _CHAT_GRAPH.invoke({
            "agent_type": agent_type,
            "namespace": namespace,
            "thread_id": thread_id,
            "message": clean_message,
            "provider": provider,
            "request_id": request_id,
            "tenant_id": eff_tenant,
            "target_org": eff_org,
            "target_industry": eff_industry,
            "created_by": eff_created_by,
            "created_by_user_id": eff_created_uid,
            "audience_persona": audience_persona,
            "content_type": content_type,
            "save_standing_rule": bool(save_standing_rule),
            "_defer_persist": True,
            "_new_thread": is_new_thread,
        }, config=config)
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    telemetry = provider_metrics(final.get("telemetry", {}))
    telemetry["retrieval_ms"] = final.get("retrieval_ms", 0.0)
    telemetry["request_id"] = telemetry.get("request_id") or request_id
    telemetry["trace_id"] = telemetry.get("trace_id") or active_trace
    if telemetry.get("total_wall_ms") is None:
        telemetry["total_wall_ms"] = wall_ms
    reply = final.get("reply", "")
    recalled_memories = final.get("memories", [])
    res_template: Dict[str, Any] = {
        "success": True,
        "agent": agent_type,
        "namespace": namespace,
        "thread_id": thread_id,
        "reply": reply,
        "metrics": {**telemetry, "calls": [telemetry]},
        # Visible recall: what this answer was actually built from.
        "recall": {
            "memories": [
                {"id": m["id"], "tier": m["tier"], "namespace": m["namespace"], "content": m["content"]}
                for m in recalled_memories
            ],
            "facts": [
                {"organization": f["organization"], "knowledge_class": f["knowledge_class"],
                 "content": f["content"][:300], "source_url": f.get("source_url")}
                for f in final.get("facts", [])
            ],
            # How the graph reached what keyword search would have missed. A readable
            # path ("Nebius > H100 > mem:...") is auditable in a way a score is not.
            "graph": final.get("graph_paths", []),
        },
        # What the turn taught the agent, and why — populated atomically inside _commit_chat_turn.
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
    if final.get("notice"):
        res_template["notice"] = final["notice"]
    try:
        return _commit_chat_turn(
            is_new_thread=is_new_thread,
            thread_id=thread_id,
            namespace=namespace,
            agent_type=agent_type,
            message=clean_message,
            reply=reply,
            recalled_ids=[m["id"] for m in recalled_memories],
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
            audience_persona=audience_persona,
            content_type=content_type,
            save_standing_rule=bool(save_standing_rule),
        )
    except Exception as db_err:
        raise PersistenceError("Could not persist the chat turn") from db_err


if __name__ == "__main__":
    # ponytail self-check: memory survives across turns, and only the CMO's words become memory.
    import tempfile
    from pathlib import Path
    from app.core.config import settings
    from app.db import database

    _tmp = tempfile.TemporaryDirectory()
    settings.DB_PATH = Path(_tmp.name) / "chat_selfcheck.db"
    database.init_db(force=True)

    first = run_chat("branding", "never frame our B200 pricing as a price war")
    assert first["memory"]["admitted"] and first["memory"]["category"] == "correction", first

    second = run_chat("branding", "how should we answer the Nebius price cut?",
                      thread_id=first["thread_id"])
    assert any("price war" in m["content"] for m in second["recall"]["memories"]), second["recall"]

    # The PR agent must not see any of it.
    other = run_chat("pr", "how should we answer the Nebius price cut?")
    assert not any("price war" in m["content"] for m in other["recall"]["memories"]), other
    print("chat.py self-check OK:", second["reply"][:90])
