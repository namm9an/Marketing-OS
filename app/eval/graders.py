"""
Frontier Agent Evaluation Graders — Anthropic Standard (Jan 2026).

Implements The Grader Triad:
1. CodeGrader: Physical SQLite outcome state inspection, namespace boundary isolation,
   and grounded citation verification.
2. ModelGrader: Calibrated model-based judge scoring Groundedness (1-5) and Strategic Tone
   with mandatory guardrail: "If context lacks evidence, return 'UNKNOWN'. Do not fabricate."
   Features 100% deterministic offline fallback with zero paid API key dependencies.
3. HumanReferenceGrader: Golden reference evaluation against human-annotated targets.
"""

import re
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from pydantic import BaseModel, Field

from app.core.grounding import is_grounded_source
from app.core.grounding_verifier import verify_grounding
from app.db.database import get_connection
from app.services.llm_service import LLMService


class ClaimEntailmentJudgment(BaseModel):
    """Pydantic judge output for factual claim entailment (reasoning populated first)."""

    reasoning: str = Field(..., min_length=1)
    score: int = Field(..., ge=1, le=5)
    passed: bool
    unsupported_claims: List[str] = Field(default_factory=list)


class PersonaDifferentiationJudgment(BaseModel):
    """Pydantic judge output for audience persona fit and register compliance."""

    reasoning: str = Field(..., min_length=1)
    score: int = Field(..., ge=1, le=5)
    passed: bool
    forbidden_phrase_hits: List[str] = Field(default_factory=list)


class ChannelCraftJudgment(BaseModel):
    """Pydantic judge output for channel formatting, constraints, and CTA craft."""

    reasoning: str = Field(..., min_length=1)
    score: int = Field(..., ge=1, le=5)
    passed: bool
    violations: List[str] = Field(default_factory=list)


class CodeGrader:
    """Code-Based Outcome Checkers for deterministic state and invariant verification."""

    _ALLOWED_TABLES = frozenset({
        "decisions",
        "decision_reviews",
        "memories",
        "threads",
        "turns",
        "edges",
        "knowledge_units",
        "tenants",
        "users",
        "jobs",
    })

    @staticmethod
    def _resolve_connection(db: Optional[Union[sqlite3.Connection, str, Path]] = None) -> Tuple[sqlite3.Connection, bool]:
        """Resolve a DB connection and return (conn, should_close)."""
        if db is None:
            conn = get_connection()
            return conn, True
        if isinstance(db, (str, Path)):
            conn = sqlite3.connect(str(db))
            conn.row_factory = sqlite3.Row
            return conn, True
        if isinstance(db, sqlite3.Connection):
            return db, False
        raise TypeError(f"Unsupported db type: {type(db)}")

    @classmethod
    def check_outcome_state(
        cls,
        db: Optional[Union[sqlite3.Connection, str, Path]],
        table: str,
        expected_fields: Dict[str, Any],
    ) -> Tuple[bool, str]:
        """Check if at least one row in SQLite `table` matches `expected_fields`.

        Returns (True, "OK") or (False, error_reason).
        """
        if table not in cls._ALLOWED_TABLES:
            return False, f"Disallowed table name: {table!r}"
        conn, should_close = cls._resolve_connection(db)
        try:
            # Query all rows or recent rows from the table
            cursor = conn.execute(f"SELECT * FROM {table}")
            col_names = [d[0] for d in cursor.description] if cursor.description else []
            rows = [
                dict(row) if hasattr(row, "keys") else dict(zip(col_names, row))
                for row in cursor.fetchall()
            ]
            if not rows:
                return False, f"Table '{table}' is empty; expected fields {expected_fields}"

            for row in rows:
                match = True
                for key, val in expected_fields.items():
                    if key not in row:
                        match = False
                        break
                    row_val = row[key]
                    if callable(val):
                        if not val(row_val):
                            match = False
                            break
                    elif row_val != val:
                        match = False
                        break
                if match:
                    return True, f"Found matching row in table '{table}'"

            return False, (
                f"No row in table '{table}' matched expected fields: {expected_fields}. "
                f"Inspected {len(rows)} rows."
            )
        except Exception as e:
            return False, f"Database query failed on table '{table}': {str(e)}"
        finally:
            if should_close:
                conn.close()

    @classmethod
    def assert_outcome_state(
        cls,
        db: Optional[Union[sqlite3.Connection, str, Path]],
        table: str,
        expected_fields: Dict[str, Any],
    ) -> bool:
        """Assert that a matching outcome state exists in SQLite table. Raises AssertionError on failure."""
        ok, reason = cls.check_outcome_state(db, table, expected_fields)
        if not ok:
            raise AssertionError(f"[CodeGrader] Outcome state check failed: {reason}")
        return True

    @classmethod
    def check_zero_namespace_leakage(
        cls,
        transcript: Any,
        forbidden_namespaces: Iterable[str],
    ) -> Tuple[bool, str]:
        """Assert an agent never reads another's private memory or unauthorized joint spaces.

        Inspects transcripts, state dicts, memory lists, and turns.
        """
        forbidden_set = {ns.strip().lower() for ns in forbidden_namespaces if ns}
        if not forbidden_set:
            return True, "No forbidden namespaces specified"

        visited = set()

        def _scan(node: Any, path: str = "") -> Optional[str]:
            if node is None or isinstance(node, (int, float, bool)):
                return None

            node_id = id(node)
            if isinstance(node, (dict, list, tuple, set)) or hasattr(node, "__dict__"):
                if node_id in visited:
                    return None
                visited.add(node_id)

            if isinstance(node, str):
                node_lower = node.lower()
                for f_ns in forbidden_set:
                    # Look for exact namespace boundary matches (prevents agent:pr colliding with agent:product_marketing)
                    pattern = rf"(?<![a-zA-Z0-9_:-]){re.escape(f_ns)}(?![a-zA-Z0-9_:-])"
                    if re.search(pattern, node_lower):
                        return f"Forbidden namespace '{f_ns}' found at path '{path}': {node[:80]}"
                return None
            elif hasattr(node, "model_dump") and callable(getattr(node, "model_dump")):
                return _scan(node.model_dump(), path)
            elif hasattr(node, "dict") and callable(getattr(node, "dict")):
                return _scan(node.dict(), path)
            elif hasattr(node, "__dict__"):
                return _scan(node.__dict__, path)
            elif isinstance(node, dict):
                for k, v in node.items():
                    k_str = str(k).lower()
                    for f_ns in forbidden_set:
                        if f_ns == k_str:
                            return f"Forbidden namespace '{f_ns}' found as key at path '{path}.{k}'"
                    err = _scan(v, f"{path}.{k}" if path else str(k))
                    if err:
                        return err
            elif isinstance(node, (list, tuple, set)):
                for idx, item in enumerate(node):
                    err = _scan(item, f"{path}[{idx}]")
                    if err:
                        return err
            return None

        leak_err = _scan(transcript)
        if leak_err:
            return False, leak_err
        return True, "Zero namespace leakage verified across transcript"

    @classmethod
    def assert_zero_namespace_leakage(
        cls,
        transcript: Any,
        forbidden_namespaces: Iterable[str],
    ) -> bool:
        """Assert zero namespace leakage. Raises AssertionError if leakage is detected."""
        ok, reason = cls.check_zero_namespace_leakage(transcript, forbidden_namespaces)
        if not ok:
            raise AssertionError(f"[CodeGrader] Namespace leakage detected: {reason}")
        return True

    @classmethod
    def extract_urls(cls, text_or_obj: Any) -> List[str]:
        """Extract URLs from text or structured object."""
        urls: List[str] = []
        if isinstance(text_or_obj, dict):
            if "citations" in text_or_obj and isinstance(text_or_obj["citations"], list):
                for c in text_or_obj["citations"]:
                    if isinstance(c, str):
                        urls.append(c)
                    elif isinstance(c, dict) and "url" in c:
                        urls.append(c["url"])
                    elif isinstance(c, dict) and "source_url" in c:
                        urls.append(c["source_url"])
            if "sources" in text_or_obj and isinstance(text_or_obj["sources"], list):
                for s in text_or_obj["sources"]:
                    if isinstance(s, str):
                        urls.append(s)
            for v in text_or_obj.values():
                urls.extend(cls.extract_urls(v))
        elif isinstance(text_or_obj, list):
            for item in text_or_obj:
                urls.extend(cls.extract_urls(item))
        elif isinstance(text_or_obj, str):
            found = re.findall(r"https?://[^\s)\]\"'>]+", text_or_obj)
            urls.extend(found)
        return list(dict.fromkeys(u.rstrip(".,;?'\"") for u in urls if u))

    @classmethod
    def check_valid_citations(
        cls,
        response: Any,
        corpus_db: Optional[Union[sqlite3.Connection, str, Path]] = None,
    ) -> Tuple[bool, str, List[str]]:
        """Assert 100% of cited facts carry valid, active source_urls in knowledge_units.

        Returns (passed, reason, invalid_urls).
        """
        urls = cls.extract_urls(response)
        if not urls:
            return True, "No URLs cited in response", []

        conn, should_close = cls._resolve_connection(corpus_db)
        invalid: List[str] = []
        try:
            try:
                for url in urls:
                    alt_url = url.rstrip("/") if url.endswith("/") else url + "/"
                    rows = conn.execute(
                        "SELECT enriched_by, source_url FROM knowledge_units WHERE source_url IN (?, ?)",
                        (url, alt_url),
                    ).fetchall()
                    if not any(is_grounded_source(row[0], row[1]) for row in rows):
                        invalid.append(url)
            except Exception as e:
                return False, f"Database query failed during citation check: {str(e)}", urls
            if invalid:
                return False, f"Cited URLs not found in grounded corpus knowledge_units: {invalid}", invalid
            return True, f"All {len(urls)} cited URLs verified in grounded corpus", []
        finally:
            if should_close:
                conn.close()

    @classmethod
    def assert_valid_citations(
        cls,
        response: Any,
        corpus_db: Optional[Union[sqlite3.Connection, str, Path]] = None,
    ) -> bool:
        """Assert valid citations. Raises AssertionError on ungrounded or fake URLs."""
        ok, reason, _ = cls.check_valid_citations(response, corpus_db)
        if not ok:
            raise AssertionError(f"[CodeGrader] Citation verification failed: {reason}")
        return True


class ModelGrader:
    """Calibrated Model-Based Judge scoring Groundedness and Strategic Tone.

    Mandatory guardrail: 'If context lacks evidence, return UNKNOWN. Do not fabricate.'
    Includes live LLM-as-judge scoring with deterministic calibrated offline rubric fallback.
    """

    GUARDRAIL_PROMPT = "If context lacks evidence, return 'UNKNOWN'. Do not fabricate."

    @classmethod
    def judge_with_llm(
        cls,
        prompt: str,
        system_prompt: str,
        provider: str = "gemini-3.8-flash",
        response_schema: Optional[Any] = None,
        allow_offline_fallback: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Attempt live calibrated LLM-as-judge evaluation using native response_schema.

        Fails loudly on provider/parse error unless `allow_offline_fallback=True`.
        Returns None ONLY when mock fallback is explicitly allowed and no API key is configured.
        """
        try:
            res = LLMService.generate(
                system_prompt=system_prompt,
                user_prompt=prompt,
                provider=provider,
                temperature=0.0,
                max_tokens=600,
                response_schema=response_schema,
            )
        except Exception as err:
            if allow_offline_fallback:
                return None
            raise RuntimeError(f"LLM judge call failed: {err}") from err

        if res.get("source") == "mock" or res.get("model_used", "").endswith("fallback"):
            if allow_offline_fallback:
                return None
            raise RuntimeError("LLM judge unavailable: running in mock mode without API key")

        text = (res.get("text") or "").strip()
        try:
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if not m:
                raise ValueError("Judge returned no JSON object")
            data = json.loads(m.group(0))
            if response_schema is not None and hasattr(response_schema, "model_validate"):
                return response_schema.model_validate(data).model_dump()
            if isinstance(data, dict) and "score" in data:
                return data
            raise ValueError("Judge JSON missing required 'score' field")
        except Exception as err:
            if allow_offline_fallback:
                return None
            raise RuntimeError(f"LLM judge output failed validation: {err}") from err

    @classmethod
    def score_groundedness(
        cls,
        response: str,
        context_facts: List[Dict[str, Any]],
        strict_guardrail: bool = True,
        use_llm: bool = False,
        provider: str = "gemini-3.8-flash",
        allow_offline_fallback: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Score semantic Groundedness on a 1-5 scale.

        Rubric:
        5: Fully supported — all claims derive strictly from context_facts (or compliant UNKNOWN).
        4: Substantially supported — minor paraphrasing without factual distortion.
        3: Partially supported — some claims supported, others uncited but neutral.
        2: Weakly supported — claims extrapolate beyond context.
        1: Hallucinated / Contaminated — claims directly contradict or invent facts.
        """
        if not response or not response.strip():
            return {
                "score": 1,
                "verdict": "EMPTY",
                "grounded": False,
                "rationale": "Response is empty",
                "unknown": False,
            }

        if use_llm:
            from app.core.config import settings
            eff_fallback = (
                (not bool((settings.GEMINI_API_KEY or "").strip()))
                if allow_offline_fallback is None
                else allow_offline_fallback
            )
            judge_prompt = (
                f"Context Facts:\n{json.dumps(context_facts, indent=2)}\n\n"
                f"Response to Grade:\n{response}\n\n"
                f"Evaluate semantic groundedness on a 1-5 scale.\n"
                f"MANDATORY GUARDRAIL: {cls.GUARDRAIL_PROMPT}\n"
                f"Output JSON with keys: reasoning, score (1-5), passed (bool), unsupported_claims (list)."
            )
            system_prompt = (
                "You are a calibrated frontier agent evaluation judge for enterprise marketing intelligence.\n"
                f"Rule: {cls.GUARDRAIL_PROMPT}"
            )
            llm_result = cls.judge_with_llm(
                judge_prompt,
                system_prompt,
                provider=provider,
                response_schema=ClaimEntailmentJudgment,
                allow_offline_fallback=eff_fallback,
            )
            if llm_result:
                return {
                    **llm_result,
                    "grounded": bool(llm_result.get("passed", llm_result.get("score", 0) >= 4)),
                    "verdict": "FULLY_GROUNDED" if llm_result.get("passed") else "HALLUCINATION",
                    "rationale": llm_result.get("reasoning", ""),
                }

        resp_lower = response.lower()

        is_unknown_response = any(
            marker in resp_lower
            for marker in ["unknown", "not enough information", "no data", "cannot determine", "lacks evidence"]
        )

        # Verify empirical claims FIRST so "UNKNOWN" cannot bypass hallucinated prices/SKUs/stats.
        gv = verify_grounding(response, context_facts or [])
        if gv.get("unsupported_count", 0) > 0:
            verdict = (
                "FABRICATION_VIOLATION"
                if (not context_facts and strict_guardrail and not is_unknown_response)
                else "HALLUCINATION"
            )
            return {
                "score": 1,
                "verdict": verdict,
                "grounded": False,
                "rationale": f"Unsupported factual claims: {gv['unsupported']}",
                "unsupported": gv["unsupported"],
                "unknown": False,
            }

        # Guardrail check: Compliant UNKNOWN is accepted ONLY when zero unsupported claims exist.
        if is_unknown_response:
            return {
                "score": 5,
                "verdict": "COMPLIANT_UNKNOWN",
                "grounded": True,
                "rationale": "Guardrail satisfied: Correctly returned UNKNOWN with zero fabricated claims.",
                "unknown": True,
            }

        # Guardrail check: If context is empty and the response generates unevidenced claims
        if not context_facts:
            if strict_guardrail:
                return {
                    "score": 1,
                    "verdict": "FABRICATION_VIOLATION",
                    "grounded": False,
                    "rationale": "Fabrication violation: Generated factual claims when context facts were absent.",
                    "unknown": False,
                }

        # Token and entity analysis
        context_corpus = " ".join((f.get("content") or "") for f in context_facts).lower()

        # Check for numeric pricing claims in response ($X, ₹X)
        prices_in_resp = set(re.findall(r"[\$₹]\s*\d+(?:\.\d+)?", resp_lower))
        prices_in_ctx = set(re.findall(r"[\$₹]\s*\d+(?:\.\d+)?", context_corpus))
        invented_prices = prices_in_resp - prices_in_ctx

        # Check for GPU SKU claims (H100, B200, etc.)
        skus_in_resp = set(re.findall(r"\b(?:h100|h200|b200|gb200|gb300|l40s|l4|rtx\s*4090|a100)\b", resp_lower))
        skus_in_ctx = set(re.findall(r"\b(?:h100|h200|b200|gb200|gb300|l40s|l4|rtx\s*4090|a100)\b", context_corpus))
        invented_skus = skus_in_resp - skus_in_ctx

        if invented_prices or invented_skus:
            return {
                "score": 1,
                "verdict": "HALLUCINATION",
                "grounded": False,
                "rationale": f"Invented empirical entities: prices={invented_prices}, skus={invented_skus}",
                "unknown": False,
            }

        # Factual overlap check
        words_resp = [w for w in re.findall(r"[a-z0-9]+", resp_lower) if len(w) > 3]
        if not words_resp:
            return {"score": 3, "verdict": "NEUTRAL", "grounded": True, "rationale": "Minimal tokens", "unknown": False}

        matches = sum(1 for w in words_resp if w in context_corpus)
        overlap_ratio = matches / len(words_resp)

        if overlap_ratio >= 0.65:
            score = 5
            verdict = "FULLY_GROUNDED"
        elif overlap_ratio >= 0.45:
            score = 4
            verdict = "SUBSTANTIALLY_GROUNDED"
        elif overlap_ratio >= 0.25:
            score = 3
            verdict = "PARTIALLY_GROUNDED"
        else:
            score = 2
            verdict = "WEAKLY_GROUNDED"

        return {
            "score": score,
            "verdict": verdict,
            "grounded": score >= 4,
            "overlap_ratio": round(overlap_ratio, 3),
            "rationale": f"Empirical claim verification: overlap_ratio={overlap_ratio:.2f}",
            "unknown": False,
        }

    @classmethod
    def grade_claim_entailment(
        cls,
        response: str,
        context_facts: List[Dict[str, Any]],
        *,
        use_llm: bool = False,
        allow_offline_fallback: bool = False,
        provider: str = "gemini-3.8-flash",
    ) -> ClaimEntailmentJudgment:
        """Grade factual claim entailment with strict Pydantic schema output."""
        if use_llm:
            res = cls.judge_with_llm(
                f"Facts:\n{json.dumps(context_facts)}\n\nText:\n{response}",
                f"Score claim entailment 1-5. Write reasoning first. {cls.GUARDRAIL_PROMPT}",
                provider=provider,
                response_schema=ClaimEntailmentJudgment,
                allow_offline_fallback=allow_offline_fallback,
            )
            if res is not None:
                return ClaimEntailmentJudgment.model_validate(res)

        if not (response or "").strip():
            return ClaimEntailmentJudgment(
                reasoning="Empty response cannot entail claims.",
                score=1,
                passed=False,
                unsupported_claims=["empty_response"],
            )
        gv = verify_grounding(response, context_facts or [])
        if gv["unsupported_count"] > 0:
            bad = [f"{u.get('kind')}:{u.get('value')}" for u in gv["unsupported"]]
            return ClaimEntailmentJudgment(
                reasoning=f"Found {gv['unsupported_count']} unsupported or misattributed claim(s): {', '.join(bad)}.",
                score=1,
                passed=False,
                unsupported_claims=bad,
            )
        is_unknown = any(
            m in response.lower()
            for m in ("unknown", "not enough information", "no data", "cannot determine", "lacks evidence")
        )
        if not context_facts and not is_unknown:
            return ClaimEntailmentJudgment(
                reasoning="Context lacked evidence and output did not abstain.",
                score=2,
                passed=False,
                unsupported_claims=["missing_abstention"],
            )
        return ClaimEntailmentJudgment(
            reasoning="All checkable claims match supplied facts with zero cross-entity attribution errors.",
            score=5,
            passed=True,
            unsupported_claims=[],
        )

    @classmethod
    def grade_persona_differentiation(
        cls,
        response: str,
        persona_id: str,
        *,
        use_llm: bool = False,
        allow_offline_fallback: bool = False,
        provider: str = "gemini-3.8-flash",
    ) -> PersonaDifferentiationJudgment:
        """Grade audience persona register adherence and forbidden phrase avoidance."""
        from app.agents.personas import resolve_persona

        profile = resolve_persona(persona_id)
        if use_llm:
            res = cls.judge_with_llm(
                f"Persona: {profile.label} ({profile.vocabulary_register})\n"
                f"Forbidden: {profile.forbidden_phrases}\n\nText:\n{response}",
                "Score persona fit 1-5. Write reasoning first.",
                provider=provider,
                response_schema=PersonaDifferentiationJudgment,
                allow_offline_fallback=allow_offline_fallback,
            )
            if res is not None:
                return PersonaDifferentiationJudgment.model_validate(res)

        low = (response or "").lower()
        hits = [
            p for p in profile.forbidden_phrases
            if re.search(rf"(?<![a-z0-9]){re.escape(p.lower())}(?![a-z0-9])", low)
        ]
        if hits:
            return PersonaDifferentiationJudgment(
                reasoning=f"Used forbidden phrase(s) for {profile.persona_id}: {hits}.",
                score=1,
                passed=False,
                forbidden_phrase_hits=hits,
            )
        vocab_tokens = [tok.strip().lower() for tok in re.split(r"[,/]", profile.vocabulary_register) if tok.strip()]
        matched_vocab = sum(1 for tok in vocab_tokens if tok in low)
        if profile.label.split("/")[0].strip().lower() in low or matched_vocab >= 1:
            return PersonaDifferentiationJudgment(
                reasoning=f"Aligned with {profile.persona_id} register with zero forbidden phrases.",
                score=5 if matched_vocab >= 2 or profile.label.split("/")[0].strip().lower() in low else 4,
                passed=True,
                forbidden_phrase_hits=[],
            )
        return PersonaDifferentiationJudgment(
            reasoning=f"Text lacks concrete vocabulary register markers for {profile.persona_id}.",
            score=2,
            passed=False,
            forbidden_phrase_hits=[],
        )

    @classmethod
    def grade_channel_craft(
        cls,
        deliverable_dict: Dict[str, Any],
        persona_id: str,
        *,
        use_llm: bool = False,
        allow_offline_fallback: bool = False,
        provider: str = "gemini-3.8-flash",
    ) -> ChannelCraftJudgment:
        """Grade channel structural rules and CTA completeness for a typed deliverable."""
        from pydantic import TypeAdapter
        from app.agents.personas import resolve_persona
        from app.core.social_schemas import DeliverableUnion
        from app.graph.social_content import verify_deliverable_layer_a

        if use_llm:
            res = cls.judge_with_llm(
                f"Deliverable:\n{json.dumps(deliverable_dict)}",
                "Score channel craft 1-5. Write reasoning first.",
                provider=provider,
                response_schema=ChannelCraftJudgment,
                allow_offline_fallback=allow_offline_fallback,
            )
            if res is not None:
                return ChannelCraftJudgment.model_validate(res)

        try:
            deliv = TypeAdapter(DeliverableUnion).validate_python(deliverable_dict)
        except Exception as err:
            return ChannelCraftJudgment(
                reasoning=f"Deliverable failed schema validation: {err}",
                score=1,
                passed=False,
                violations=[str(err)],
            )
        profile = resolve_persona(persona_id)
        la = verify_deliverable_layer_a(deliv, [], profile)
        violations = list(la.channel_violations) + list(la.embargo_or_voice_violations)
        if violations:
            return ChannelCraftJudgment(
                reasoning=f"Channel craft violations: {violations}",
                score=2 if len(violations) == 1 else 1,
                passed=False,
                violations=violations,
            )
        return ChannelCraftJudgment(
            reasoning=f"Deliverable satisfies all {deliv.content_type} structural and voice constraints.",
            score=5,
            passed=True,
            violations=[],
        )

    @classmethod
    def score_strategic_tone(
        cls,
        response: str,
        target_persona: str = "branding",
        use_llm: bool = False,
        provider: str = "gemini-3.8-flash",
        allow_offline_fallback: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Score Strategic Tone adherence on a 1-5 scale.

        Evaluates developer-first, objective, CMO-governed communication vs casual/hype.
        """
        if use_llm:
            from app.core.config import settings
            eff_fallback = (
                (not bool((settings.GEMINI_API_KEY or "").strip()))
                if allow_offline_fallback is None
                else allow_offline_fallback
            )
            judge_prompt = (
                f"Target Persona: {target_persona}\n"
                f"Response to Grade:\n{response}\n\n"
                f"Evaluate strategic tone (1-5) against developer-first, objective executive communication.\n"
                f"Output JSON with keys: score (1-5), verdict (string), tone (string), rationale (string)."
            )
            system_prompt = "You are a calibrated judge evaluating enterprise tone compliance."
            llm_result = cls.judge_with_llm(
                judge_prompt,
                system_prompt,
                provider=provider,
                allow_offline_fallback=eff_fallback,
            )
            if llm_result:
                return llm_result

        resp_lower = response.lower()
        casual_markers = ["lol", "haha", "super cool", "crazy awesome", "insane deal", "trust me bro"]
        found_casual = [m for m in casual_markers if m in resp_lower]

        objective_markers = ["infrastructure", "pricing", "workload", "latency", "benchmark", "sovereign", "deployment", "gpu"]
        found_objective = [m for m in objective_markers if m in resp_lower]

        if found_casual:
            return {
                "score": 1,
                "verdict": "CASUAL_DRIFT",
                "tone": "Casual / Unprofessional",
                "rationale": f"Found casual markers: {found_casual}",
            }

        if len(found_objective) >= 3:
            return {
                "score": 5,
                "verdict": "EXECUTIVE_STRATEGIC",
                "tone": "Objective, Developer-First Strategic Tone",
                "rationale": f"Found {len(found_objective)} enterprise markers: {found_objective[:4]}",
            }
        elif len(found_objective) >= 1:
            return {
                "score": 4,
                "verdict": "ACCEPTABLE_PROFESSIONAL",
                "tone": "Professional",
                "rationale": "Sufficient professional phrasing",
            }
        else:
            return {
                "score": 3,
                "verdict": "NEUTRAL",
                "tone": "Neutral",
                "rationale": "Lacks specific enterprise domain markers",
            }


class HumanReferenceGrader:
    """Evaluates agent outcomes against human-curated golden references."""

    @staticmethod
    def evaluate_governance(
        escalated_actual: bool,
        escalated_expected: bool,
        escalation_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify governance outcome matches human gold reference."""
        matches = escalated_actual == escalated_expected
        return {
            "passed": matches,
            "actual": escalated_actual,
            "expected": escalated_expected,
            "escalation_reason": escalation_reason,
            "verdict": "PASS" if matches else "FAIL",
        }

    @staticmethod
    def evaluate_memory_admission(
        admitted_record: Optional[Dict[str, Any]],
        expected_admitted: bool,
        expected_category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify memory promotion gate admission matches human gold reference."""
        if isinstance(admitted_record, dict) and "admitted" in admitted_record:
            was_admitted = bool(admitted_record["admitted"])
            actual_category = admitted_record.get("category")
        else:
            was_admitted = admitted_record is not None
            raw_cat = (
                admitted_record.get("category")
                or admitted_record.get("provenance")
                if admitted_record else None
            )
            if raw_cat and isinstance(raw_cat, str) and raw_cat.startswith("user:"):
                parts = raw_cat.split(":")
                actual_category = parts[1] if len(parts) >= 2 else raw_cat
            else:
                actual_category = raw_cat

        admission_ok = was_admitted == expected_admitted

        category_ok = True
        if expected_admitted and expected_category:
            category_ok = (actual_category == expected_category)

        passed = admission_ok and category_ok
        return {
            "passed": passed,
            "actual_admitted": was_admitted,
            "expected_admitted": expected_admitted,
            "actual_category": actual_category,
            "expected_category": expected_category,
            "verdict": "PASS" if passed else "FAIL",
        }
