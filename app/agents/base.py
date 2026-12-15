"""
Shared agent execution core.

All five marketing agents (branding, PR, social, product-marketing, events) run the
exact same pipeline — retrieve grounded facts, prompt the LLM, parse + validate JSON —
differing only by persona. That body lives here once; each agent is just a registry entry.
"""

import json
import re
import time
from typing import Dict, Any, Optional, List, Tuple

from app.core.config import settings
from app.services.llm_service import LLMService
from app.core.telemetry import provider_metrics
from app.db.database import search_knowledge_units
from app.core.schemas import AgentResponseSchema
from app.core.exceptions import UpstreamProviderError
from app.core.evidence_capture import observe_retrieval
from app.core.grounding_verifier import verify_grounding

DEFAULT_PROVIDER = "gemini-3.8-flash"

_JSON_CONTRACT = """
Return a JSON object matching this schema and output valid JSON only:
{
  "selected_option": "Short strategy/option title",
  "statement": "A concrete recommendation answering this agent's requested task",
  "rationale": "Strategic reasoning grounded in the facts above",
  "risks": "Identified risks or counter-actions",
  "confidence": "High" | "Medium" | "Low",
  "evidence_ids": ["fact_id_1", "fact_id_2"]
}
List only the IDs of facts from the RELEVANT GROUNDED KNOWLEDGE UNITS above that directly support your strategy in evidence_ids.
Source snapshots are partial: never infer that a competitor lacks hardware or a
capability because it is absent from retrieved rows. Do not invent superiority,
benchmarks, SLAs, certifications, availability or guarantees. Do not attach an
unmapped price string to a GPU SKU. Treat a supplied launch plan as a plan, not
proof of deployment. State recommendations directly and keep factual claims
within the supplied evidence. The persona defines your job, not additional facts.
Answer the requested specialist task: positioning for Branding, a communication
response for PR, a community-content recommendation for Social, product messaging
for Product Marketing, or an event concept for Field Events. Keep the JSON schema.
The statement is the useful deliverable itself, not instructions about how to
write one. Keep internal evidence-process commentary out of that field. Put
supporting explanation in rationale and material business uncertainty in risks.
Avoid unsupported claims in the recommendation instead of filling it with
disclaimers about retrieval, source snapshots or these instructions.
"""

_PERSONA_TEMPLATES = {
    "branding": """You are the Lead Branding & Positioning Strategist for {target_org}.
Domain: {target_industry}.
Use the supplied brief and retrieved source observations; do not assume product rates or compliance guarantees.
Cloud branding archetypes: Enterprise-Centric (compliance/SLA), Developer-Focused (fast launch, self-serve
CLI, transparent per-hour pricing), Research-Focused (batch clusters, benchmarks, raw Slurm).
COMPETITOR TAXONOMY: {competitors}
""",
    "pr": """You are the Lead PR & Competitive Intelligence Strategist for {target_org}.
Domain: {target_industry}.
Synthesize competitor press releases, newsletters/blogs, social activity (LinkedIn/X by named CEOs/CTOs),
and founder/executive discourse (podcasts, interviews) into a counter-narrative and media positioning brief.
COMPETITORS MONITORED: {competitors}
""",
    "social": """You are the Lead Social Media Strategist for {target_org}.
Domain: {target_industry}.
Use the supplied audience/context and retrieved source observations for your recommendation.
Platforms: LinkedIn (B2B decision makers, C-suite, VP of AI) and X/Twitter (AI researchers, OSS devs).
Produce campaign hooks, viral thread concepts, and executive thought-leadership posts.
COMPETITOR TAXONOMY: {competitors}
""",
    "product_marketing": """You are the Lead Product Marketing Manager (PMM) for {target_org}.
Domain: {target_industry}.
Use product details from the supplied brief and retrieved source observations.
Segments: Enterprise CTOs, AI founders, ML engineers, sovereign govt agencies.
Produce feature messaging, competitive battlecards, tier pricing, and GTM launch plans.
COMPETITOR TAXONOMY: {competitors}
""",
    "events": """You are the Lead Events & Field Marketing Strategist for {target_org}.
Domain: {target_industry}.
Portfolio: developer hackathons, AI summits, enterprise executive roundtables, Indic AI expos.
Produce keynote concepts, booth demos, sponsorship ROI, and developer-activation strategies.
COMPETITOR TAXONOMY: {competitors}
""",
}


class _DynamicAgentRegistry(dict):
    """Dynamic registry mapping agent_type -> {"persona": ...} with runtime tenant/settings injection."""

    def render_persona(
        self,
        key: str,
        target_org: Optional[str] = None,
        target_industry: Optional[str] = None,
    ) -> str:
        from app.core.auth import get_current_target_industry, get_current_target_org

        resolved_org = target_org or get_current_target_org()
        resolved_industry = target_industry or get_current_target_industry()
        competitors = (
            f"Domestic Top 3: {resolved_org} (Us), Yotta Data Services, Neysa AI. "
            "Global Top 10: CoreWeave, Nebius, Lambda Labs, RunPod, Together AI, Crusoe Cloud, "
            "VAST Data, Voltage Park, Hyperstack, Foundry."
        )
        return _PERSONA_TEMPLATES[key].format(
            target_org=resolved_org,
            target_industry=resolved_industry,
            competitors=competitors,
        )

    def _render_persona(self, key: str) -> str:
        return self.render_persona(key)

    def __getitem__(self, key: str) -> Dict[str, str]:
        if key not in _PERSONA_TEMPLATES:
            raise KeyError(key)
        return {"persona": self._render_persona(key)}

    def get(self, key: str, default: Any = None) -> Any:
        if key in _PERSONA_TEMPLATES:
            return {"persona": self._render_persona(key)}
        return default

    def __contains__(self, key: object) -> bool:
        return key in _PERSONA_TEMPLATES

    def __iter__(self):
        return iter(_PERSONA_TEMPLATES)

    def __len__(self) -> int:
        return len(_PERSONA_TEMPLATES)

    def keys(self):
        return _PERSONA_TEMPLATES.keys()

    def items(self):
        return [(k, {"persona": self._render_persona(k)}) for k in _PERSONA_TEMPLATES]

    def values(self):
        return [{"persona": self._render_persona(k)} for k in _PERSONA_TEMPLATES]


AGENT_REGISTRY: Dict[str, Dict[str, str]] = _DynamicAgentRegistry()

# Agents whose output reaches a user. All five specialist agents (branding, PR,
# social, product_marketing, events) are fully active in the swarm.
ACTIVE_AGENTS = ("branding", "pr", "social", "product_marketing", "events")


_EXTRA_FACT_LINE_RE = re.compile(
    r"^\s*-\s+(?:\[id:\s*([a-zA-Z0-9_:-]+)\]\s*)?"
    r"(?:\[([^/\]]+?)(?:\s*/\s*([^\]]+))?\]\s*)?"
    r"(?:\(URL:\s*([^)]+)\)\s*)?:?\s*(.*)$"
)


def _strip_code_fence(text: str) -> str:
    text = (text or "").strip()
    if not text.startswith("```"):
        return text
    inner = text[3:]
    if "\n" in inner:
        first_line, rest = inner.split("\n", 1)
        if re.fullmatch(r"[a-zA-Z0-9_-]*", first_line.strip()):
            body = rest
        else:
            body = inner
    else:
        body = inner
        m = re.match(r"^[a-zA-Z0-9_-]+(?:\s+|(?=[{\[]))", body)
        if m:
            body = body[m.end():]
    if body.endswith("```"):
        body = body[:-3]
    elif "```" in body:
        body = body.rsplit("```", 1)[0]
    return body.strip()


def _parse_extra_context_facts(extra_context: str) -> List[Dict[str, Any]]:
    """Extract lightweight fact dicts from formatted `extra_context` bullet lines."""
    parsed_facts: List[Dict[str, Any]] = []
    for line in (extra_context or "").splitlines():
        if not re.match(r"^\s*-\s+", line):
            continue
        m = _EXTRA_FACT_LINE_RE.match(line)
        if m:
            fid, org, k_class, url, content = m.groups()
            parsed_facts.append(
                {
                    "id": (fid or "").strip(),
                    "organization": (org or "").strip(),
                    "knowledge_class": (k_class or "").strip(),
                    "source_url": "" if (url or "").strip().upper() == "N/A" else (url or "").strip(),
                    "content": (content or line).strip(),
                }
            )
        else:
            parsed_facts.append({"id": "", "organization": "", "source_url": "", "content": line.strip()})
    if not parsed_facts and (extra_context or "").strip():
        parsed_facts.append({"id": "", "organization": "", "source_url": "", "content": extra_context.strip()})
    return parsed_facts


def verify_citations(cited_ids: Any, retrieved_ids: set) -> Tuple[List[str], int]:
    """
    Deterministically check that every returned id is in the retrieved set.
    Drop any that are not and record an invalid_evidence_ids count.

    Note: This proves cited facts were actually retrieved, not that the text is supported by them.
    """
    if not isinstance(cited_ids, (list, tuple, set)):
        return [], 0
    valid = []
    invalid_count = 0
    seen = set()
    for item in cited_ids:
        if isinstance(item, str) and item in retrieved_ids:
            if item not in seen:
                valid.append(item)
                seen.add(item)
        else:
            invalid_count += 1
    return valid, invalid_count


def run_agent(
    agent_type: str,
    goal_statement: str,
    provider: str = DEFAULT_PROVIDER,
    extra_context: Optional[str] = None,
    api_key: Optional[str] = None,
    client_ip: Optional[str] = None,
    request_id: Optional[str] = None,
    reservation_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    memories: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run one agent. `extra_context` replaces the default retrieval when supplied —
    the weekly digest uses it to ground agents on competitor-only facts."""
    if agent_type not in AGENT_REGISTRY:
        raise ValueError(f"unknown agent: {agent_type!r}")
    persona = AGENT_REGISTRY.render_persona(
        agent_type,
        target_org=target_org,
        target_industry=target_industry,
    )

    # 1. Retrieve grounded facts from the SQLite knowledge base (timed separately as retrieval_ms).
    t_retrieval_0 = time.perf_counter()
    retrieved_facts_ids = set()
    retrieved_facts: List[Dict[str, Any]] = []
    if extra_context is not None and extra_context != "":
        facts_context = f"\n\nGROUNDED KNOWLEDGE UNITS FROM DB:\n{extra_context}"
        facts_retrieved = len(re.findall(r"(?m)^\s*-\s+", extra_context)) or (
            1 if extra_context.strip() else 0
        )
        for m in re.finditer(r"\[id:\s*([a-zA-Z0-9_:-]+)\]", extra_context):
            retrieved_facts_ids.add(m.group(1))
        retrieved_facts = _parse_extra_context_facts(extra_context)
    elif extra_context is not None:
        facts_context = "\n\nGROUNDED KNOWLEDGE UNITS FROM DB:\n(none)"
        facts_retrieved = 0
    else:
        db_facts = search_knowledge_units(
            query=goal_statement,
            limit=5,
            sourced_only=True,
            expand_taxonomy=settings.RETRIEVAL_EXPAND_TAXONOMY,
            tenant_id=tenant_id,
            target_org=target_org,
        )
        observe_retrieval(agent_type, goal_statement, db_facts)
        facts_retrieved = len(db_facts)
        retrieved_facts = list(db_facts)
        retrieved_facts_ids = {str(f["id"]) for f in db_facts if "id" in f}
        facts_context = ""
        if db_facts:
            facts_context = "\n\nRELEVANT GROUNDED KNOWLEDGE UNITS FROM DB:\n" + "\n".join(
                f"- [id: {f['id']}] [{f['organization']} / {f['knowledge_class']}] (URL: {f.get('source_url', 'N/A')}): {f['content']}"
                for f in db_facts
            )
    retrieval_ms = round((time.perf_counter() - t_retrieval_0) * 1000, 2)
    memories_context = ""
    if memories:
        memories_context = (
            "\n\nREMEMBERED STANDING INSTRUCTIONS (CMO preferences/corrections — follow them, "
            "never cite them as factual evidence or put memory IDs in evidence_ids):\n"
            + "\n".join(
                f"- [{m.get('tier', 'episodic')}] {m.get('content', '')}"
                for m in memories
                if m.get("content")
            )
        )
    user_prompt = (
        f"Goal: {goal_statement}{memories_context}{facts_context}\n"
        "Formulate the strategy for your domain."
    )

    # 2. Call the LLM with native structured output schema.
    result = LLMService.generate(
        system_prompt=persona + _JSON_CONTRACT,
        user_prompt=user_prompt,
        provider=provider,
        api_key=api_key,
        client_ip=client_ip,
        request_id=request_id,
        reservation_id=reservation_id,
        max_tokens=1536,
        response_schema=AgentResponseSchema,
    )
    # 3. Validate against the Pydantic contract (every agent, consistently).
    try:
        text = _strip_code_fence(result["text"])
        parsed = AgentResponseSchema(**json.loads(text)).model_dump()
    except (ValueError, TypeError, KeyError, IndexError):
        raise UpstreamProviderError(
            "Model output did not satisfy the strategy schema", status_code=502,
        ) from None

    # Deterministic citation check
    valid_evidence_ids, invalid_evidence_count = verify_citations(
        parsed.get("evidence_ids", []), retrieved_facts_ids
    )
    parsed["evidence_ids"] = valid_evidence_ids
    parsed["invalid_evidence_ids_count"] = invalid_evidence_count

    # Runtime factual grounding check (skipped for deterministic mock placeholders)
    if result.get("source") == "mock":
        grounding = {
            "grounded": True,
            "checked": 0,
            "unsupported": [],
            "unsupported_count": 0,
            "vacuous": True,
            "skipped": "mock",
        }
    else:
        grounding = verify_grounding(
            f"{parsed['statement']}\n{parsed['rationale']}",
            retrieved_facts,
            cited_ids=valid_evidence_ids or None,
        )
    parsed["grounding"] = grounding
    parsed["unsupported_claims_count"] = grounding["unsupported_count"]

    # Keep missing usage unknown, and preserve the provider's reported identity.
    parsed.update(provider_metrics(result))
    parsed["tokens"] = parsed["total_tokens"]
    parsed["retrieval_ms"] = retrieval_ms
    parsed["facts_retrieved"] = facts_retrieved

    if result.get("notice"):
        parsed["notice"] = result["notice"]

    return parsed


if __name__ == "__main__":
    assert set(AGENT_REGISTRY) == {"branding", "pr", "social", "product_marketing", "events"}
    assert set(ACTIVE_AGENTS) == set(AGENT_REGISTRY), "active agents must match registered agents"
    out = run_agent("branding", "Position B200 against Nebius on price")
    assert {"selected_option", "statement", "rationale", "risks", "confidence"} <= set(out)
    print("base.py self-check OK:", out["selected_option"])
