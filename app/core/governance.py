"""
Shared CMO governance evaluation engine (Phase 3, Item 050).

Single source of truth for escalation decisions across workflow.py, chat.py, and triage.py:
- Consistent check order: high-risk/claim-risk terms -> stripped citations -> unverified claims -> low confidence.
- Word-boundary matched legal, regulatory, and predatory/unverified claim risk phrases.
- Preserves model `risks` separately from `escalation_reason`.
"""

import re
from typing import Iterable, Optional, Tuple

from app.core.security import clean_invisible_characters

_HIGH_RISK_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    # Core 6 legal / regulatory / pricing-war triggers
    ("legal", re.compile(r"\blegal\b", re.I)),
    ("lawsuit", re.compile(r"\blawsuit\b", re.I)),
    ("compliance breach", re.compile(r"\bcompliance\s+breach\b", re.I)),
    ("misleading", re.compile(r"\bmisleading\b", re.I)),
    ("defamation", re.compile(r"\bdefamation\b", re.I)),
    ("price war", re.compile(r"\bprice\s+war\b", re.I)),
    # Expanded legal, regulatory, and claim-risk synonyms
    ("litigation", re.compile(r"\blitigation\b", re.I)),
    ("cease and desist", re.compile(r"\bcease\s+and\s+desist\b", re.I)),
    ("subpoena", re.compile(r"\bsubpoena\b", re.I)),
    ("regulatory violation", re.compile(r"\bregulatory\s+violation\b", re.I)),
    ("data breach", re.compile(r"\bdata\s+breach\b", re.I)),
    ("antitrust", re.compile(r"\bantitrust\b", re.I)),
    ("ftc investigation", re.compile(r"\bftc\s+investigation\b", re.I)),
    ("false advertising", re.compile(r"\bfalse\s+advertising\b", re.I)),
    ("libel", re.compile(r"\blibel\b", re.I)),
    ("slander", re.compile(r"\bslander\b", re.I)),
    ("trademark infringement", re.compile(r"\btrademark\s+infringement\b", re.I)),
    ("patent infringement", re.compile(r"\bpatent\s+infringement\b", re.I)),
    ("predatory pricing", re.compile(r"\bpredatory\s+pricing\b", re.I)),
    ("below-cost pricing", re.compile(r"\bbelow[\s-]+cost\s+pricing\b", re.I)),
    ("100% uptime guarantee", re.compile(r"\b100%\s+uptime\s+guarantee\b", re.I)),
    ("guaranteed 100% uptime", re.compile(r"\bguaranteed\s+100%\s+uptime\b", re.I)),
    ("zero downtime guarantee", re.compile(r"\bzero[\s-]+downtime\s+guarantee\b", re.I)),
    ("embargoed", re.compile(r"\bembargoed\b", re.I)),
)


def evaluate_governance(
    confidence: str,
    *,
    texts: Iterable[str] = (),
    risks: str = "",
    invalid_evidence_ids_count: int = 0,
    unsupported_claims_count: int = 0,
) -> Tuple[bool, Optional[str]]:
    """Determine whether a workflow output requires human CMO ratification."""
    parts = [p for p in texts if p]
    if risks:
        parts.append(risks)
    scan_text = clean_invisible_characters(" ".join(parts))

    for label, pattern in _HIGH_RISK_PATTERNS:
        if pattern.search(scan_text):
            return True, f"High-risk factor detected ('{label}') — requires CMO ratification."

    if int(invalid_evidence_ids_count or 0) > 0:
        return (
            True,
            f"Invalid evidence citations stripped ({int(invalid_evidence_ids_count)}) — requires CMO ratification.",
        )

    if int(unsupported_claims_count or 0) > 0:
        return (
            True,
            f"Unverified factual claims detected ({int(unsupported_claims_count)}) — requires CMO ratification.",
        )

    if (confidence or "").strip().lower() == "low":
        return True, "Low decision confidence — requires CMO ratification."

    return False, None
