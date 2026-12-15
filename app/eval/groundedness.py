"""M9.8 deterministic groundedness — design_doc §9.16.

Thin re-export over `app.core.grounding_verifier` (promoted in Phase 3, Item 048)
so offline evals and runtime verification share one boundary-aware implementation.
"""

from app.core.grounding_verifier import (
    _PATTERNS,
    check,
    extract_claims,
    verify_grounding,
)

__all__ = ["_PATTERNS", "extract_claims", "verify_grounding", "check"]


if __name__ == "__main__":
    facts = [
        {
            "content": "Empirical Pricing & Rate Card Terms: $1.99/hr.",
            "source_url": "https://www.voltagepark.com/",
        }
    ]

    ok = check("Voltage Park lists $1.99/hr (https://www.voltagepark.com/).", facts)
    assert ok["grounded"] and ok["checked"] >= 2, ok

    bad = check("Voltage Park lists $1.49/hr on H100 hardware.", facts)
    assert not bad["grounded"], bad
    assert {c["value"] for c in bad["unsupported"]} >= {"$1.49"}, bad["unsupported"]

    assert check("They are positioned as a premium provider.", facts)["vacuous"]
    print("groundedness.py self-check OK")
