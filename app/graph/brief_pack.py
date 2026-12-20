"""Cross-agent grounded brief pack builder for Social & Content Studio (Phase 4, Item 059).

Enforces strict memory isolation: pulls ONLY ratified `decisions` rows for the tenant,
joint `triage:*` memories where `social` is a participant, and optional stateless PMM,
Branding, or PR lenses computed strictly over grounded L0/`verified_internal` facts —
never reading private `agent:branding`, `agent:pr`, `agent:product_marketing`, or
`agent:events` memories.
"""

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from app.agents.base import AGENT_REGISTRY
from app.core.auth import get_current_tenant_id
from app.core.social_schemas import BriefPackLensSchema, BriefPackSchema
from app.core.telemetry import provider_metrics
from app.db.database import get_all_decisions
from app.memory import store
from app.services.llm_service import LLMService

_ALLOWED_LENS_AGENTS = frozenset({"branding", "product_marketing", "pr"})


class _LensOutputSchema(BaseModel):
    angle: str = Field(..., min_length=1, max_length=600)
    evidence_ids: List[str] = Field(default_factory=list)


def _relevant_ratified_decisions(
    goal: str,
    tenant_id: str,
    limit: int = 3,
) -> List[Dict[str, Any]]:
    terms = set(store.keywords(goal or ""))
    rows = get_all_decisions(limit=50, tenant_id=tenant_id, include_result=False)
    ratified = [d for d in rows if d.get("review_status") == "approved"]
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for d in ratified:
        blob = f"{d.get('goal_statement', '')} {d.get('selected_option', '')} {d.get('rationale', '')}".lower()
        hits = sum(1 for t in terms if re.search(rf"\b{re.escape(t)}\b", blob))
        scored.append((hits, d))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {
            "id": d["id"],
            "selected_option": d.get("selected_option", ""),
            "rationale": (d.get("rationale") or "")[:300],
            "confidence": d.get("confidence", "High"),
            "evidence_ids": list(d.get("evidence_ids") or []),
        }
        for _, d in scored[:limit]
    ]


def _joint_triage_social_notes(
    goal: str,
    tenant_id: str,
    limit: int = 4,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    allowed = store.readable_namespaces("social", tenant_id=tenant_id)
    # Never read private specialist agent:* namespaces; only joint triage spaces with social.
    joint_ns = [
        ns for ns in allowed
        if ns.startswith("triage:") and "social" in store.ns_members(ns)
    ]
    if not joint_ns:
        return [], allowed
    memories = store.search_memories(joint_ns, query=goal, limit=limit, tenant_id=tenant_id)
    notes = [
        {
            "id": m["id"],
            "namespace": m["namespace"],
            "tier": m.get("tier", "episodic"),
            "content": m.get("content", ""),
        }
        for m in memories
    ]
    return notes, allowed


def _deterministic_lens_angle(agent_type: str, facts: Sequence[Dict[str, Any]]) -> BriefPackLensSchema:
    role_hints = {
        "branding": "Positioning & archetype framing",
        "product_marketing": "Product capabilities, SKUs & buyer value",
        "pr": "External proof points, competitors & policy posture",
    }
    top_facts = list(facts[:3])
    if top_facts:
        snippet = "; ".join(f"[{f['id']}] {f.get('organization', '')}: {f.get('content', '')[:120]}" for f in top_facts)
    else:
        snippet = "No grounded corpus facts available for this angle."
    return BriefPackLensSchema(
        agent_type=agent_type,
        angle=f"{role_hints[agent_type]}: {snippet}",
        evidence_ids=[f["id"] for f in top_facts],
    )


def build_cross_agent_brief_pack(
    goal: str,
    facts: Sequence[Dict[str, Any]],
    *,
    lenses: Iterable[str] = ("branding", "product_marketing"),
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    provider: Optional[str] = None,
    request_id: Optional[str] = None,
    reservation_id: Optional[str] = None,
    use_llm_lenses: bool = False,
    calls_budget: int = 0,
) -> Tuple[BriefPackSchema, List[Dict[str, Any]]]:
    """Assemble ratified decisions, joint triage notes, and stateless corpus lenses for Social."""
    eff_tenant = tenant_id or get_current_tenant_id()
    ratified = _relevant_ratified_decisions(goal, eff_tenant)
    joint_notes, allowed_ns = _joint_triage_social_notes(goal, eff_tenant)

    # Hard check: no non-social agent:* namespace ever enters the readable scope here.
    for ns in allowed_ns:
        if ns.startswith("agent:") and ns != "agent:social":
            raise AssertionError(f"Unexpected private namespace in social scope: {ns}")

    fact_list = list(facts or [])
    valid_ids = {f["id"] for f in fact_list if f.get("id")}
    req_lenses: List[str] = []
    for name in lenses:
        cleaned = (name or "").strip().lower()
        if cleaned in _ALLOWED_LENS_AGENTS and cleaned not in req_lenses:
            req_lenses.append(cleaned)

    specialist_lenses: List[BriefPackLensSchema] = []
    telemetries: List[Dict[str, Any]] = []
    remaining = max(0, int(calls_budget))
    fact_block = "\n".join(
        f"- [id: {f['id']}] ({f.get('organization', '')} | {f.get('knowledge_class', '')}) {f.get('content', '')}"
        for f in fact_list[:10]
    )

    for agent_name in req_lenses:
        if use_llm_lenses and remaining > 0 and fact_list:
            remaining -= 1
            sys_prompt = AGENT_REGISTRY.render_persona(
                agent_name,
                target_org=target_org,
                target_industry=target_industry,
            ) + "\nProvide ONE concise strategic angle (max 90 words) strictly using the supplied facts. Output JSON matching the schema."
            user_prompt = f"Goal: {goal}\n\nFacts (corpus only, no private memories):\n{fact_block}"
            res = LLMService.generate(
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                provider=provider,
                request_id=request_id,
                reservation_id=reservation_id,
                temperature=0.2,
                max_tokens=260,
                response_schema=_LensOutputSchema,
            )
            telemetries.append(provider_metrics(res))
            if res.get("source") != "mock" and res.get("text"):
                try:
                    raw = json.loads(res["text"])
                    parsed = _LensOutputSchema.model_validate(raw)
                    ids = [eid for eid in parsed.evidence_ids if eid in valid_ids]
                    specialist_lenses.append(
                        BriefPackLensSchema(
                            agent_type=agent_name,
                            angle=parsed.angle,
                            evidence_ids=ids,
                        )
                    )
                    continue
                except Exception:
                    pass
        specialist_lenses.append(_deterministic_lens_angle(agent_name, fact_list))

    pack = BriefPackSchema(
        ratified_decisions=ratified,
        joint_triage_notes=joint_notes,
        specialist_lenses=specialist_lenses,
        private_memory_accessed=False,
    )
    return pack, telemetries
