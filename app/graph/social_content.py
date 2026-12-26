"""Stateful, audience-adaptive, writer-critic LangGraph Content Studio (Phase 4, Items 060-064).

Topology:
    START -> classify_and_brief -> outline_or_plan -> draft -> verify_and_critique
          --(revise if failed & iter < max_revisions & calls_remaining > 0)--> draft
          -> governance --(human feedback revise)--> draft
          -> remember -> END

Compiled with SqliteSaver (`app.db.checkpointer.get_checkpointer()`) for durable
mid-graph `interrupt()` / `Command(resume=...)` human-in-the-loop review.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, TypedDict
from urllib.parse import urlsplit

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.agents.base import DEFAULT_PROVIDER, _strip_code_fence, verify_citations
from app.agents.personas import render_persona_directive, resolve_persona
from app.core.auth import resolve_execution_scope
from app.core.config import settings
from app.core.evidence_capture import observe_retrieval
from app.core.exceptions import PersistenceError
from app.core.governance import evaluate_governance
from app.core.grounding_verifier import verify_grounding
from app.core.metrics import metrics_registry
from app.core.otel import capture_context, current_trace_id, otel_context_scope
from app.core.primitives import new_id, now_iso
from app.core.social_schemas import (
    AudiencePersonaProfile,
    BriefPackSchema,
    ContentOutlineSchema,
    ContentType,
    DELIVERABLE_SCHEMA_BY_TYPE,
    DeliverableUnion,
    HitlMode,
    LayerAResultSchema,
    LayerBCritiqueSchema,
    OutlineSectionSchema,
    PersonaId,
    QualityMode,
    RevisionStepSchema,
    SocialContentResponseSchema,
    VerificationReportSchema,
    VoiceRulesSchema,
)
from app.core.telemetry import aggregate_metrics, persistence_metrics, provider_metrics
from app.db.checkpointer import checkpoint_exists, get_checkpointer, scoped_thread_id, sqlite_checkpoint_scope
from app.db.database import get_connection, safe_rollback, save_decision_conn, search_knowledge_units
from app.graph.brief_pack import build_cross_agent_brief_pack
from app.memory import store
from app.services.langfuse_service import build_tracing_callbacks
from app.services.llm_service import (
    LLMService,
    current_quota_reservation,
    llm_api_key_scope,
    redact_credentials,
    runtime_from_config,
)

log = logging.getLogger(__name__)

_DELIVERABLE_ADAPTER = TypeAdapter(DeliverableUnion)

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]+")
_EMBARGO_MARKERS = (
    "[embargo",
    "do not publish",
    "confidential internal",
)
_PROMO_SUPERLATIVES = (
    "#1",
    "guaranteed",
    "100% risk-free",
    "unbeatable",
    "best in the world",
)
_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF]",
    flags=re.UNICODE,
)

QUALITY_BUDGETS: Dict[str, Dict[str, Any]] = {
    "fast": {
        "fan_out": 2,
        "max_calls": 2,
        "run_outline": False,
        "run_llm_lenses": False,
        "run_layer_b_critic": False,
        "max_revisions": 1,
        "lens_max_tokens": 220,
        "outline_max_tokens": 500,
        "draft_max_tokens": 1400,
        "critic_max_tokens": 500,
    },
    "standard": {
        "fan_out": 5,
        "max_calls": 5,
        "run_outline": True,
        "run_llm_lenses": False,
        "run_layer_b_critic": True,
        "max_revisions": 1,
        "lens_max_tokens": 260,
        "outline_max_tokens": 700,
        "draft_max_tokens": 2200,
        "critic_max_tokens": 600,
    },
    "thorough": {
        "fan_out": 8,
        "max_calls": 8,
        "run_outline": True,
        "run_llm_lenses": True,
        "run_layer_b_critic": True,
        "max_revisions": 2,
        "lens_max_tokens": 300,
        "outline_max_tokens": 900,
        "draft_max_tokens": 3200,
        "critic_max_tokens": 700,
    },
}

_FORMAT_WORD_TARGETS = {
    "blog_technical": 1000,
    "blog_promotional": 700,
    "email_promotional": 170,
    "social_linkedin": 180,
    "social_x_thread": 160,
}

_FORMAT_SPECS = {
    "blog_technical": "800-2000 words in body_markdown with >=1 H1 ('# '), >=2 H2 ('## '), and a fenced code/architecture block (```).",
    "blog_promotional": "500-1200 words in body_markdown, >=2 value_pillars, zero ungrounded superlatives (#1, guaranteed, unbeatable, 100% risk-free, best in the world).",
    "email_promotional": "subject_line 10-60 chars, preheader 35-110 chars, body_markdown 100-300 words, valid http(s) cta_url, and {{unsubscribe_url}} in unsubscribe_footer.",
    "social_linkedin": "hook_before_fold <210 chars, full_post <=3000 chars, non-empty cta.",
    "social_x_thread": "2-10 posts, each post 1-280 chars.",
}


class SocialContentState(TypedDict, total=False):
    # Never store api_key or client_ip inside graph state (checkpointed & traced).
    goal: str
    content_type: ContentType
    audience_persona: PersonaId
    custom_persona: Optional[Dict[str, Any]]
    quality_mode: QualityMode
    hitl_mode: HitlMode
    thread_id: str
    is_new_thread: bool
    provider: str
    request_id: Optional[str]
    tenant_id: str
    target_org: str
    target_industry: str
    created_by: Optional[str]
    created_by_user_id: Optional[str]
    voice_rules: Optional[Dict[str, Any]]
    inline_briefs: List[Dict[str, Any]]
    include_cross_agent_lenses: List[str]
    standing_rules: List[str]
    save_standing_rules: bool
    _defer_persist: bool

    # Runtime derived state
    persona_profile: Dict[str, Any]
    active_standing_rules: List[str]
    recalled_rule_ids: List[str]
    recalled_memories: List[Dict[str, Any]]
    facts: List[Dict[str, Any]]
    brief_pack: Dict[str, Any]
    outline: Optional[Dict[str, Any]]
    deliverable: Optional[Dict[str, Any]]
    verification: Dict[str, Any]
    revisions: List[Dict[str, Any]]
    iteration: int
    calls_used: int
    calls_remaining: int
    max_revisions: int
    critique_feedback: List[str]
    last_source: str
    confidence: str
    notice: Optional[str]
    telemetry_calls: List[Dict[str, Any]]
    retrieval_ms: float
    decision_id: str
    escalated: bool
    escalation_reason: Optional[str]
    review_required: bool
    human_review_completed: bool
    human_approved: Optional[bool]
    human_feedback: str
    human_reviewer: Optional[str]
    human_reviewer_user_id: Optional[str]
    human_revisions_used: int
    human_max_extra_revisions: int
    route_after_verify: str
    route_after_governance: str


def _strip_zw(text: str) -> str:
    return _ZERO_WIDTH_RE.sub("", text or "")


def _word_count(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def _valid_http_url(value: str) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urlsplit(value.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.hostname)
    except ValueError:
        return False


def _phrase_in_text(phrase: str, text_lower: str) -> bool:
    cleaned = _strip_zw(phrase).strip().lower()
    if not cleaned:
        return False
    if cleaned.startswith("#"):
        return re.search(rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])", text_lower) is not None
    return re.search(rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])", text_lower) is not None


def rendered_deliverable_text(deliverable: BaseModel) -> str:
    """Flatten a typed deliverable into the full customer-facing text for grounding/voice checks."""
    d = deliverable.model_dump()
    ctype = d["content_type"]
    if ctype == "blog_technical":
        return "\n\n".join([d["title"], d["summary"], d["body_markdown"], d["architecture_or_code_block"], d["cta"]])
    if ctype == "blog_promotional":
        return "\n\n".join([d["title"], d["summary"], d["body_markdown"], *d["value_pillars"], d["cta"]])
    if ctype == "email_promotional":
        return "\n\n".join([
            d["subject_line"], d["preheader"], d["greeting"],
            d["body_markdown"], d["cta_label"], d["unsubscribe_footer"],
        ])
    if ctype == "social_linkedin":
        return "\n\n".join([d["hook_before_fold"], d["full_post"], " ".join(d.get("hashtags", [])), d["cta"]])
    if ctype == "social_x_thread":
        return "\n\n".join([d["topic_hook"], *d["posts"], d["cta"]])
    return json.dumps(d)


def verify_deliverable_layer_a(
    deliverable: BaseModel,
    facts: Sequence[Dict[str, Any]],
    persona_profile: AudiencePersonaProfile,
    voice_rules: Optional[VoiceRulesSchema] = None,
    target_org: Optional[str] = None,
) -> LayerAResultSchema:
    """Deterministic zero-LLM verification: citations, boundary-aware grounding, channel craft, embargo/voice."""
    fact_list = list(facts or [])
    retrieved_ids = {f["id"] for f in fact_list if f.get("id")}
    valid_ids, invalid_count = verify_citations(deliverable.evidence_ids, retrieved_ids)

    raw_text = rendered_deliverable_text(deliverable)
    clean_text = _strip_zw(raw_text)
    low_text = clean_text.lower()

    # Check every factual claim against retrieved facts; when valid citations exist also verify cited support.
    grounding = verify_grounding(
        clean_text,
        fact_list,
        cited_ids=valid_ids if valid_ids else None,
    )

    channel_violations: List[str] = []
    embargo_or_voice: List[str] = []
    d = deliverable.model_dump()
    ctype = d["content_type"]

    if ctype == "blog_technical":
        wc = _word_count(d["body_markdown"])
        if wc < 800 or wc > 2000:
            channel_violations.append(f"Technical blog body word count {wc} outside 800-2000 range")
        if not re.search(r"^#\s+\S", d["body_markdown"], re.MULTILINE):
            channel_violations.append("Technical blog requires at least 1 H1 ('# ') heading")
        h2_count = len(re.findall(r"^##\s+\S", d["body_markdown"], re.MULTILINE))
        if h2_count < 2:
            channel_violations.append(f"Technical blog requires >=2 H2 ('## ') headings (found {h2_count})")
        if "```" not in d["architecture_or_code_block"] and "```" not in d["body_markdown"]:
            channel_violations.append("Technical blog requires a fenced code or architecture block (```)")
    elif ctype == "blog_promotional":
        wc = _word_count(d["body_markdown"])
        if wc < 500 or wc > 1200:
            channel_violations.append(f"Promotional blog body word count {wc} outside 500-1200 range")
        if len(d.get("value_pillars") or []) < 2:
            channel_violations.append("Promotional blog requires at least 2 value_pillars")
        for sup in _PROMO_SUPERLATIVES:
            if _phrase_in_text(sup, low_text):
                channel_violations.append(f"Ungrounded promotional superlative detected: {sup!r}")
    elif ctype == "email_promotional":
        subj_len = len(d["subject_line"].strip())
        pre_len = len(d["preheader"].strip())
        body_wc = _word_count(d["body_markdown"])
        if subj_len < 10 or subj_len > 60:
            channel_violations.append(f"Email subject_line length {subj_len} outside 10-60 chars")
        if pre_len < 35 or pre_len > 110:
            channel_violations.append(f"Email preheader length {pre_len} outside 35-110 chars")
        if body_wc < 100 or body_wc > 300:
            channel_violations.append(f"Email body word count {body_wc} outside 100-300 range")
        if not d["cta_label"].strip():
            channel_violations.append("Email requires non-empty cta_label")
        if not _valid_http_url(d["cta_url"]):
            channel_violations.append("Email cta_url must be a valid http(s) URL")
        if "{{unsubscribe_url}}" not in d["unsubscribe_footer"]:
            channel_violations.append("Email unsubscribe_footer must include {{unsubscribe_url}}")
    elif ctype == "social_linkedin":
        if len(d["hook_before_fold"]) >= 210:
            channel_violations.append(f"LinkedIn hook_before_fold must be <210 chars (got {len(d['hook_before_fold'])})")
        if len(d["full_post"]) > 3000:
            channel_violations.append(f"LinkedIn full_post exceeds 3000 chars (got {len(d['full_post'])})")
        if not d["cta"].strip():
            channel_violations.append("LinkedIn post requires non-empty cta")
    elif ctype == "social_x_thread":
        posts = d.get("posts") or []
        if len(posts) < 2 or len(posts) > 10:
            channel_violations.append(f"X thread requires 2-10 posts (got {len(posts)})")
        for idx, post in enumerate(posts, start=1):
            if not post.strip():
                channel_violations.append(f"X thread post {idx} is empty")
            elif len(post) > 280:
                channel_violations.append(f"X thread post {idx} exceeds 280 chars (got {len(post)})")

    for marker in _EMBARGO_MARKERS:
        if marker in low_text:
            embargo_or_voice.append(f"Embargo/confidential marker detected: {marker!r}")

    for phrase in persona_profile.forbidden_phrases:
        if _phrase_in_text(phrase, low_text):
            embargo_or_voice.append(f"Forbidden persona phrase detected: {phrase!r}")

    if voice_rules is not None:
        for term in voice_rules.banned_terms:
            if _phrase_in_text(term, low_text):
                embargo_or_voice.append(f"Banned voice term detected: {term!r}")
        for req in voice_rules.required_terms:
            if req.strip() and not _phrase_in_text(req, low_text):
                embargo_or_voice.append(f"Missing required voice term: {req!r}")
        bangs = clean_text.count("!")
        if bangs > voice_rules.max_exclamation_marks:
            embargo_or_voice.append(
                f"Exclamation count {bangs} exceeds max_exclamation_marks ({voice_rules.max_exclamation_marks})"
            )
        if not voice_rules.allow_emojis and _EMOJI_RE.search(clean_text):
            embargo_or_voice.append("Emojis are disallowed by voice_rules")

    passed = (
        invalid_count == 0
        and grounding.get("unsupported_count", 0) == 0
        and not channel_violations
        and not embargo_or_voice
    )
    return LayerAResultSchema(
        passed=passed,
        citation_check={"valid_ids": valid_ids, "invalid_count": invalid_count},
        grounding_check=grounding,
        channel_violations=channel_violations,
        embargo_or_voice_violations=embargo_or_voice,
    )


def _deterministic_outline(
    goal: str,
    content_type: ContentType,
    persona: AudiencePersonaProfile,
    facts: Sequence[Dict[str, Any]],
) -> ContentOutlineSchema:
    top = list(facts[:3])
    eids = [f["id"] for f in top if f.get("id")]
    return ContentOutlineSchema(
        hook_thesis=f"Address {goal[:180]} for {persona.label} using only verified observations.",
        sections=[
            OutlineSectionSchema(
                heading="Context & Verified Landscape",
                key_point="Anchor the reader on retrieved evidence without extrapolation.",
                evidence_ids=eids[:2],
            ),
            OutlineSectionSchema(
                heading="Decision Criteria & Trade-Offs",
                key_point=f"Speak to {persona.label} concerns with {persona.proof_density} proof.",
                evidence_ids=eids,
            ),
        ],
        objection_rebuttals=list(persona.anticipated_objections[:2]),
        cta_strategy=persona.cta_style,
        target_word_count=_FORMAT_WORD_TARGETS[content_type],
    )


def _pad_grounded_prose(
    base_paragraphs: List[str],
    target_min_words: int,
    persona: AudiencePersonaProfile,
) -> str:
    """Pad deterministic mock blogs with neutral qualitative evaluation guidance (zero invented facts)."""
    qualitative_notes = [
        f"Teams evaluating infrastructure options for the {persona.label} function benefit from documenting reproducible workload requirements before committing to long-term capacity contracts.",
        "Start by separating observed source statements from open operational questions so reviewers can inspect every assumption independently during architecture reviews.",
        "Record baseline configuration details, deployment constraints, and operational runbooks alongside procurement criteria to keep engineering and leadership aligned on scope.",
        "During pilot evaluations, focus on repeatability across clean test environments rather than extrapolating performance or cost figures that were not directly supplied.",
        "Maintain explicit sign-off checkpoints whenever messaging touches security posture, compliance obligations, or comparative claims referencing external providers.",
        "Reviewers should verify each published sentence traces back to approved source observations while keeping unconfirmed details flagged for human follow-up.",
        "Treat snapshot observations as point-in-time context that warrants periodic re-verification before reuse in customer-facing launches, press briefs, or technical documentation.",
        "Structured handoffs between strategy, systems engineering, and executive review reduce last-minute rewrites and help teams preserve consistent terminology across channels.",
        "When drafting follow-up assets for adjacent audiences, preserve the same underlying evidence records while adapting structure, pacing, and call-to-action specificity.",
        "Clear ownership of review notes, voice guardrails, and approved messaging angles ensures future campaigns build on verified decisions rather than unreviewed drafts.",
        "Consistent formatting standards—clear headings, scoped summaries, and explicit next steps—make technical and executive briefs easier to audit prior to distribution.",
        "Document unresolved questions directly in the governance log so stakeholders can resolve missing evidence before promoting a draft into external publication.",
    ]
    out = list(base_paragraphs)
    idx = 0
    while _word_count("\n\n".join(out)) < target_min_words and idx < 40:
        out.append(qualitative_notes[idx % len(qualitative_notes)])
        idx += 1
    return "\n\n".join(out)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "content-brief").lower()).strip("-")
    return slug[:80] or "content-brief"


def _build_mock_deliverable(
    goal: str,
    content_type: ContentType,
    persona: AudiencePersonaProfile,
    facts: Sequence[Dict[str, Any]],
    outline: ContentOutlineSchema,
    target_org: str,
) -> BaseModel:
    """Build an honest (confidence='Low'), format-compliant draft strictly from supplied facts."""
    evidence_ids = [f["id"] for f in facts[:3] if f.get("id")]
    # Keep factual snippets verbatim and neutral (avoid injecting org names paired with other orgs' specs).
    fact_lines = [
        f"- ({f.get('organization', 'Source')}) {f.get('content', '').strip()[:220]}"
        for f in facts[:3]
        if f.get("content")
    ]
    if not fact_lines:
        fact_lines = ["- No retrieved observations matched this request; confirm facts before publishing."]

    clean_goal = re.sub(r"\s+", " ", (goal or "").strip()).rstrip("!")[:120]
    if verify_grounding(clean_goal, list(facts or [])).get("unsupported_count", 0) > 0:
        clean_goal = "the requested evaluation topic"
    cta = f"{persona.cta_style}."
    slug = _slugify(clean_goal)

    if content_type == "blog_technical":
        code_block = "```bash\n# Verify source evidence before publishing\necho \"Review attached observations\"\n```"
        body = _pad_grounded_prose(
            [
                f"# {clean_goal}",
                "## Operational Context",
                f"This technical draft prepares an evidence-based briefing for {persona.label} teams at {target_org}.",
                "\n".join(fact_lines),
                "## Architecture & Verification Checklist",
                f"Focus evaluation around: {outline.cta_strategy}.",
                code_block,
                "## Evaluation Methodology",
                "Validate workload assumptions in an isolated staging environment and attach approved source documentation prior to publication.",
            ],
            target_min_words=830,
            persona=persona,
        )
        return DELIVERABLE_SCHEMA_BY_TYPE[content_type](
            title=f"Technical Brief: {clean_goal}"[:180],
            slug=slug,
            summary=f"Evidence-scoped technical overview for {persona.label} teams evaluating {clean_goal[:90]}."[:400],
            body_markdown=body,
            architecture_or_code_block=code_block,
            cta=cta[:300],
            confidence="Low",
            evidence_ids=evidence_ids,
        )

    if content_type == "blog_promotional":
        body = _pad_grounded_prose(
            [
                f"# {clean_goal}",
                "## Why Teams Evaluate This Now",
                f"Drafted for {persona.label} leaders reviewing verified landscape signals grounded strictly in supplied observations.",
                "\n".join(fact_lines),
                "## Practical Next Steps",
                f"Recommended action: {persona.cta_style}.",
            ],
            target_min_words=530,
            persona=persona,
        )
        return DELIVERABLE_SCHEMA_BY_TYPE[content_type](
            title=f"Executive Brief: {clean_goal}"[:180],
            slug=slug,
            summary=f"Evidence-backed launch brief prepared for {persona.label} decision makers."[:400],
            body_markdown=body,
            value_pillars=[
                "Evidence-scoped messaging with explicit source tracking",
                "Audience-tailored framing aligned to review criteria",
            ],
            cta=cta[:300],
            confidence="Low",
            evidence_ids=evidence_ids,
        )

    if content_type == "email_promotional":
        subject = f"Briefing for {persona.label.split('/')[0].strip()}"[:55]
        if len(subject) < 10:
            subject = f"Verified briefing: {clean_goal}"[:55]
        preheader = f"Evidence-backed notes tailored for {persona.label} evaluation teams."[:105]
        if len(preheader) < 35:
            preheader = "Evidence-backed notes tailored for your infrastructure evaluation team."
        body = _pad_grounded_prose(
            [
                f"Here is an evidence-backed note prepared for {persona.label} teams reviewing {clean_goal}.",
                "\n".join(fact_lines),
                f"Next step: {persona.cta_style}.",
            ],
            target_min_words=115,
            persona=persona,
        )
        return DELIVERABLE_SCHEMA_BY_TYPE[content_type](
            subject_line=subject,
            preheader=preheader,
            greeting="Hello,",
            body_markdown=body,
            cta_label="Review brief",
            cta_url="https://example.com/briefing",
            unsubscribe_footer="Update preferences or unsubscribe: {{unsubscribe_url}}",
            confidence="Low",
            evidence_ids=evidence_ids,
        )

    if content_type == "social_linkedin":
        hook = f"Evaluating {clean_goal[:90]}? Here is what the verified observations support."[:200]
        full_post = f"{hook}\n\n" + "\n".join(fact_lines) + f"\n\n{cta}"
        return DELIVERABLE_SCHEMA_BY_TYPE[content_type](
            hook_before_fold=hook,
            full_post=full_post[:2950],
            hashtags=["#AIInfrastructure", "#Engineering"],
            cta=cta[:300],
            confidence="Low",
            evidence_ids=evidence_ids,
        )

    # social_x_thread
    topic_hook = f"1/ Grounded notes on {clean_goal[:110]} for {persona.label} teams:"[:275]
    posts = [topic_hook]
    for idx, line in enumerate(fact_lines[:2], start=2):
        posts.append(f"{idx}/ {line.lstrip('- ')}"[:275])
    posts.append(f"{len(posts) + 1}/ {cta}"[:275])
    return DELIVERABLE_SCHEMA_BY_TYPE[content_type](
        topic_hook=topic_hook,
        posts=posts[:10],
        cta=cta[:275],
        confidence="Low",
        evidence_ids=evidence_ids,
    )


def _format_facts_block(facts: Sequence[Dict[str, Any]]) -> str:
    if not facts:
        return "No grounded facts retrieved. Do not invent numbers, prices, SKUs, certifications, or URLs."
    return "\n".join(
        f"- [id: {f['id']}] ({f.get('organization', '')} | {f.get('knowledge_class', '')} | {f.get('source_url') or 'N/A'}) {f.get('content', '')}"
        for f in facts
    )


def _parse_schema(raw_text: str, schema_cls: type[BaseModel]) -> BaseModel:
    cleaned = _strip_code_fence(raw_text)
    data = json.loads(cleaned)
    return schema_cls.model_validate(data)


def _safe_persona(state: SocialContentState) -> AudiencePersonaProfile:
    return AudiencePersonaProfile.model_validate(state["persona_profile"])


def _safe_voice_rules(state: SocialContentState) -> Optional[VoiceRulesSchema]:
    raw = state.get("voice_rules")
    return VoiceRulesSchema.model_validate(raw) if raw else None


def _inject_inline_briefs(
    inline_briefs: Sequence[Dict[str, Any]],
    target_org: str,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(inline_briefs or [], start=1):
        out.append(
            {
                "id": f"inline:{idx}",
                "organization": target_org,
                "knowledge_class": "verified_internal",
                "confidence": "High",
                "content": f"{item.get('title', 'Brief')}: {item.get('content', '')}".strip(),
                "source_url": item.get("source_url") or "https://internal.brief/inline",
                "enriched_by": "verified_internal",
            }
        )
    return out


# --- Graph nodes -------------------------------------------------------------------

def _classify_and_brief(state: SocialContentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    import time

    with otel_context_scope(config, span_name="social_content.classify_and_brief"):
        t0 = time.perf_counter()
        content_type = state.get("content_type") or "social_linkedin"
        if content_type not in DELIVERABLE_SCHEMA_BY_TYPE:
            raise ValueError(f"Unknown content_type: {content_type!r}")
        quality_mode = state.get("quality_mode") or "standard"
        if quality_mode not in QUALITY_BUDGETS:
            raise ValueError(f"Unknown quality_mode: {quality_mode!r}")
        budget = QUALITY_BUDGETS[quality_mode]

        custom_raw = state.get("custom_persona")
        custom_obj = AudiencePersonaProfile.model_validate(custom_raw) if custom_raw else None
        persona = resolve_persona(state.get("audience_persona") or "enterprise_cto", custom_persona=custom_obj)

        tenant_id = state["tenant_id"]
        target_org = state["target_org"]
        goal = state["goal"]

        scope = store.readable_namespaces("social", tenant_id=tenant_id)
        memories = store.search_memories(
            scope,
            query=goal,
            limit=5,
            tenant_id=tenant_id,
            persona_id=persona.persona_id,
            content_type=content_type,
        )
        stored_rules = store.recall_persona_rules(
            "social",
            persona_id=persona.persona_id,
            content_type=content_type,
            tenant_id=tenant_id,
            limit=8,
        )
        req_rules = [r.strip() for r in (state.get("standing_rules") or []) if r and r.strip()]
        active_rules = list(dict.fromkeys([r["content"] for r in stored_rules] + req_rules))

        # Multi-facet retrieval: (a) goal/product, (b) positioning/compliance, (c) target org specs.
        seen_ids = set()
        facts: List[Dict[str, Any]] = []
        facets = [
            goal,
            f"{goal} pricing SLA compliance SOC 2",
            f"{target_org} hardware cluster architecture",
        ]
        for q in facets:
            rows = search_knowledge_units(
                query=q,
                limit=6,
                sourced_only=True,
                expand_taxonomy=settings.RETRIEVAL_EXPAND_TAXONOMY,
                tenant_id=tenant_id,
                target_org=target_org,
            )
            for row in rows:
                if row["id"] not in seen_ids:
                    seen_ids.add(row["id"])
                    facts.append(row)
            if len(facts) >= 12:
                break
        facts = _inject_inline_briefs(state.get("inline_briefs") or [], target_org) + facts[:12]
        observe_retrieval("social", goal, facts)

        req_id, res_id = runtime_from_config(config)
        use_llm_lenses = bool(budget["run_llm_lenses"])
        lens_budget = min(2, len(state.get("include_cross_agent_lenses") or [])) if use_llm_lenses else 0
        brief_pack, lens_telemetries = build_cross_agent_brief_pack(
            goal,
            facts,
            lenses=state.get("include_cross_agent_lenses") or [],
            tenant_id=tenant_id,
            target_org=target_org,
            target_industry=state.get("target_industry"),
            provider=state.get("provider", DEFAULT_PROVIDER),
            request_id=req_id or state.get("request_id"),
            reservation_id=res_id,
            use_llm_lenses=use_llm_lenses,
            calls_budget=lens_budget,
        )
        used_calls = len(lens_telemetries)
        retrieval_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "persona_profile": persona.model_dump(),
            "active_standing_rules": active_rules,
            "recalled_rule_ids": [r["id"] for r in stored_rules],
            "recalled_memories": [
                {"id": m["id"], "tier": m["tier"], "namespace": m["namespace"], "content": m["content"]}
                for m in memories
            ],
            "facts": facts,
            "brief_pack": brief_pack.model_dump(),
            "retrieval_ms": retrieval_ms,
            "calls_used": used_calls,
            "calls_remaining": max(0, int(budget["max_calls"]) - used_calls),
            "max_revisions": int(budget["max_revisions"]),
            "iteration": 0,
            "revisions": [],
            "critique_feedback": [],
            "telemetry_calls": lens_telemetries,
            "human_revisions_used": 0,
            "human_max_extra_revisions": 1,
            "human_review_completed": False,
        }


def _outline_or_plan(state: SocialContentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="social_content.outline_or_plan"):
        budget = QUALITY_BUDGETS[state["quality_mode"]]
        persona = _safe_persona(state)
        content_type = state["content_type"]
        facts = state.get("facts") or []
        calls_used = int(state.get("calls_used", 0))
        calls_remaining = int(state.get("calls_remaining", 0))
        telemetries = list(state.get("telemetry_calls") or [])

        if budget["run_outline"] and calls_remaining > 1:
            req_id, res_id = runtime_from_config(config)
            sys_prompt = (
                f"You are planning a {content_type} deliverable for {state['target_org']}.\n"
                f"{render_persona_directive(persona, state.get('active_standing_rules'))}\n"
                f"Format requirements: {_FORMAT_SPECS[content_type]}\n"
                "Output valid JSON matching ContentOutlineSchema. Map every section to supplied evidence_ids only."
            )
            user_prompt = (
                f"Goal: {state['goal']}\n\n"
                f"Brief pack:\n{json.dumps(state.get('brief_pack', {}), indent=2)}\n\n"
                f"Facts:\n{_format_facts_block(facts)}"
            )
            res = LLMService.generate(
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                provider=state.get("provider", DEFAULT_PROVIDER),
                request_id=req_id or state.get("request_id"),
                reservation_id=res_id,
                temperature=0.2,
                max_tokens=int(budget["outline_max_tokens"]),
                response_schema=ContentOutlineSchema,
            )
            calls_used += 1
            calls_remaining = max(0, calls_remaining - 1)
            telemetries.append(provider_metrics(res))
            if res.get("source") != "mock" and res.get("text"):
                try:
                    outline = _parse_schema(res["text"], ContentOutlineSchema)
                    return {
                        "outline": outline.model_dump(),
                        "calls_used": calls_used,
                        "calls_remaining": calls_remaining,
                        "telemetry_calls": telemetries,
                        "last_source": res.get("source", "live"),
                        "notice": res.get("notice"),
                    }
                except Exception as err:
                    log.warning(
                        "[SocialContent] Outline schema parse failed, falling back to deterministic outline: %s",
                        redact_credentials(str(err)),
                    )
            elif res.get("source") == "mock":
                outline = _deterministic_outline(state["goal"], content_type, persona, facts)
                return {
                    "outline": outline.model_dump(),
                    "calls_used": calls_used,
                    "calls_remaining": calls_remaining,
                    "telemetry_calls": telemetries,
                    "last_source": "mock",
                    "notice": res.get("notice"),
                }

        outline = _deterministic_outline(state["goal"], content_type, persona, facts)
        return {
            "outline": outline.model_dump(),
            "calls_used": calls_used,
            "calls_remaining": calls_remaining,
            "telemetry_calls": telemetries,
        }


def _draft(state: SocialContentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="social_content.draft"):
        budget = QUALITY_BUDGETS[state["quality_mode"]]
        persona = _safe_persona(state)
        content_type = state["content_type"]
        schema_cls = DELIVERABLE_SCHEMA_BY_TYPE[content_type]
        facts = state.get("facts") or []
        outline = ContentOutlineSchema.model_validate(state["outline"]) if state.get("outline") else _deterministic_outline(
            state["goal"], content_type, persona, facts
        )
        iteration = int(state.get("iteration", 0)) + 1
        calls_used = int(state.get("calls_used", 0))
        calls_remaining = int(state.get("calls_remaining", 0))
        telemetries = list(state.get("telemetry_calls") or [])
        feedback = list(state.get("critique_feedback") or [])

        if state.get("last_source") == "mock" and iteration > 1:
            mock_del = _build_mock_deliverable(state["goal"], content_type, persona, facts, outline, state["target_org"])
            return {
                "deliverable": mock_del.model_dump(),
                "iteration": iteration,
                "last_source": "mock",
                "confidence": "Low",
            }

        req_id, res_id = runtime_from_config(config)
        sys_prompt = (
            f"You are the Lead Content Studio Writer for {state['target_org']} ({state['target_industry']}).\n"
            f"{render_persona_directive(persona, state.get('active_standing_rules'))}\n"
            f"Deliverable type: {content_type}. Format rules: {_FORMAT_SPECS[content_type]}\n"
            "Use ONLY facts and IDs listed below. Never invent prices, percentages, GPU SKUs, years, "
            "certifications, multipliers, or URLs. Never attach one vendor's metric to another vendor. "
            "Do not use embargoed/confidential markers or forbidden phrases. Output valid JSON matching the schema."
        )
        feedback_block = ""
        if feedback:
            feedback_block = "\n\nREVISION FEEDBACK (fix every issue below):\n" + "\n".join(f"- {item}" for item in feedback)
        user_prompt = (
            f"Goal: {state['goal']}\n\n"
            f"Outline:\n{json.dumps(outline.model_dump(), indent=2)}\n\n"
            f"Brief pack:\n{json.dumps(state.get('brief_pack', {}), indent=2)}\n\n"
            f"Grounded Facts:\n{_format_facts_block(facts)}"
            f"{feedback_block}"
        )

        last_res: Dict[str, Any] = {}
        parsed_del: Optional[BaseModel] = None
        parse_error: Optional[str] = None
        # Up to 2 attempts on this node: primary draft + 1 schema-repair retry if budget allows.
        for attempt in range(2):
            if attempt > 0 and calls_remaining <= 0:
                break
            prompt_text = user_prompt if attempt == 0 else (
                f"{user_prompt}\n\nPREVIOUS OUTPUT FAILED JSON SCHEMA VALIDATION ({parse_error}). "
                "Return ONLY valid JSON conforming strictly to the schema."
            )
            last_res = LLMService.generate(
                system_prompt=sys_prompt,
                user_prompt=prompt_text,
                provider=state.get("provider", DEFAULT_PROVIDER),
                request_id=req_id or state.get("request_id"),
                reservation_id=res_id,
                temperature=0.35 if attempt == 0 else 0.1,
                max_tokens=int(budget["draft_max_tokens"]),
                response_schema=schema_cls,
            )
            calls_used += 1
            calls_remaining = max(0, calls_remaining - 1)
            telemetries.append(provider_metrics(last_res))
            if last_res.get("source") == "mock":
                mock_del = _build_mock_deliverable(state["goal"], content_type, persona, facts, outline, state["target_org"])
                return {
                    "deliverable": mock_del.model_dump(),
                    "iteration": iteration,
                    "calls_used": calls_used,
                    "calls_remaining": calls_remaining,
                    "telemetry_calls": telemetries,
                    "last_source": "mock",
                    "confidence": "Low",
                    "notice": last_res.get("notice") or state.get("notice"),
                }
            try:
                parsed_del = _parse_schema(last_res.get("text", ""), schema_cls)
                break
            except (json.JSONDecodeError, ValidationError, ValueError) as err:
                parse_error = redact_credentials(str(err))[:280]
                log.warning(
                    "[SocialContent] Draft schema parse failed (attempt %d): %s",
                    attempt + 1,
                    parse_error,
                )

        if parsed_del is None:
            # Honest degraded fallback if both schema attempts failed: surface Low confidence + error notice.
            fallback_del = _build_mock_deliverable(state["goal"], content_type, persona, facts, outline, state["target_org"])
            return {
                "deliverable": fallback_del.model_dump(),
                "iteration": iteration,
                "calls_used": calls_used,
                "calls_remaining": calls_remaining,
                "telemetry_calls": telemetries,
                "last_source": "schema_fallback",
                "confidence": "Low",
                "notice": f"Model draft failed schema validation after retry ({parse_error}); returned deterministic brief.",
            }

        return {
            "deliverable": parsed_del.model_dump(),
            "iteration": iteration,
            "calls_used": calls_used,
            "calls_remaining": calls_remaining,
            "telemetry_calls": telemetries,
            "last_source": last_res.get("source", "live"),
            "confidence": getattr(parsed_del, "confidence", "High"),
            "notice": last_res.get("notice") or state.get("notice"),
        }


def _verify_and_critique(state: SocialContentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="social_content.verify_and_critique"):
        budget = QUALITY_BUDGETS[state["quality_mode"]]
        persona = _safe_persona(state)
        voice_rules = _safe_voice_rules(state)
        deliverable = _DELIVERABLE_ADAPTER.validate_python(state["deliverable"])
        facts = state.get("facts") or []

        layer_a = verify_deliverable_layer_a(
            deliverable,
            facts,
            persona,
            voice_rules=voice_rules,
            target_org=state["target_org"],
        )
        issues: List[str] = []
        if layer_a.citation_check.get("invalid_count", 0) > 0:
            issues.append(f"Removed/invalid evidence_ids: {layer_a.citation_check['invalid_count']} unretrieved ID(s)")
        for unsup in layer_a.grounding_check.get("unsupported", []):
            if isinstance(unsup, dict):
                issues.append(f"Unsupported claim ({unsup.get('kind')}): {unsup.get('value')} — {unsup.get('reason', 'not in facts')}")
            else:
                issues.append(f"Unsupported claim: {unsup}")
        issues.extend(layer_a.channel_violations)
        issues.extend(layer_a.embargo_or_voice_violations)

        layer_b: Optional[LayerBCritiqueSchema] = None
        calls_used = int(state.get("calls_used", 0))
        calls_remaining = int(state.get("calls_remaining", 0))
        telemetries = list(state.get("telemetry_calls") or [])
        last_source = state.get("last_source", "mock")

        # Skip Layer B critic if Layer A failed (fix deterministic defects first), in fast mode, mock mode, or no budget.
        if (
            layer_a.passed
            and budget["run_layer_b_critic"]
            and last_source == "live"
            and calls_remaining > 1
        ):
            req_id, res_id = runtime_from_config(config)
            sys_prompt = (
                "You are a strict Content Studio QA Critic. Populate `reasoning` FIRST, then score 1-5 on "
                "factual_grounding, audience_fit, format_fit, voice_compliance, and claim_safety. "
                "Set approved=false if any dimension <= 3. Output JSON matching LayerBCritiqueSchema."
            )
            user_prompt = (
                f"Persona: {render_persona_directive(persona, state.get('active_standing_rules'))}\n\n"
                f"Draft:\n{rendered_deliverable_text(deliverable)}\n\n"
                f"Grounded Facts:\n{_format_facts_block(facts)}"
            )
            res = LLMService.generate(
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                provider=state.get("provider", DEFAULT_PROVIDER),
                request_id=req_id or state.get("request_id"),
                reservation_id=res_id,
                temperature=0.1,
                max_tokens=int(budget["critic_max_tokens"]),
                response_schema=LayerBCritiqueSchema,
            )
            calls_used += 1
            calls_remaining = max(0, calls_remaining - 1)
            telemetries.append(provider_metrics(res))
            if res.get("source") != "mock" and res.get("text"):
                try:
                    layer_b = _parse_schema(res["text"], LayerBCritiqueSchema)
                    if not layer_b.approved:
                        issues.extend(layer_b.revision_instructions or ["Layer B critic rejected draft quality"])
                except Exception as err:
                    log.warning("[SocialContent] Layer B critic parse failed: %s", redact_credentials(str(err)))

        if last_source == "live":
            metrics_registry.record_grounding(
                "social_content",
                grounded=bool(layer_a.passed),
                rejected_claims=int(layer_a.grounding_check.get("unsupported_count", 0) or 0)
                + int(layer_a.citation_check.get("invalid_count", 0) or 0),
            )

        overall_passed = layer_a.passed and (layer_b is None or layer_b.approved)
        report = VerificationReportSchema(
            layer_a=layer_a,
            layer_b=layer_b,
            overall_passed=overall_passed,
            issues=issues,
        )

        iteration = int(state.get("iteration", 1))
        max_revisions = int(state.get("max_revisions", 0))
        revisions = list(state.get("revisions") or [])
        should_revise = (
            (not overall_passed)
            and (iteration <= max_revisions)
            and (calls_remaining > 0)
            and (last_source == "live")
        )
        if should_revise:
            trigger = "layer_a" if not layer_a.passed else "layer_b"
            revisions.append(
                RevisionStepSchema(
                    iteration=iteration,
                    triggered_by=trigger,
                    issues=issues[:8],
                ).model_dump()
            )
        return {
            "verification": report.model_dump(),
            "calls_used": calls_used,
            "calls_remaining": calls_remaining,
            "telemetry_calls": telemetries,
            "revisions": revisions,
            "critique_feedback": issues[:8],
            "route_after_verify": "draft" if should_revise else "governance",
        }


def _governance(state: SocialContentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="social_content.governance"):
        deliverable = _DELIVERABLE_ADAPTER.validate_python(state["deliverable"])
        verification = VerificationReportSchema.model_validate(state["verification"])
        raw_text = rendered_deliverable_text(deliverable)
        invalid_ids = int(verification.layer_a.citation_check.get("invalid_count", 0))
        unsupported = int(verification.layer_a.grounding_check.get("unsupported_count", 0))

        low_critic = False
        if verification.layer_b is not None:
            scores = (
                verification.layer_b.factual_grounding,
                verification.layer_b.audience_fit,
                verification.layer_b.format_fit,
                verification.layer_b.voice_compliance,
                verification.layer_b.claim_safety,
            )
            low_critic = min(scores) <= 2

        escalated, reason = evaluate_governance(
            state.get("confidence", "High"),
            texts=(state["goal"], raw_text),
            risks="; ".join(verification.issues),
            invalid_evidence_ids_count=invalid_ids,
            unsupported_claims_count=unsupported,
        )
        if not verification.overall_passed and not escalated:
            escalated = True
            reason = f"Content verification failed: {'; '.join(verification.issues[:3])}"
        elif low_critic and not escalated:
            escalated = True
            reason = "Layer B critic scored a quality dimension <= 2"

        # Blocking HITL pause when requested and not yet reviewed.
        if (
            state.get("hitl_mode") == "blocking"
            and escalated
            and not state.get("human_review_completed")
        ):
            human_decision = interrupt(
                {
                    "action": "cmo_review_required",
                    "thread_id": state["thread_id"],
                    "content_type": state["content_type"],
                    "audience_persona": state["audience_persona"],
                    "escalation_reason": reason,
                    "issues": verification.issues[:8],
                    "deliverable": state["deliverable"],
                }
            )
            approved = bool((human_decision or {}).get("approved", False))
            feedback = str((human_decision or {}).get("feedback") or "").strip()
            reviewer = (human_decision or {}).get("reviewer")
            reviewer_uid = (human_decision or {}).get("reviewer_user_id")
            max_extra = int((human_decision or {}).get("max_extra_revisions", state.get("human_max_extra_revisions", 1)))
            used_extra = int(state.get("human_revisions_used", 0))

            if not approved and feedback and used_extra < max_extra:
                revisions = list(state.get("revisions") or [])
                revisions.append(
                    RevisionStepSchema(
                        iteration=max(1, int(state.get("iteration", 1))),
                        triggered_by="human_review",
                        issues=[feedback],
                    ).model_dump()
                )
                return {
                    "escalated": True,
                    "escalation_reason": reason,
                    "review_required": True,
                    "human_review_completed": False,
                    "human_approved": False,
                    "human_feedback": feedback,
                    "human_reviewer": reviewer,
                    "human_reviewer_user_id": reviewer_uid,
                    "human_revisions_used": used_extra + 1,
                    "human_max_extra_revisions": max_extra,
                    "calls_remaining": max(1, int(state.get("calls_remaining", 0))),
                    "critique_feedback": [feedback],
                    "revisions": revisions,
                    "route_after_governance": "draft",
                }
            return {
                "escalated": escalated,
                "escalation_reason": reason,
                "review_required": False,
                "human_review_completed": True,
                "human_approved": approved,
                "human_feedback": feedback,
                "human_reviewer": reviewer,
                "human_reviewer_user_id": reviewer_uid,
                "route_after_governance": "remember",
            }

        return {
            "escalated": escalated,
            "escalation_reason": reason,
            "review_required": False,
            "route_after_governance": "remember",
        }


def _aggregate_telemetry(
    calls: Sequence[Dict[str, Any]],
    *,
    retrieval_ms: Optional[float] = None,
    request_id: Optional[str] = None,
    trace_id: Optional[str] = None,
) -> Dict[str, Any]:
    return aggregate_metrics(
        list(calls),
        retrieval_ms=retrieval_ms,
        request_id=request_id,
        trace_id=trace_id,
        sequential=True,
    )


def _assemble_response(state: SocialContentState, decision_id: Optional[str]) -> Dict[str, Any]:
    deliverable = _DELIVERABLE_ADAPTER.validate_python(state["deliverable"])
    verification = VerificationReportSchema.model_validate(state["verification"])
    telemetry = _aggregate_telemetry(
        state.get("telemetry_calls") or [],
        retrieval_ms=float(state.get("retrieval_ms") or 0.0),
        request_id=state.get("request_id"),
        trace_id=current_trace_id(),
    )
    valid_ids = list(verification.layer_a.citation_check.get("valid_ids") or [])
    resp = SocialContentResponseSchema(
        success=True,
        status="completed",
        thread_id=state["thread_id"],
        decision_id=decision_id,
        content_type=state["content_type"],
        audience_persona=state["audience_persona"],
        quality_mode=state["quality_mode"],
        hitl_mode=state["hitl_mode"],
        deliverable=deliverable,
        outline=ContentOutlineSchema.model_validate(state["outline"]) if state.get("outline") else None,
        brief_pack=BriefPackSchema.model_validate(state["brief_pack"]),
        verification=verification,
        revisions=[RevisionStepSchema.model_validate(r) for r in (state.get("revisions") or [])],
        escalated=bool(state.get("escalated", False)),
        escalation_reason=state.get("escalation_reason"),
        review_required=bool(state.get("review_required", False)),
        confidence=state.get("confidence", "High"),
        notice=state.get("notice"),
        evidence_ids=valid_ids,
        facts_retrieved=len(state.get("facts") or []),
        calls_used=int(state.get("calls_used", 0)),
        recalled_rule_ids=list(state.get("recalled_rule_ids") or []),
        telemetry=telemetry,
    )
    return resp.model_dump()


def _remember(state: SocialContentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    with otel_context_scope(config, span_name="social_content.remember"):
        decision_id = state.get("decision_id") or new_id()
        if state.get("_defer_persist"):
            return {"decision_id": decision_id}

        res_payload = _assemble_response(state, decision_id)
        telemetry = _aggregate_telemetry(state.get("telemetry_calls") or [])
        telemetry["retrieval_ms"] = float(state.get("retrieval_ms") or 0.0)
        telemetry["request_id"] = telemetry.get("request_id") or state.get("request_id")
        telemetry["trace_id"] = telemetry.get("trace_id") or current_trace_id()
        verification = VerificationReportSchema.model_validate(state["verification"])
        deliverable = _DELIVERABLE_ADAPTER.validate_python(state["deliverable"])
        title = (
            getattr(deliverable, "title", None)
            or getattr(deliverable, "subject_line", None)
            or getattr(deliverable, "topic_hook", None)
            or getattr(deliverable, "hook_before_fold", None)
            or f"Social Content ({state['content_type']})"
        )
        eff_tenant = state["tenant_id"]
        thread_id = state["thread_id"]
        conn = get_connection(isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing_thread = conn.execute(
                "SELECT tenant_id FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if existing_thread is None:
                store.create_thread_conn(
                    conn,
                    thread_id,
                    store.agent_ns("social", tenant_id=eff_tenant),
                    redact_credentials(state["goal"])[:120],
                    eff_tenant,
                    user_id=state.get("created_by_user_id"),
                )
            user_turn_id = store.add_turn_conn(
                conn,
                thread_id,
                "user",
                state["goal"],
                recalled_ids=list(state.get("recalled_rule_ids") or []),
                eff_tenant=eff_tenant,
            )
            # Never persist drafted agent copy into `memories` — only user-authored standing rules.
            if state.get("save_standing_rules") and state.get("standing_rules"):
                for rule in state["standing_rules"]:
                    if rule and rule.strip():
                        store.add_standing_rule(
                            "social",
                            rule.strip(),
                            persona_id=state["audience_persona"],
                            content_type=state["content_type"],
                            role="user",
                            tenant_id=eff_tenant,
                            user_id=state.get("created_by_user_id"),
                            source_turn_id=user_turn_id,
                            conn=conn,
                        )

            save_decision_conn(
                conn,
                decision_id=decision_id,
                goal_statement=state["goal"],
                selected_option=redact_credentials(str(title))[:180],
                confidence=state.get("confidence", "High"),
                escalated=bool(state.get("escalated", False)),
                reasoning_source=f"langgraph:social_content:{telemetry.get('model', 'mock-fallback')}",
                rationale=redact_credentials(rendered_deliverable_text(deliverable))[:500],
                risks="; ".join(verification.issues) or "None identified",
                escalation_reason=state.get("escalation_reason"),
                workflow_type="social_content",
                result=res_payload,
                **persistence_metrics(telemetry),
                facts_retrieved=len(state.get("facts") or []),
                evidence_ids=list(verification.layer_a.citation_check.get("valid_ids") or []),
                invalid_evidence_ids_count=int(verification.layer_a.citation_check.get("invalid_count", 0)),
                tenant_id=eff_tenant,
                created_by=state.get("created_by"),
                created_by_user_id=state.get("created_by_user_id"),
            )
            if state.get("human_review_completed") and state.get("human_approved") is not None:
                status = "approved" if state["human_approved"] else "rejected"
                reviewed_by = state.get("human_reviewer") or "cmo_reviewer"
                reviewed_at = now_iso()
                conn.execute(
                    "INSERT INTO decision_reviews "
                    "(id, tenant_id, decision_id, status, reviewed_by, reviewer_user_id, reason, reviewed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        new_id(),
                        eff_tenant,
                        decision_id,
                        status,
                        reviewed_by,
                        state.get("human_reviewer_user_id"),
                        redact_credentials(state.get("human_feedback") or f"HITL {status}"),
                        reviewed_at,
                    ),
                )
                conn.execute(
                    "UPDATE decisions SET review_status = ?, reviewed_by = ?, reviewed_at = ? "
                    "WHERE id = ? AND tenant_id = ?",
                    (status, reviewed_by, reviewed_at, decision_id, eff_tenant),
                )
            conn.execute("COMMIT")
        except Exception as db_err:
            safe_rollback(conn)
            raise PersistenceError("Could not persist content studio result") from db_err
        finally:
            conn.close()
        return {"decision_id": decision_id}


def _build_social_content_graph():
    builder = StateGraph(SocialContentState)
    builder.add_node("classify_and_brief", _classify_and_brief)
    builder.add_node("outline_or_plan", _outline_or_plan)
    builder.add_node("draft", _draft)
    builder.add_node("verify_and_critique", _verify_and_critique)
    builder.add_node("governance", _governance)
    builder.add_node("remember", _remember)

    builder.add_edge(START, "classify_and_brief")
    builder.add_edge("classify_and_brief", "outline_or_plan")
    builder.add_edge("outline_or_plan", "draft")
    builder.add_edge("draft", "verify_and_critique")
    builder.add_conditional_edges(
        "verify_and_critique",
        lambda s: s.get("route_after_verify", "governance"),
        {"draft": "draft", "governance": "governance"},
    )
    builder.add_conditional_edges(
        "governance",
        lambda s: s.get("route_after_governance", "remember"),
        {"draft": "draft", "remember": "remember"},
    )
    builder.add_edge("remember", END)
    return builder.compile(checkpointer=get_checkpointer())


_SOCIAL_CONTENT_GRAPH = _build_social_content_graph()


def _format_interrupt_response(state: SocialContentState, interrupt_payload: Dict[str, Any]) -> Dict[str, Any]:
    deliverable = _DELIVERABLE_ADAPTER.validate_python(state["deliverable"]) if state.get("deliverable") else None
    verification = VerificationReportSchema.model_validate(state["verification"])
    telemetry = _aggregate_telemetry(
        state.get("telemetry_calls") or [],
        retrieval_ms=float(state.get("retrieval_ms") or 0.0),
        request_id=state.get("request_id"),
        trace_id=current_trace_id(),
    )
    valid_ids = list(verification.layer_a.citation_check.get("valid_ids") or [])
    return SocialContentResponseSchema(
        success=True,
        status="interrupted",
        thread_id=state["thread_id"],
        decision_id=None,
        content_type=state["content_type"],
        audience_persona=state["audience_persona"],
        quality_mode=state["quality_mode"],
        hitl_mode=state["hitl_mode"],
        deliverable=deliverable,
        outline=ContentOutlineSchema.model_validate(state["outline"]) if state.get("outline") else None,
        brief_pack=BriefPackSchema.model_validate(state["brief_pack"]),
        verification=verification,
        revisions=[RevisionStepSchema.model_validate(r) for r in (state.get("revisions") or [])],
        escalated=True,
        escalation_reason=interrupt_payload.get("escalation_reason"),
        review_required=True,
        interrupt_payload=interrupt_payload,
        confidence=state.get("confidence", "Low"),
        notice=state.get("notice"),
        evidence_ids=valid_ids,
        facts_retrieved=len(state.get("facts") or []),
        calls_used=int(state.get("calls_used", 0)),
        recalled_rule_ids=list(state.get("recalled_rule_ids") or []),
        telemetry=telemetry,
    ).model_dump()


def _finalize_invoke_output(raw_out: Dict[str, Any]) -> Dict[str, Any]:
    if "__interrupt__" in raw_out and raw_out["__interrupt__"]:
        intr = raw_out["__interrupt__"][0]
        payload = intr.value if hasattr(intr, "value") else dict(intr)
        return _format_interrupt_response(raw_out, payload)
    return _assemble_response(raw_out, raw_out.get("decision_id"))


def _build_initial_state(
    *,
    goal: str,
    content_type: ContentType = "social_linkedin",
    audience_persona: PersonaId = "enterprise_cto",
    custom_persona: Optional[Dict[str, Any]] = None,
    quality_mode: QualityMode = "standard",
    hitl_mode: HitlMode = "post_hoc",
    thread_id: Optional[str] = None,
    provider: str = DEFAULT_PROVIDER,
    request_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
    voice_rules: Optional[Dict[str, Any]] = None,
    inline_briefs: Optional[List[Dict[str, Any]]] = None,
    include_cross_agent_lenses: Optional[Iterable[str]] = None,
    standing_rules: Optional[List[str]] = None,
    save_standing_rules: bool = False,
    _defer_persist: bool = False,
) -> Tuple[SocialContentState, Dict[str, Any]]:
    eff_tenant, eff_org, eff_industry, eff_created_by, eff_created_uid = resolve_execution_scope(
        tenant_id=tenant_id,
        target_org=target_org,
        target_industry=target_industry,
        created_by=created_by,
        created_by_user_id=created_by_user_id,
    )
    clean_thread = (thread_id or "").strip() or new_id()
    initial: SocialContentState = {
        "goal": (goal or "").strip(),
        "content_type": content_type,
        "audience_persona": audience_persona,
        "custom_persona": custom_persona,
        "quality_mode": quality_mode,
        "hitl_mode": hitl_mode,
        "thread_id": clean_thread,
        "is_new_thread": not bool(thread_id),
        "provider": provider,
        "request_id": request_id,
        "tenant_id": eff_tenant,
        "target_org": eff_org,
        "target_industry": eff_industry,
        "created_by": eff_created_by,
        "created_by_user_id": eff_created_uid,
        "voice_rules": voice_rules,
        "inline_briefs": list(inline_briefs or []),
        "include_cross_agent_lenses": list(include_cross_agent_lenses or []),
        "standing_rules": list(standing_rules or []),
        "save_standing_rules": bool(save_standing_rules),
        "_defer_persist": bool(_defer_persist),
        "decision_id": new_id(),
    }
    active_trace = current_trace_id()
    config: Dict[str, Any] = {
        "configurable": {
            "thread_id": scoped_thread_id(eff_tenant, clean_thread),
            "request_id": request_id,
            "reservation_id": current_quota_reservation(),
            "otel_context": capture_context(),
        }
    }
    callbacks = build_tracing_callbacks(
        request_id=request_id,
        trace_id=active_trace,
        graph_name="social_content",
        tenant_id=eff_tenant,
    )
    if callbacks:
        config["callbacks"] = callbacks
    return initial, config


def run_social_content(
    goal: str,
    *,
    content_type: ContentType = "social_linkedin",
    audience_persona: PersonaId = "enterprise_cto",
    custom_persona: Optional[Dict[str, Any]] = None,
    quality_mode: QualityMode = "standard",
    hitl_mode: HitlMode = "post_hoc",
    thread_id: Optional[str] = None,
    provider: str = DEFAULT_PROVIDER,
    api_key: Optional[str] = None,
    request_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    target_org: Optional[str] = None,
    target_industry: Optional[str] = None,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
    voice_rules: Optional[Dict[str, Any]] = None,
    inline_briefs: Optional[List[Dict[str, Any]]] = None,
    include_cross_agent_lenses: Optional[Iterable[str]] = None,
    standing_rules: Optional[List[str]] = None,
    save_standing_rules: bool = False,
    _defer_persist: bool = False,
) -> Dict[str, Any]:
    if not (goal or "").strip():
        raise ValueError("goal is required")
    initial, config = _build_initial_state(
        goal=goal,
        content_type=content_type,
        audience_persona=audience_persona,
        custom_persona=custom_persona,
        quality_mode=quality_mode,
        hitl_mode=hitl_mode,
        thread_id=thread_id,
        provider=provider,
        request_id=request_id,
        tenant_id=tenant_id,
        target_org=target_org,
        target_industry=target_industry,
        created_by=created_by,
        created_by_user_id=created_by_user_id,
        voice_rules=voice_rules,
        inline_briefs=inline_briefs,
        include_cross_agent_lenses=include_cross_agent_lenses,
        standing_rules=standing_rules,
        save_standing_rules=save_standing_rules,
        _defer_persist=_defer_persist,
    )
    with llm_api_key_scope(api_key), sqlite_checkpoint_scope():
        raw_out = _SOCIAL_CONTENT_GRAPH.invoke(initial, config=config)
    return _finalize_invoke_output(raw_out)


def stream_social_content(
    goal: str,
    *,
    api_key: Optional[str] = None,
    **kwargs: Any,
) -> Iterator[str]:
    """Yield SSE events (`node`, `interrupted`, or `completed`) for the Content Studio graph."""
    if not (goal or "").strip():
        raise ValueError("goal is required")
    initial, config = _build_initial_state(goal=goal, **kwargs)
    with llm_api_key_scope(api_key):
        for update in _SOCIAL_CONTENT_GRAPH.stream(initial, config=config, stream_mode="updates"):
            for node_name in update:
                if node_name == "__interrupt__":
                    continue
                payload = json.dumps({"node": node_name, "thread_id": initial["thread_id"]})
                yield f"event: node\ndata: {payload}\n\n"
    snap = _SOCIAL_CONTENT_GRAPH.get_state(config)
    if snap.tasks and any(t.interrupts for t in snap.tasks):
        intr = next(t.interrupts[0] for t in snap.tasks if t.interrupts)
        intr_payload = intr.value if hasattr(intr, "value") else dict(intr)
        final = _format_interrupt_response(dict(snap.values), intr_payload)
        yield f"event: interrupted\ndata: {json.dumps(final)}\n\n"
    else:
        final = _assemble_response(dict(snap.values), dict(snap.values).get("decision_id"))
        yield f"event: completed\ndata: {json.dumps(final)}\n\n"


def get_thread_status(tenant_id: str, thread_id: str) -> Dict[str, Any]:
    """Inspect checkpoint state for tenant-scoped `thread_id`."""
    if not checkpoint_exists(tenant_id, thread_id):
        return {"exists": False, "interrupted": False, "created_by": None, "created_by_user_id": None}
    config = {"configurable": {"thread_id": scoped_thread_id(tenant_id, thread_id)}}
    snap = _SOCIAL_CONTENT_GRAPH.get_state(config)
    vals = dict(snap.values or {})
    interrupted = bool(snap.tasks and any(t.interrupts for t in snap.tasks))
    return {
        "exists": True,
        "interrupted": interrupted,
        "created_by": vals.get("created_by"),
        "created_by_user_id": vals.get("created_by_user_id"),
    }


def resume_social_content(
    thread_id: str,
    *,
    approved: bool,
    feedback: str = "",
    max_extra_revisions: int = 1,
    tenant_id: Optional[str] = None,
    reviewer: Optional[str] = None,
    reviewer_user_id: Optional[str] = None,
    api_key: Optional[str] = None,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    eff_tenant, _, _, eff_reviewer, eff_reviewer_uid = resolve_execution_scope(
        tenant_id=tenant_id,
        created_by=reviewer,
        created_by_user_id=reviewer_user_id,
    )
    if not checkpoint_exists(eff_tenant, thread_id):
        raise LookupError(f"unknown content thread: {thread_id!r}")
    active_trace = current_trace_id()
    config: Dict[str, Any] = {
        "configurable": {
            "thread_id": scoped_thread_id(eff_tenant, thread_id),
            "request_id": request_id,
            "reservation_id": current_quota_reservation(),
            "otel_context": capture_context(),
        }
    }
    callbacks = build_tracing_callbacks(
        request_id=request_id,
        trace_id=active_trace,
        graph_name="social_content",
        tenant_id=eff_tenant,
    )
    if callbacks:
        config["callbacks"] = callbacks
    snap = _SOCIAL_CONTENT_GRAPH.get_state(config)
    if not (snap.tasks and any(t.interrupts for t in snap.tasks)):
        raise RuntimeError(f"content thread {thread_id!r} is not awaiting human review")

    resume_payload = {
        "approved": bool(approved),
        "feedback": (feedback or "").strip(),
        "reviewer": eff_reviewer,
        "reviewer_user_id": eff_reviewer_uid,
        "max_extra_revisions": int(max_extra_revisions),
    }
    with llm_api_key_scope(api_key), sqlite_checkpoint_scope():
        raw_out = _SOCIAL_CONTENT_GRAPH.invoke(Command(resume=resume_payload), config=config)
    return _finalize_invoke_output(raw_out)
