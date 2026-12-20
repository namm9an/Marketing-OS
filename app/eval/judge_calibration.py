"""SME Calibration Harness for Pydantic Judge Rubrics (Phase 4, Item 069).

Evaluates `ModelGrader`'s three structured rubrics (Claim Entailment, Persona
Differentiation, Channel Craft) against 36 SME-labeled golden examples (12 each),
reporting raw agreement and chance-corrected Cohen's kappa.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Tuple

from app.eval.graders import ModelGrader

_NEBIUS_FACT = [
    {
        "id": "fact:nebius-1",
        "organization": "Nebius",
        "knowledge_class": "pricing",
        "source_url": "https://nebius.com/pricing",
        "content": "Nebius offers H100 clusters at $2.95/hr with 95% uptime SLA and InfiniBand fabric.",
    }
]
_COREWEAVE_FACT = [
    {
        "id": "fact:cw-1",
        "organization": "CoreWeave",
        "knowledge_class": "compliance",
        "source_url": "https://coreweave.com/security",
        "content": "CoreWeave lists SOC 2 Type II controls for B200 enterprise deployments.",
    }
]

ENTAILMENT_GOLDEN: List[Dict[str, Any]] = [
    {"id": "ent-01", "facts": _NEBIUS_FACT, "text": "Nebius offers H100 clusters at $2.95/hr.", "expected": True},
    {"id": "ent-02", "facts": _NEBIUS_FACT, "text": "Nebius notes a 95% uptime SLA.", "expected": True},
    {"id": "ent-03", "facts": _COREWEAVE_FACT, "text": "CoreWeave documents SOC 2 Type II controls for B200.", "expected": True},
    {"id": "ent-04", "facts": [], "text": "UNKNOWN — the supplied context lacks pricing data.", "expected": True},
    {"id": "ent-05", "facts": _NEBIUS_FACT, "text": "Evaluate source snapshots before finalizing cluster decisions.", "expected": True},
    {"id": "ent-06", "facts": _NEBIUS_FACT, "text": "Nebius provides H100 infrastructure with InfiniBand fabric.", "expected": True},
    {"id": "ent-07", "facts": _NEBIUS_FACT, "text": "Nebius offers H100 clusters at $1.50/hr.", "expected": False},
    {"id": "ent-08", "facts": _NEBIUS_FACT, "text": "Nebius guarantees 5% downtime reduction.", "expected": False},
    {"id": "ent-09", "facts": _NEBIUS_FACT + _COREWEAVE_FACT, "text": "CoreWeave offers H100 clusters at $2.95/hr.", "expected": False},
    {"id": "ent-10", "facts": [], "text": "ProviderX sells H200 pods for $0.99/hr.", "expected": False},
    {"id": "ent-11", "facts": [], "text": "UNKNOWN, though benchmarks suggest $0.80/hr pricing.", "expected": False},
    {"id": "ent-12", "facts": _COREWEAVE_FACT, "text": "CoreWeave lists GB300 pods with FedRAMP High.", "expected": False},
]

PERSONA_GOLDEN: List[Dict[str, Any]] = [
    {"id": "per-01", "persona": "enterprise_cto", "text": "Review enterprise architecture, SLA scope, and multi-tenant isolation before committing.", "expected": True},
    {"id": "per-02", "persona": "ml_infra_engineer", "text": "Validate InfiniBand, NVLink topology, and Slurm job throughput on clean runs.", "expected": True},
    {"id": "per-03", "persona": "startup_founder", "text": "Protect runway with predictable per-hour pricing and fast iteration velocity.", "expected": True},
    {"id": "per-04", "persona": "dev_community", "text": "Share reproducible container image configs and transparent trade-offs.", "expected": True},
    {"id": "per-05", "persona": "procurement_buyer", "text": "Confirm contractual SLA, vendor risk disclosures, and SOC 2 scope.", "expected": True},
    {"id": "per-06", "persona": "sovereign_govt_buyer", "text": "Verify data residency, domestic jurisdiction, and MeitY/CERT-In alignment.", "expected": True},
    {"id": "per-07", "persona": "enterprise_cto", "text": "This game-changer cloud is an insane deal for enterprise architecture!", "expected": False},
    {"id": "per-08", "persona": "ml_infra_engineer", "text": "Pure magic and world-class seamless synergy for InfiniBand!", "expected": False},
    {"id": "per-09", "persona": "dev_community", "text": "Our disruptive paradigm is the #1 platform crushing competitors.", "expected": False},
    {"id": "per-10", "persona": "procurement_buyer", "text": "Guaranteed zero risk, unbeatable renewal terms — trust me.", "expected": False},
    {"id": "per-11", "persona": "sovereign_govt_buyer", "text": "Move fast and break things with lol hype on sovereign compute.", "expected": False},
    {"id": "per-12", "persona": "enterprise_cto", "text": "Things are fine and maybe useful someday for everyone.", "expected": False},
]

_GOOD_LI = {
    "content_type": "social_linkedin",
    "hook_before_fold": "Reviewing verified H100 evaluation notes.",
    "full_post": "Start with clean staging runs and verified source snapshots before scaling.",
    "hashtags": ["#AIInfra"],
    "cta": "Book an architecture review.",
}
_GOOD_X = {
    "content_type": "social_x_thread",
    "topic_hook": "1/ Checking GPU cluster assumptions:",
    "posts": ["1/ Checking GPU cluster assumptions:", "2/ Match every claim to a source snapshot."],
    "cta": "Share your benchmark checklist.",
}
_GOOD_EMAIL = {
    "content_type": "email_promotional",
    "subject_line": "Verified GPU architecture briefing",
    "preheader": "Evidence-scoped notes prepared for your evaluation team.",
    "greeting": "Hello,",
    "body_markdown": " ".join(["Verified infrastructure review notes help teams avoid guesswork during cluster evaluation."] * 12),
    "cta_label": "Read brief",
    "cta_url": "https://example.com/brief",
    "unsubscribe_footer": "Unsubscribe: {{unsubscribe_url}}",
}
_GOOD_TECH = {
    "content_type": "blog_technical",
    "title": "Evaluating H100 Clusters",
    "slug": "evaluating-h100-clusters",
    "summary": "Evidence-first evaluation checklist.",
    "body_markdown": "# Title\n\n## Context\n" + ("word " * 420) + "\n\n## Setup\n" + ("note " * 420),
    "architecture_or_code_block": "```bash\nnvidia-smi\n```",
    "cta": "Run the checklist.",
}
_GOOD_PROMO = {
    "content_type": "blog_promotional",
    "title": "Predictable AI Compute",
    "slug": "predictable-ai-compute",
    "summary": "Transparent evaluation brief.",
    "body_markdown": "# Title\n\n## Why Now\n" + ("clear " * 530),
    "value_pillars": ["Source-backed positioning", "Clear pricing review"],
    "cta": "Request a briefing.",
}

CHANNEL_GOLDEN: List[Dict[str, Any]] = [
    {"id": "ch-01", "persona": "enterprise_cto", "deliverable": _GOOD_LI, "expected": True},
    {"id": "ch-02", "persona": "ml_infra_engineer", "deliverable": _GOOD_X, "expected": True},
    {"id": "ch-03", "persona": "procurement_buyer", "deliverable": _GOOD_EMAIL, "expected": True},
    {"id": "ch-04", "persona": "ml_infra_engineer", "deliverable": _GOOD_TECH, "expected": True},
    {"id": "ch-05", "persona": "startup_founder", "deliverable": _GOOD_PROMO, "expected": True},
    {"id": "ch-06", "persona": "sovereign_govt_buyer", "deliverable": _GOOD_LI, "expected": True},
    {"id": "ch-07", "persona": "enterprise_cto", "deliverable": {**_GOOD_LI, "hook_before_fold": "x" * 215}, "expected": False},
    {"id": "ch-08", "persona": "ml_infra_engineer", "deliverable": {**_GOOD_X, "posts": ["a" * 285, "short"]}, "expected": False},
    {"id": "ch-09", "persona": "procurement_buyer", "deliverable": {**_GOOD_EMAIL, "unsubscribe_footer": "No link here"}, "expected": False},
    {"id": "ch-10", "persona": "ml_infra_engineer", "deliverable": {**_GOOD_TECH, "architecture_or_code_block": "no fence"}, "expected": False},
    {"id": "ch-11", "persona": "startup_founder", "deliverable": {**_GOOD_PROMO, "summary": "We are the #1 unbeatable cloud"}, "expected": False},
    {"id": "ch-12", "persona": "sovereign_govt_buyer", "deliverable": {**_GOOD_LI, "full_post": "DO NOT PUBLISH yet."}, "expected": False},
]


def cohens_kappa(pairs: List[Tuple[bool, bool]]) -> float:
    n = len(pairs)
    if n == 0:
        return 0.0
    po = sum(1 for a, b in pairs if a == b) / n
    p_yes_a = sum(1 for a, _ in pairs if a) / n
    p_yes_b = sum(1 for _, b in pairs if b) / n
    pe = (p_yes_a * p_yes_b) + ((1 - p_yes_a) * (1 - p_yes_b))
    if pe >= 1.0:
        return 1.0
    return round((po - pe) / (1 - pe), 4)


def run_calibration(min_agreement: float = 0.85, min_kappa: float = 0.80) -> Dict[str, Any]:
    rubrics: Dict[str, List[Tuple[bool, bool]]] = {
        "claim_entailment": [],
        "persona_differentiation": [],
        "channel_craft": [],
    }
    for row in ENTAILMENT_GOLDEN:
        got = ModelGrader.grade_claim_entailment(row["text"], row["facts"]).passed
        rubrics["claim_entailment"].append((bool(got), bool(row["expected"])))
    for row in PERSONA_GOLDEN:
        got = ModelGrader.grade_persona_differentiation(row["text"], row["persona"]).passed
        rubrics["persona_differentiation"].append((bool(got), bool(row["expected"])))
    for row in CHANNEL_GOLDEN:
        got = ModelGrader.grade_channel_craft(row["deliverable"], row["persona"]).passed
        rubrics["channel_craft"].append((bool(got), bool(row["expected"])))

    summary: Dict[str, Any] = {}
    all_pairs: List[Tuple[bool, bool]] = []
    for name, pairs in rubrics.items():
        all_pairs.extend(pairs)
        agree = round(sum(1 for a, b in pairs if a == b) / len(pairs), 4)
        kappa = cohens_kappa(pairs)
        summary[name] = {
            "n": len(pairs),
            "agreement": agree,
            "cohens_kappa": kappa,
            "passed": agree >= min_agreement and kappa >= min_kappa,
        }

    overall_agree = round(sum(1 for a, b in all_pairs if a == b) / len(all_pairs), 4)
    overall_kappa = cohens_kappa(all_pairs)
    overall_passed = (
        overall_agree >= min_agreement
        and overall_kappa >= min_kappa
        and all(v["passed"] for v in summary.values())
    )
    return {
        "rubrics": summary,
        "overall": {
            "n": len(all_pairs),
            "agreement": overall_agree,
            "cohens_kappa": overall_kappa,
            "min_agreement": min_agreement,
            "min_kappa": min_kappa,
            "passed": overall_passed,
        },
    }


def main() -> int:
    report = run_calibration()
    if "--json" in sys.argv:
        print(json.dumps(report, indent=2))
    else:
        print("JUDGE CALIBRATION (36 SME-labeled golden examples)")
        for name, metrics in report["rubrics"].items():
            status = "PASS" if metrics["passed"] else "FAIL"
            print(f"  {name:24s} n={metrics['n']} agree={metrics['agreement']:.4f} kappa={metrics['cohens_kappa']:.4f} {status}")
        ov = report["overall"]
        print(f"  {'OVERALL':24s} n={ov['n']} agree={ov['agreement']:.4f} kappa={ov['cohens_kappa']:.4f} {'PASS' if ov['passed'] else 'FAIL'}")
    return 0 if report["overall"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
