"""Audience Persona Engine for the upgraded Social & Content Studio (Phase 4, Item 056)."""

from typing import Dict, List, Optional

from app.core.social_schemas import AudiencePersonaProfile

PERSONA_PROFILES: Dict[str, AudiencePersonaProfile] = {
    "enterprise_cto": AudiencePersonaProfile(
        persona_id="enterprise_cto",
        label="Enterprise CTO / VP of Infrastructure",
        tone="Architectural, quantified, risk-aware executive authority without marketing fluff",
        vocabulary_register="enterprise architecture, SLA, deterministic failover, multi-tenant isolation, TCO",
        proof_density="high_empirical",
        anticipated_objections=[
            "Unclear compliance posture or missing audit trail",
            "Vendor lock-in and unverified uptime guarantees",
            "Hidden egress or cluster scaling costs",
        ],
        forbidden_phrases=[
            "game-changer",
            "revolutionary",
            "insane deal",
            "trust us",
            "100% risk-free",
            "guaranteed",
            "lol",
        ],
        cta_style="Invite an architecture review or technical PoC with verified benchmarks",
    ),
    "ml_infra_engineer": AudiencePersonaProfile(
        persona_id="ml_infra_engineer",
        label="ML Infrastructure & Systems Engineer",
        tone="Direct, practitioner-to-practitioner, deeply technical and concrete",
        vocabulary_register="InfiniBand, NVLink, Slurm, Kubernetes, PCIe, HBM3e, tensor parallelism, throughput",
        proof_density="high_empirical",
        anticipated_objections=[
            "Vague marketing claims without hardware topology or interconnect specs",
            "Driver, container runtime, or orchestrator friction",
            "Opaque throttling or noisy-neighbor contention",
        ],
        forbidden_phrases=[
            "world-class",
            "magic",
            "seamless synergy",
            "best in the world",
            "super cool",
        ],
        cta_style="Point to CLI quickstart, benchmark methodology, or reproducible cluster spec",
    ),
    "startup_founder": AudiencePersonaProfile(
        persona_id="startup_founder",
        label="AI Startup Founder",
        tone="Clear, momentum-oriented, capital-efficient and practical",
        vocabulary_register="runway, unit economics, iteration velocity, predictable per-hour pricing, ship fast",
        proof_density="balanced",
        anticipated_objections=[
            "Upfront minimum commitments slowing iteration",
            "Surprise billing spikes during training/eval bursts",
            "Long enterprise onboarding queues",
        ],
        forbidden_phrases=[
            "bureaucratic",
            "legacy synergy",
            "100% guaranteed",
            "unlimited free",
        ],
        cta_style="Offer fast self-serve capacity validation and transparent cost breakdown",
    ),
    "dev_community": AudiencePersonaProfile(
        persona_id="dev_community",
        label="Open-Source Developer Community",
        tone="Candid, build-in-public, curiosity-driven and allergic to corporate hype",
        vocabulary_register="reproducible, open weights, CUDA, container image, CLI flags, transparent trade-offs",
        proof_density="balanced",
        anticipated_objections=[
            "Astroturfing or vague promotional copy masquerading as engineering notes",
            "Closed tooling lock-in or missing reproducible artifacts",
        ],
        forbidden_phrases=[
            "synergy",
            "disruptive paradigm",
            "best-in-class",
            "crushing competitors",
            "#1 platform",
        ],
        cta_style="Share reproducible repo/snippet and ask practitioners what workloads they are testing",
    ),
    "procurement_buyer": AudiencePersonaProfile(
        persona_id="procurement_buyer",
        label="Enterprise Procurement & Legal Buyer",
        tone="Measured, auditable, contractually precise and conservative on superlatives",
        vocabulary_register="contractual SLA, invoice transparency, vendor risk, SOC 2, ISO/IEC 27001, renewal terms",
        proof_density="high_empirical",
        anticipated_objections=[
            "Unverified compliance claims or missing certification scope",
            "Unclear liability, data deletion, or billing terms",
        ],
        forbidden_phrases=[
            "guaranteed",
            "zero risk",
            "unbeatable",
            "cheapest ever",
            "trust me",
        ],
        cta_style="Offer formal security documentation packet and pricing schedule review",
    ),
    "sovereign_govt_buyer": AudiencePersonaProfile(
        persona_id="sovereign_govt_buyer",
        label="Sovereign Cloud & Public-Sector Buyer",
        tone="Formal, policy-compliant, sovereignty- and residency-first",
        vocabulary_register="data residency, domestic jurisdiction, air-gapped auditability, MeitY, CERT-In, sovereign compute",
        proof_density="high_empirical",
        anticipated_objections=[
            "Cross-border metadata telemetry or foreign control-plane dependencies",
            "Unverified domestic accreditation claims",
        ],
        forbidden_phrases=[
            "move fast and break things",
            "hype",
            "guaranteed compliance",
            "lol",
        ],
        cta_style="Invite sovereign deployment briefing with compliance and residency artifacts",
    ),
}


def resolve_persona(
    persona_id: str,
    custom_persona: Optional[AudiencePersonaProfile] = None,
) -> AudiencePersonaProfile:
    """Resolve a canonical persona profile or validate a custom caller profile."""
    key = (persona_id or "").strip().lower()
    if key == "custom":
        if custom_persona is None:
            raise ValueError("custom_persona must be provided when audience_persona='custom'")
        return custom_persona
    if key not in PERSONA_PROFILES:
        raise ValueError(f"Unknown audience persona: {persona_id!r}")
    return PERSONA_PROFILES[key]


def render_persona_directive(
    profile: AudiencePersonaProfile,
    standing_rules: Optional[List[str]] = None,
) -> str:
    """Render persona rules and caller standing rules into a concise system prompt block."""
    objections = "; ".join(profile.anticipated_objections) or "None specified"
    forbidden = ", ".join(profile.forbidden_phrases) or "None"
    lines = [
        f"Audience Persona: {profile.label} ({profile.persona_id})",
        f"- Tone: {profile.tone}",
        f"- Vocabulary register: {profile.vocabulary_register}",
        f"- Proof density: {profile.proof_density}",
        f"- Anticipated objections to address strictly from evidence: {objections}",
        f"- Forbidden phrases (never use): {forbidden}",
        f"- CTA style: {profile.cta_style}",
    ]
    if standing_rules:
        cleaned = [r.strip() for r in standing_rules if r and r.strip()]
        if cleaned:
            lines.append("Standing user voice rules:")
            lines.extend(f"  * {rule}" for rule in cleaned)
    return "\n".join(lines)
