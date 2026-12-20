"""
Deterministic runtime grounding verifier (Phase 3, Item 048).

Promotes M9.8's offline groundedness check into a runtime verifier used across
run_agent, chat, triage, and digest:
- Boundary-aware matching so "5%" never matches "95%", "$10" never matches "$100",
  "B200" never matches "GB200", "L4" never matches "L40S", and "2x" never matches "12x".
- Expanded factual token patterns: URLs, currency, rates, percentages, GPU SKUs,
  years, memory/bandwidth specs, compliance certifications, and comparative multipliers.
- Per-cited-fact verification when `cited_ids` is supplied.
- Clause-level organization attribution checks to catch cross-entity recombination
  (e.g., attaching RunPod's rate card to Nebius).
"""

import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.memory.graph import _ORG_ALIASES

_PATTERNS: Dict[str, re.Pattern[str]] = {
    "url": re.compile(r"https?://[^\s\)\]\"'>,]+"),
    "currency": re.compile(r"[₹$€£]\s?\d[\d,]*(?:\.\d+)?"),
    "rate": re.compile(r"\d[\d,]*(?:\.\d+)?\s*/\s*(?:hr|hour|mo|month|yr|year)\b", re.I),
    "percentage": re.compile(r"\d+(?:\.\d+)?\s?%"),
    "gpu_sku": re.compile(
        r"\b(?:GB300|GB200|GH200|B200|H200|H100|A100|L40S|L40|L4|HGX|RTX\s?\d{4})\b",
        re.I,
    ),
    "year": re.compile(r"\b(?:19|20)\d{2}\b"),
    "memory_spec": re.compile(
        r"\b\d+(?:\.\d+)?\s?(?:GB|TB|GiB|TiB|Gbps|Tbps|MB/s|GB/s)\b",
        re.I,
    ),
    "compliance_cert": re.compile(
        r"\b(?:SOC\s?[123](?:\s+Type\s+(?:I{1,2}|[12]))?|"
        r"ISO(?:/IEC)?\s?\d{4,5}(?:-\d+)?|"
        r"HIPAA|FedRAMP(?:\s+(?:Low|Moderate|High))?|"
        r"PCI[\s-]?DSS|CERT-In|MeitY)\b",
        re.I,
    ),
    "comparative_multiplier": re.compile(r"\b\d+(?:\.\d+)?\s?x\b", re.I),
}

# Safe additional proper-noun aliases (never generic English words like "together" or "vast").
_EXTRA_ORG_ALIASES: Dict[str, str] = {
    "crusoe": "Crusoe Cloud",
}


_ZERO_WIDTH_RE = re.compile(r"[\u200B-\u200F\u202A-\u202E\u2060\uFEFF\u00AD\u180E\uFFF9-\uFFFB]+")


def _strip_zw(text: str) -> str:
    return _ZERO_WIDTH_RE.sub("", text or "")


def _compact_key(text: str) -> str:
    return re.sub(r"\s+", "", _strip_zw(text).lower())


def _norm_space(text: str) -> str:
    return re.sub(r"\s+", " ", _strip_zw(text).lower())


def _alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _strip_zw(text).lower())


def extract_claims(answer: str) -> List[Dict[str, str]]:
    """Every checkable token in an answer, tagged by kind."""
    claims: List[Dict[str, str]] = []
    seen: Set[Tuple[str, str]] = set()
    raw = _strip_zw(answer)
    for kind, pattern in _PATTERNS.items():
        for match in pattern.findall(raw):
            value = (match if isinstance(match, str) else match[0]).strip()
            if kind == "url":
                value = value.rstrip(".,;:")
            if not value:
                continue
            key = (kind, _compact_key(value.rstrip("/")) if kind == "url" else _compact_key(value))
            if key not in seen:
                seen.add(key)
                claims.append({"kind": kind, "value": value})
    return claims


def _build_token_pattern(kind: str, value: str) -> re.Pattern[str]:
    low = re.sub(r"\s+", " ", value.strip().lower())
    if kind == "url":
        u = _compact_key(low).rstrip("/.,;:")
        return re.compile(
            rf"(?<![a-z0-9]){re.escape(u)}/?(?![a-z0-9._~:/?#\[\]@!$&'()*+,;=-])"
        )
    if kind == "currency":
        sym = low[0]
        num = _compact_key(low[1:])
        return re.compile(rf"(?<![\d.,]){re.escape(sym)}\s*{re.escape(num)}(?![\d,]|(?:\.\d))")
    if kind == "rate":
        compact = _compact_key(low)
        num, unit = compact.split("/", 1)
        return re.compile(rf"(?<![\d.,]){re.escape(num)}\s*/\s*{re.escape(unit)}(?![a-z0-9])")
    if kind == "percentage":
        num = _compact_key(low).rstrip("%")
        return re.compile(rf"(?<![\d.,]){re.escape(num)}\s*%(?![\d])")
    if kind == "year":
        return re.compile(rf"(?<![\d.,]){re.escape(low)}(?![\d.,])")
    if kind == "memory_spec":
        m = re.match(r"^(\d+(?:\.\d+)?)\s*(.+)$", low)
        if m:
            return re.compile(
                rf"(?<![a-z0-9.,]){re.escape(m.group(1))}\s*{re.escape(m.group(2))}(?![a-z0-9]|(?:\.\d))"
            )
    if kind == "comparative_multiplier":
        num = _compact_key(low).rstrip("x")
        return re.compile(rf"(?<![a-z0-9.,]){re.escape(num)}\s*x(?![a-z0-9])")
    if kind == "gpu_sku":
        if low.startswith("rtx"):
            digits = low[3:].strip()
            return re.compile(rf"(?<![a-z0-9])rtx\s*{re.escape(digits)}(?![a-z0-9])")
        return re.compile(rf"(?<![a-z0-9]){re.escape(low)}(?![a-z0-9])")
    if kind == "compliance_cert":
        parts = [p for p in re.split(r"[\s-]+", low) if p]
        escaped_parts: List[str] = []
        for p in parts:
            m = re.match(r"^(soc|iso(?:/iec)?)(\d+(?:-\d+)?)$", p)
            if m:
                escaped_parts.append(rf"{re.escape(m.group(1))}\s*{re.escape(m.group(2))}")
            else:
                escaped_parts.append(re.escape(p))
        body = r"[\s-]*".join(escaped_parts)
        return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")
    return re.compile(rf"(?<![a-z0-9]){re.escape(low)}(?![a-z0-9])")


def _claim_in_text(kind: str, value: str, norm_text: str) -> bool:
    return bool(_build_token_pattern(kind, value).search(norm_text))


def _facts_haystack(facts: List[Dict[str, Any]]) -> str:
    return _norm_space(
        " ".join(
            f"{f.get('content', '')} {f.get('source_url') or ''}" for f in (facts or [])
        )
    )


def _build_org_alias_map(facts: List[Dict[str, Any]]) -> Dict[str, str]:
    alias_map: Dict[str, str] = {**_ORG_ALIASES, **_EXTRA_ORG_ALIASES}
    for canon in list(alias_map.values()):
        alias_map[canon.lower()] = canon
    for f in facts or []:
        org = (f.get("organization") or "").strip()
        if org:
            low = org.lower()
            canon = alias_map.get(low, org)
            alias_map[low] = canon
    return alias_map


def _orgs_in_text(text: str, alias_map: Dict[str, str]) -> Set[str]:
    low = _norm_space(text)
    found: Set[str] = set()
    for alias, canon in alias_map.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", low):
            found.add(canon)
    return found


def _fact_matches_org(fact: Dict[str, Any], canonical_org: str, alias_map: Dict[str, str]) -> bool:
    org_col = (fact.get("organization") or "").strip().lower()
    if org_col:
        if org_col == canonical_org.lower() or alias_map.get(org_col) == canonical_org:
            return True
    aliases = [a for a, c in alias_map.items() if c == canonical_org]
    if canonical_org.lower() not in aliases:
        aliases.append(canonical_org.lower())
    content_low = _norm_space(fact.get("content", ""))
    for alias in aliases:
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", content_low):
            return True
    url_alnum = _alnum(fact.get("source_url") or "")
    if url_alnum:
        for alias in aliases:
            a_alnum = _alnum(alias)
            if len(a_alnum) >= 4 and a_alnum in url_alnum:
                return True
    return False


def verify_grounding(
    answer: str,
    facts: List[Dict[str, Any]],
    *,
    cited_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Verify every checkable factual claim in `answer` against `facts`.

    When `cited_ids` is provided and non-empty, verification is scoped strictly to
    the cited facts (preventing claims drawn from un-cited rows). Clause-level
    organization attribution checks also reject cross-entity recombination.
    """
    all_facts = list(facts or [])
    if cited_ids:
        id_set = {str(cid) for cid in cited_ids}
        active_facts = [f for f in all_facts if str(f.get("id", "")) in id_set]
    else:
        active_facts = all_facts

    claims = extract_claims(answer)
    if not claims:
        return {
            "grounded": True,
            "checked": 0,
            "unsupported": [],
            "unsupported_count": 0,
            "vacuous": True,
        }

    haystack = _facts_haystack(active_facts)
    unsupported: List[Dict[str, str]] = []
    unsupported_keys: Set[Tuple[str, str]] = set()

    for claim in claims:
        if not _claim_in_text(claim["kind"], claim["value"], haystack):
            unsupported.append(dict(claim))
            unsupported_keys.add((claim["kind"], _compact_key(claim["value"])))

    # Clause-level cross-entity attribution check.
    # Split on sentence punctuation followed by whitespace/end (not decimals like $1.99 or URLs),
    # plus newlines and semicolons. When a sentence mentions multiple orgs, further split on
    # comparative conjunctions so swaps like "Nebius charges $1.99/hr while Voltage Park offers H100"
    # are attributed per sub-clause.
    alias_map = _build_org_alias_map(active_facts)
    if alias_map and active_facts:
        clean_answer = _strip_zw(answer)
        raw_clauses: List[str] = []
        for sentence in re.split(r"(?:[.!?](?:\s+|$)|[\n;]+)", clean_answer):
            sentence = sentence.strip()
            if not sentence:
                continue
            sent_orgs = _orgs_in_text(sentence, alias_map)
            if len(sent_orgs) > 1:
                sub_parts = re.split(
                    r"(?:,\s+|\s+(?:while|whereas|versus|vs\.?|but|compared\s+to|unlike)\s+)",
                    sentence,
                    flags=re.IGNORECASE,
                )
                raw_clauses.extend(p.strip() for p in sub_parts if p.strip())
            else:
                raw_clauses.append(sentence)
        for clause in raw_clauses:
            clause = clause.strip()
            if not clause:
                continue
            clause_orgs = _orgs_in_text(clause, alias_map)
            if len(clause_orgs) != 1:
                continue
            org = next(iter(clause_orgs))
            org_facts = [f for f in active_facts if _fact_matches_org(f, org, alias_map)]
            other_org_facts = [
                f for f in active_facts if not _fact_matches_org(f, org, alias_map)
            ]
            org_haystack = _facts_haystack(org_facts) if org_facts else ""
            for claim in extract_claims(clause):
                key = (claim["kind"], _compact_key(claim["value"]))
                if key in unsupported_keys:
                    continue
                if org_facts:
                    if not _claim_in_text(claim["kind"], claim["value"], org_haystack):
                        unsupported.append(
                            {
                                **claim,
                                "reason": f"attributed to {org} but absent from {org} facts",
                            }
                        )
                        unsupported_keys.add(key)
                elif other_org_facts:
                    unsupported.append(
                        {
                            **claim,
                            "reason": f"attributed to {org} with no retrieved {org} facts",
                        }
                    )
                    unsupported_keys.add(key)

    return {
        "grounded": len(unsupported) == 0,
        "checked": len(claims),
        "unsupported": unsupported,
        "unsupported_count": len(unsupported),
        "vacuous": False,
    }


def check(answer: str, facts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Backwards-compatible entry point for offline evals."""
    return verify_grounding(answer, facts)
