"""Discriminated Pydantic schemas for the upgraded Social & Content Studio (Phase 4, Item 055)."""

from typing import Annotated, Any, Dict, List, Literal, Optional, Type, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from app.core.schemas import RequestSchema, SchemaBase, StrictRequestSchema

ContentType = Literal[
    "blog_technical",
    "blog_promotional",
    "email_promotional",
    "social_linkedin",
    "social_x_thread",
]
PersonaId = Literal[
    "enterprise_cto",
    "ml_infra_engineer",
    "startup_founder",
    "dev_community",
    "procurement_buyer",
    "sovereign_govt_buyer",
    "custom",
]
ProofDensity = Literal["high_empirical", "balanced", "narrative_led"]
QualityMode = Literal["fast", "standard", "thorough"]
HitlMode = Literal["post_hoc", "blocking"]


class AudiencePersonaProfile(SchemaBase):
    """Canonical or custom audience persona governing tone, proof density, and guardrails."""

    persona_id: PersonaId
    label: str = Field(..., min_length=1, max_length=120)
    tone: str = Field(..., min_length=1, max_length=300)
    vocabulary_register: str = Field(..., min_length=1, max_length=300)
    proof_density: ProofDensity = "balanced"
    anticipated_objections: List[str] = Field(default_factory=list, max_length=8)
    forbidden_phrases: List[str] = Field(default_factory=list, max_length=16)
    cta_style: str = Field(..., min_length=1, max_length=240)


class VoiceRulesSchema(SchemaBase):
    """Per-request or standing voice constraints applied on top of the target persona."""

    tone_overrides: List[str] = Field(default_factory=list, max_length=8)
    required_terms: List[str] = Field(default_factory=list, max_length=12)
    banned_terms: List[str] = Field(default_factory=list, max_length=20)
    max_exclamation_marks: int = Field(default=0, ge=0, le=3)
    allow_emojis: bool = False


class InlineBriefItemSchema(StrictRequestSchema):
    """Caller-supplied first-party product or campaign fact scoped to this run."""

    title: StrictStr = Field(..., min_length=1, max_length=120)
    content: StrictStr = Field(..., min_length=10, max_length=2000)
    source_url: Optional[StrictStr] = Field(default=None, max_length=512)

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
            raise ValueError("source_url must not contain whitespace or control characters")
        parsed = urlsplit(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("source_url must use http:// or https:// with a valid hostname")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("source_url must not include embedded credentials")
        return cleaned


class OutlineSectionSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heading: str = Field(..., min_length=1, max_length=160)
    key_point: str = Field(..., min_length=1, max_length=400)
    evidence_ids: List[str] = Field(default_factory=list)


class ContentOutlineSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    hook_thesis: str = Field(..., min_length=1, max_length=400)
    sections: List[OutlineSectionSchema] = Field(..., min_length=1, max_length=12)
    objection_rebuttals: List[str] = Field(default_factory=list, max_length=6)
    cta_strategy: str = Field(..., min_length=1, max_length=240)
    target_word_count: int = Field(..., ge=30, le=2500)


class _DeliverableBase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    confidence: Literal["High", "Medium", "Low"] = "High"
    evidence_ids: List[str] = Field(default_factory=list)


class TechnicalBlogDeliverable(_DeliverableBase):
    content_type: Literal["blog_technical"] = "blog_technical"
    title: str = Field(..., min_length=1, max_length=180)
    slug: str = Field(..., min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=400)
    body_markdown: str = Field(..., min_length=1)
    architecture_or_code_block: str = Field(..., min_length=1)
    cta: str = Field(..., min_length=1, max_length=300)


class PromotionalBlogDeliverable(_DeliverableBase):
    content_type: Literal["blog_promotional"] = "blog_promotional"
    title: str = Field(..., min_length=1, max_length=180)
    slug: str = Field(..., min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=400)
    body_markdown: str = Field(..., min_length=1)
    value_pillars: List[str] = Field(..., min_length=2, max_length=6)
    cta: str = Field(..., min_length=1, max_length=300)


class PromotionalEmailDeliverable(_DeliverableBase):
    content_type: Literal["email_promotional"] = "email_promotional"
    subject_line: str = Field(..., min_length=1, max_length=120)
    preheader: str = Field(..., min_length=1, max_length=160)
    greeting: str = Field(..., min_length=1, max_length=100)
    body_markdown: str = Field(..., min_length=1)
    cta_label: str = Field(..., min_length=1, max_length=100)
    cta_url: str = Field(..., min_length=1, max_length=512)
    unsubscribe_footer: str = Field(..., min_length=1, max_length=300)


class SocialPostDeliverable(_DeliverableBase):
    content_type: Literal["social_linkedin"] = "social_linkedin"
    hook_before_fold: str = Field(..., min_length=1, max_length=250)
    full_post: str = Field(..., min_length=1, max_length=3500)
    hashtags: List[str] = Field(default_factory=list, max_length=6)
    cta: str = Field(..., min_length=1, max_length=300)


class SocialThreadDeliverable(_DeliverableBase):
    content_type: Literal["social_x_thread"] = "social_x_thread"
    topic_hook: str = Field(..., min_length=1, max_length=280)
    posts: List[str] = Field(..., min_length=2, max_length=12)
    cta: str = Field(..., min_length=1, max_length=280)


DeliverableUnion = Annotated[
    Union[
        TechnicalBlogDeliverable,
        PromotionalBlogDeliverable,
        PromotionalEmailDeliverable,
        SocialPostDeliverable,
        SocialThreadDeliverable,
    ],
    Field(discriminator="content_type"),
]

DELIVERABLE_SCHEMA_BY_TYPE: Dict[str, Type[_DeliverableBase]] = {
    "blog_technical": TechnicalBlogDeliverable,
    "blog_promotional": PromotionalBlogDeliverable,
    "email_promotional": PromotionalEmailDeliverable,
    "social_linkedin": SocialPostDeliverable,
    "social_x_thread": SocialThreadDeliverable,
}


class BriefPackLensSchema(SchemaBase):
    agent_type: Literal["branding", "product_marketing", "pr"]
    angle: str = Field(..., min_length=1)
    evidence_ids: List[str] = Field(default_factory=list)


class BriefPackSchema(SchemaBase):
    ratified_decisions: List[Dict[str, Any]] = Field(default_factory=list)
    joint_triage_notes: List[Dict[str, Any]] = Field(default_factory=list)
    specialist_lenses: List[BriefPackLensSchema] = Field(default_factory=list)
    # Invariant enforced and asserted in tests: private specialist memories are never read.
    private_memory_accessed: Literal[False] = False


class LayerAResultSchema(SchemaBase):
    passed: bool
    citation_check: Dict[str, Any] = Field(default_factory=dict)
    grounding_check: Dict[str, Any] = Field(default_factory=dict)
    channel_violations: List[str] = Field(default_factory=list)
    embargo_or_voice_violations: List[str] = Field(default_factory=list)


class LayerBCritiqueSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reasoning: str = Field(..., min_length=1)
    factual_grounding: int = Field(..., ge=1, le=5)
    audience_fit: int = Field(..., ge=1, le=5)
    format_fit: int = Field(..., ge=1, le=5)
    voice_compliance: int = Field(..., ge=1, le=5)
    claim_safety: int = Field(..., ge=1, le=5)
    approved: bool
    revision_instructions: List[str] = Field(default_factory=list)


class VerificationReportSchema(SchemaBase):
    layer_a: LayerAResultSchema
    layer_b: Optional[LayerBCritiqueSchema] = None
    overall_passed: bool
    issues: List[str] = Field(default_factory=list)


class RevisionStepSchema(SchemaBase):
    iteration: int = Field(..., ge=1)
    triggered_by: Literal["layer_a", "layer_b", "human_review"]
    issues: List[str] = Field(default_factory=list)


class SocialOptionsSchema(RequestSchema):
    """Optional content-studio configuration carried by /api/run for agent_type='social'."""

    content_type: ContentType = "social_linkedin"
    audience_persona: PersonaId = "enterprise_cto"
    custom_persona: Optional[AudiencePersonaProfile] = None
    quality_mode: QualityMode = "fast"
    hitl_mode: HitlMode = "post_hoc"
    voice_rules: Optional[VoiceRulesSchema] = None
    inline_briefs: List[InlineBriefItemSchema] = Field(default_factory=list, max_length=6)
    include_cross_agent_lenses: List[Literal["branding", "product_marketing", "pr"]] = Field(default_factory=list, max_length=3)
    standing_rules: List[StrictStr] = Field(default_factory=list, max_length=6)
    save_standing_rules: StrictBool = False

    @model_validator(mode="after")
    def _validate_custom_persona(self):
        if self.audience_persona == "custom" and self.custom_persona is None:
            raise ValueError("custom_persona is required when audience_persona is 'custom'")
        return self


class ContentStudioRequestSchema(StrictRequestSchema):
    """Canonical strict payload for POST /api/v1/agents/social/content."""

    goal: StrictStr = Field(..., min_length=1, max_length=4000)
    content_type: ContentType = "social_linkedin"
    audience_persona: PersonaId = "enterprise_cto"
    custom_persona: Optional[AudiencePersonaProfile] = None
    quality_mode: QualityMode = "standard"
    hitl_mode: HitlMode = "post_hoc"
    thread_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)
    voice_rules: Optional[VoiceRulesSchema] = None
    inline_briefs: List[InlineBriefItemSchema] = Field(default_factory=list, max_length=6)
    include_cross_agent_lenses: List[Literal["branding", "product_marketing", "pr"]] = Field(
        default_factory=lambda: ["branding", "product_marketing"],
        max_length=3,
    )
    standing_rules: List[StrictStr] = Field(default_factory=list, max_length=6)
    save_standing_rules: StrictBool = False
    async_mode: StrictBool = False

    @model_validator(mode="after")
    def _validate_custom_persona(self):
        if self.audience_persona == "custom" and self.custom_persona is None:
            raise ValueError("custom_persona is required when audience_persona is 'custom'")
        return self


class ContentResumeRequestSchema(StrictRequestSchema):
    approved: StrictBool
    feedback: StrictStr = Field(default="", max_length=2000)
    max_extra_revisions: StrictInt = Field(default=1, ge=0, le=2)


class SocialContentResponseSchema(SchemaBase):
    success: bool = True
    status: Literal["completed", "interrupted"] = "completed"
    thread_id: str
    decision_id: Optional[str] = None
    content_type: ContentType
    audience_persona: PersonaId
    quality_mode: QualityMode
    hitl_mode: HitlMode
    deliverable: Optional[DeliverableUnion] = None
    outline: Optional[ContentOutlineSchema] = None
    brief_pack: BriefPackSchema
    verification: VerificationReportSchema
    revisions: List[RevisionStepSchema] = Field(default_factory=list)
    escalated: bool = False
    escalation_reason: Optional[str] = None
    review_required: bool = False
    interrupt_payload: Optional[Dict[str, Any]] = None
    confidence: Literal["High", "Medium", "Low"] = "High"
    notice: Optional[str] = None
    evidence_ids: List[str] = Field(default_factory=list)
    facts_retrieved: int = 0
    calls_used: int = 0
    recalled_rule_ids: List[str] = Field(default_factory=list)
    telemetry: Dict[str, Any] = Field(default_factory=dict)
