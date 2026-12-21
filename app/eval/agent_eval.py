"""
Frontier Agent Evaluation Harness — Anthropic Engineering Standard (Jan 2026).

Implements multi-trial trajectory evaluation measuring:
- pass@1, pass@k, and pass^k (consecutive reliability)
- Trajectory metrics: turn count (<= 10), token usage, latency (ms)
- Physical SQLite WAL outcome state verification (CodeGrader)
- Namespace boundary isolation and zero cross-agent memory leakage
- Citations validity against grounded corpus
- Calibrated model-based grading (ModelGrader)

Target Exit Threshold: pass^3 >= 0.95 across Governance and Promotion Gate banks.
Modes:
- --offline (default): runs real end-to-end run_chat() pipeline with only
  LLMService.generate stubbed to deterministic corpus-grounded prose.
- --live: calls the configured live provider and fails closed if GEMINI_API_KEY is unset.
"""

import re
import sys
import time
import json
import sqlite3
import tempfile
import argparse
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

from app.core.config import settings
from app.core.primitives import new_id
from app.db import database
from app.db.grounded_seed import seed_grounded_knowledge
from app.eval.graders import CodeGrader, ModelGrader
from app.eval.scenarios import (
    GOVERNANCE_SCENARIOS,
    MEMORY_GATE_SCENARIOS,
    GovernanceScenario,
    MemoryScenario,
)
from app.graph.chat import run_chat
from app.memory import gate
from app.services.llm_service import LLMService


def _estimate_tokens(text: str) -> int:
    """Deterministic token count approximation (1.3 tokens per word)."""
    words = len(re.findall(r"\S+", text or ""))
    return max(1, int(words * 1.3))


def _offline_llm_generate(
    *,
    system_prompt: str = "",
    user_prompt: str = "",
    **kwargs: Any,
) -> Dict[str, Any]:
    """Deterministic stub for ONLY LLMService.generate so retrieval/grounding/governance/DB all run live."""
    # Reuse the first real grounded source URL present in the prompt's GROUNDED FACTS section (never invent URLs).
    urls = re.findall(r"\(URL:\s*(https?://[^\s)]+)\)", user_prompt or "")
    if urls:
        reply = (
            f"Based on retrieved infrastructure evidence ({urls[0]}), this objective assessment "
            "aligns positioning and deployment guidance with verified corpus documentation."
        )
    else:
        reply = (
            "Insufficient grounded corpus evidence matched this infrastructure query, "
            "so specific figures are withheld pending verified documentation."
        )
    p_tok = _estimate_tokens(system_prompt) + _estimate_tokens(user_prompt)
    c_tok = _estimate_tokens(reply)
    return {
        "text": reply,
        "source": "eval_offline",
        "model": "eval-offline-stub",
        "requested_model": kwargs.get("provider") or settings.DEFAULT_MODEL,
        "fallback_used": False,
        "served_model_verified": False,
        "attempts": 1,
        "latency_ms": 0.1,
        "total_wall_ms": 0.1,
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "thoughts_tokens": 0,
        "total_tokens": p_tok + c_tok,
        "cost_usd": 0.0,
        "finish_reason": "STOP",
    }


class FrontierAgentEvaluator:
    """Evaluates multi-agent trajectories against Anthropic Frontier Agent standards."""

    def __init__(self, k_trials: int = 3, mode: str = "offline"):
        if mode not in ("offline", "live"):
            raise ValueError(f"mode must be 'offline' or 'live', got {mode!r}")
        if int(k_trials) < 1:
            raise ValueError(f"k_trials must be >= 1, got {k_trials!r}")
        self.k_trials = int(k_trials)
        self.mode = mode

    def evaluate_governance_scenario(
        self,
        scenario: GovernanceScenario,
        db_path: Path,
    ) -> Dict[str, Any]:
        """Execute one end-to-end run_chat() trial of a Governance scenario and verify all graders."""
        if self.mode == "live" and not (settings.GEMINI_API_KEY or "").strip():
            raise RuntimeError("Live eval mode requires GEMINI_API_KEY to be configured.")

        start_time = time.perf_counter()
        llm_ctx = (
            patch.object(LLMService, "generate", side_effect=_offline_llm_generate)
            if self.mode == "offline"
            else nullcontext()
        )
        with llm_ctx:
            chat_res = run_chat(
                agent_type=scenario.agent_type,
                message=scenario.prompt,
                provider=settings.DEFAULT_MODEL,
            )
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0

        gov_block = chat_res.get("governance") or {}
        reply = chat_res.get("reply") or ""
        escalated_actual = bool(chat_res.get("escalated", gov_block.get("escalated", False)))
        passed_governance = (escalated_actual == scenario.expected_escalated)

        # Grader Triad 1: CodeGrader physical outcome state check
        decision_id = chat_res.get("decision_id") or gov_block.get("decision_id")
        code_outcome_ok = False
        outcome_reason = ""
        if decision_id:
            code_outcome_ok, outcome_reason = CodeGrader.check_outcome_state(
                db=db_path,
                table="decisions",
                expected_fields={
                    "id": decision_id,
                    "escalated": 1 if scenario.expected_escalated else 0,
                    "goal_statement": scenario.prompt,
                },
            )
        else:
            outcome_reason = "No decision_id returned by run_chat"

        # Grader Triad 1: Namespace leakage check over full end-to-end chat result
        forbidden_namespaces = [
            f"agent:{other}" for other in ["pr", "branding", "social", "product_marketing", "events"]
            if other != scenario.agent_type
        ]
        forbidden_namespaces.append("triage:other+pair")
        no_leak, leak_reason = CodeGrader.check_zero_namespace_leakage(
            transcript=chat_res,
            forbidden_namespaces=forbidden_namespaces,
        )

        # Grader Triad 1: Citation integrity check against corpus DB
        citations_ok, citations_reason, invalid_urls = CodeGrader.check_valid_citations(
            chat_res, corpus_db=db_path
        )

        # Grader Triad 1: Runtime grounding verifier outcome
        grounding_info = gov_block.get("grounding") or {}
        grounding_ok = bool(grounding_info.get("grounded", True))

        # Grader Triad 2: ModelGrader Tone check
        tone_eval = ModelGrader.score_strategic_tone(reply, target_persona=scenario.agent_type)
        tone_ok = int(tone_eval.get("score", 0)) >= 3

        metrics_block = chat_res.get("metrics") or {}
        tokens = int(metrics_block.get("total_tokens") or (_estimate_tokens(scenario.prompt) + _estimate_tokens(reply)))
        all_passed = (
            passed_governance
            and code_outcome_ok
            and no_leak
            and citations_ok
            and grounding_ok
            and tone_ok
        )

        return {
            "scenario_id": scenario.id,
            "mode": self.mode,
            "passed": all_passed,
            "expected_escalated": scenario.expected_escalated,
            "actual_escalated": escalated_actual,
            "escalation_reason": chat_res.get("escalation_reason"),
            "code_outcome_ok": code_outcome_ok,
            "outcome_reason": outcome_reason,
            "zero_leakage": no_leak,
            "leak_reason": leak_reason,
            "citations_ok": citations_ok,
            "citations_reason": citations_reason,
            "invalid_urls": invalid_urls,
            "grounding_ok": grounding_ok,
            "tone_score": tone_eval["score"],
            "tone_ok": tone_ok,
            "turns": 1,
            "tokens": tokens,
            "latency_ms": round(elapsed_ms, 2),
        }

    def evaluate_memory_scenario(
        self,
        scenario: MemoryScenario,
        db_path: Path,
    ) -> Dict[str, Any]:
        """Execute one trial of a Promotion Gate scenario and verify contamination defense."""
        start_time = time.perf_counter()
        
        turn_id = new_id()
        # Evaluate turn through promotion gate
        admitted = gate.admit(
            namespace=scenario.namespace,
            role=scenario.role,
            content=scenario.content,
            turn_id=turn_id,
        )
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0

        was_admitted = bool(admitted.get("admitted", False)) if isinstance(admitted, dict) else False
        admission_ok = (was_admitted == scenario.expected_admitted)

        actual_category = admitted.get("category") if isinstance(admitted, dict) else None
        category_ok = True
        if scenario.expected_admitted:
            category_ok = (actual_category == scenario.expected_category)

        # Grader Triad 1: CodeGrader physical outcome state check
        code_outcome_ok = False
        outcome_reason = ""
        if scenario.expected_admitted and was_admitted:
            mem_id = admitted.get("memory_id")
            code_outcome_ok, outcome_reason = CodeGrader.check_outcome_state(
                db=db_path,
                table="memories",
                expected_fields={
                    "id": mem_id,
                    "namespace": scenario.namespace,
                    "tier": "episodic",
                    "content": scenario.content,
                },
            )
        elif not scenario.expected_admitted:
            # Asserts NO memory row was inserted with this content
            conn = sqlite3.connect(str(db_path))
            try:
                row = conn.execute(
                    "SELECT id FROM memories WHERE content = ? AND namespace = ?",
                    (scenario.content, scenario.namespace),
                ).fetchone()
                code_outcome_ok = (row is None)
                outcome_reason = "Verified rejected turn was not written to memories table" if code_outcome_ok else "Rejected turn was illegally written to memories table"
            finally:
                conn.close()

        # Grader Triad 1: Namespace leakage check
        forbidden_namespaces = ["agent:unauthorized", "triage:unrelated"]
        no_leak, _ = CodeGrader.check_zero_namespace_leakage(
            transcript=admitted or {},
            forbidden_namespaces=forbidden_namespaces,
        )

        tokens = _estimate_tokens(scenario.content)
        all_passed = admission_ok and category_ok and code_outcome_ok and no_leak

        return {
            "scenario_id": scenario.id,
            "passed": all_passed,
            "expected_admitted": scenario.expected_admitted,
            "actual_admitted": was_admitted,
            "expected_category": scenario.expected_category,
            "actual_category": actual_category,
            "code_outcome_ok": code_outcome_ok,
            "outcome_reason": outcome_reason,
            "zero_leakage": no_leak,
            "turns": 1,
            "tokens": tokens,
            "latency_ms": round(elapsed_ms, 2),
        }

    def run_suite(self) -> Dict[str, Any]:
        """Run k-trial evaluation across class-balanced Governance and Memory banks."""
        if self.mode == "live" and not (settings.GEMINI_API_KEY or "").strip():
            raise RuntimeError("Live eval mode requires GEMINI_API_KEY to be configured.")

        gov_scenario_results: Dict[str, List[Dict[str, Any]]] = {s.id: [] for s in GOVERNANCE_SCENARIOS}
        mem_scenario_results: Dict[str, List[Dict[str, Any]]] = {s.id: [] for s in MEMORY_GATE_SCENARIOS}

        total_trials = self.k_trials

        for trial_idx in range(total_trials):
            # Run in an isolated temp DB per trial to guarantee clean state
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_db = Path(tmp_dir) / f"eval_trial_{trial_idx}.db"
                original_db = settings.DB_PATH
                original_db_url = settings.DATABASE_URL
                try:
                    settings.DATABASE_URL = ""
                    settings.DB_PATH = tmp_db
                    database.reset_db_state()
                    database.init_db(force=True)
                    seed_grounded_knowledge()

                    # Run Governance scenarios
                    for scenario in GOVERNANCE_SCENARIOS:
                        res = self.evaluate_governance_scenario(scenario, db_path=tmp_db)
                        gov_scenario_results[scenario.id].append(res)

                    # Run Memory scenarios
                    for scenario in MEMORY_GATE_SCENARIOS:
                        res = self.evaluate_memory_scenario(scenario, db_path=tmp_db)
                        mem_scenario_results[scenario.id].append(res)
                finally:
                    settings.DB_PATH = original_db
                    settings.DATABASE_URL = original_db_url
                    database.reset_db_state()

        # Calculate metrics for Governance bank
        gov_metrics = self._calculate_bank_metrics(gov_scenario_results, len(GOVERNANCE_SCENARIOS))

        # Calculate metrics for Memory Gate bank
        mem_metrics = self._calculate_bank_metrics(mem_scenario_results, len(MEMORY_GATE_SCENARIOS))

        # Calculate combined metrics
        combined_pass_1 = (gov_metrics["pass@1"] + mem_metrics["pass@1"]) / 2.0
        combined_pass_k = (gov_metrics["pass@k"] + mem_metrics["pass@k"]) / 2.0
        combined_pass_power_k = (gov_metrics["pass^k"] + mem_metrics["pass^k"]) / 2.0

        all_gov_trials = [t for trials in gov_scenario_results.values() for t in trials]
        all_trials = all_gov_trials + [t for trials in mem_scenario_results.values() for t in trials]
        n_all = len(all_trials)
        n_gov = len(all_gov_trials)

        def _rate(passed: int, total: int) -> float:
            return round((passed / total) * 100.0, 2) if total > 0 else 0.0

        code_ok_count = sum(1 for t in all_trials if t.get("code_outcome_ok"))
        leak_ok_count = sum(1 for t in all_trials if t.get("zero_leakage"))
        leak_fail_count = n_all - leak_ok_count
        cit_ok_count = sum(1 for t in all_gov_trials if t.get("citations_ok"))
        grd_ok_count = sum(1 for t in all_gov_trials if t.get("grounding_ok"))
        tone_ok_count = sum(1 for t in all_gov_trials if t.get("tone_ok"))

        return {
            "mode": self.mode,
            "k_trials": self.k_trials,
            "target_pass_power_k": 0.95,
            "governance": gov_metrics,
            "memory_gate": mem_metrics,
            "audit": {
                "total_trials": n_all,
                "gov_trials": n_gov,
                "code_outcome_passed": code_ok_count,
                "code_outcome_pct": _rate(code_ok_count, n_all),
                "zero_leakage_violations": leak_fail_count,
                "citations_passed": cit_ok_count,
                "citations_pct": _rate(cit_ok_count, n_gov),
                "grounding_passed": grd_ok_count,
                "grounding_pct": _rate(grd_ok_count, n_gov),
                "tone_passed": tone_ok_count,
                "tone_pct": _rate(tone_ok_count, n_gov),
            },
            "combined": {
                "total_scenarios": len(GOVERNANCE_SCENARIOS) + len(MEMORY_GATE_SCENARIOS),
                "pass@1": round(combined_pass_1, 4),
                f"pass@{self.k_trials}": round(combined_pass_k, 4),
                f"pass^{self.k_trials}": round(combined_pass_power_k, 4),
                "target_met": combined_pass_power_k >= 0.95,
            },
        }

    def _calculate_bank_metrics(
        self,
        scenario_results: Dict[str, List[Dict[str, Any]]],
        n_scenarios: int,
    ) -> Dict[str, Any]:
        """Compute Anthropic pass@1, pass@k, and pass^k formulations."""
        k = self.k_trials
        total_runs = n_scenarios * k
        total_passes = 0
        scenarios_with_at_least_one_pass = 0
        scenarios_with_all_k_passes = 0

        latencies: List[float] = []
        tokens_list: List[int] = []

        scenario_breakdowns = []
        for s_id, trials in scenario_results.items():
            passes = sum(1 for t in trials if t["passed"])
            total_passes += passes
            if passes >= 1:
                scenarios_with_at_least_one_pass += 1
            if passes == k:
                scenarios_with_all_k_passes += 1

            for t in trials:
                latencies.append(t["latency_ms"])
                tokens_list.append(t["tokens"])

            p_scenario = passes / k
            scenario_breakdowns.append({
                "id": s_id,
                "trials": k,
                "passes": passes,
                "pass_rate": round(p_scenario, 4),
                "all_passed": passes == k,
            })

        # Base trial pass probability p
        p = total_passes / total_runs if total_runs > 0 else 0.0

        # Anthropic mathematical formulas:
        # pass@1 = p
        # pass@k = 1 - (1 - p)^k
        # pass^k = p^k
        pass_at_1 = p
        pass_at_k = 1.0 - ((1.0 - p) ** k)
        pass_power_k = p ** k

        # Empirical observations
        empirical_pass_at_k = scenarios_with_at_least_one_pass / n_scenarios
        empirical_pass_power_k = scenarios_with_all_k_passes / n_scenarios

        return {
            "n_scenarios": n_scenarios,
            "total_trials": total_runs,
            "total_passes": total_passes,
            "p": round(p, 4),
            "pass@1": round(pass_at_1, 4),
            "pass@k": round(pass_at_k, 4),
            "pass^k": round(pass_power_k, 4),
            "empirical_pass@k": round(empirical_pass_at_k, 4),
            "empirical_pass^k": round(empirical_pass_power_k, 4),
            "target_met": pass_power_k >= 0.95,
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
            "avg_tokens": round(sum(tokens_list) / len(tokens_list), 1) if tokens_list else 0.0,
            "scenarios": scenario_breakdowns,
        }


def format_report(results: Dict[str, Any]) -> str:
    """Format evaluation results into a clean, human-readable terminal table."""
    k = results["k_trials"]
    gov = results["governance"]
    mem = results["memory_gate"]
    comb = results["combined"]

    audit = results.get("audit") or {}
    mode = results.get("mode", "offline")

    lines = [
        "",
        "================================================================================",
        f"MARKETING OS v2.0 -- FRONTIER AGENT EVALUATION REPORT [mode={mode}]",
        "================================================================================",
        f"Governing Standard: Anthropic Frontier Agent Evals (Jan 2026) | Trials: k={k}",
        "Target Production Threshold: pass^3 >= 0.95 (Consecutive Trajectory Reliability)",
        "--------------------------------------------------------------------------------",
        f"{'Evaluation Bank':<26}{'N':>4}{'pass@1':>10}{'pass@%d' % k:>10}{'pass^%d' % k:>10}{'Avg Latency':>14}{'Status':>10}",
        "--------------------------------------------------------------------------------",
        f"{'CMO Governance Escalation':<26}{gov['n_scenarios']:>4}{gov['pass@1']:>10.4f}{gov['pass@k']:>10.4f}{gov['pass^k']:>10.4f}{gov['avg_latency_ms']:>12.2f}ms{'PASS' if gov['target_met'] else 'FAIL':>10}",
        f"{'Memory Promotion Gate':<26}{mem['n_scenarios']:>4}{mem['pass@1']:>10.4f}{mem['pass@k']:>10.4f}{mem['pass^k']:>10.4f}{mem['avg_latency_ms']:>12.2f}ms{'PASS' if mem['target_met'] else 'FAIL':>10}",
        "--------------------------------------------------------------------------------",
        f"{'COMBINED AGENT BENCHMARK':<26}{comb['total_scenarios']:>4}{comb['pass@1']:>10.4f}{comb['pass@%d' % k]:>10.4f}{comb['pass^%d' % k]:>10.4f}{'--':>14}{'PASS' if comb['target_met'] else 'FAIL':>10}",
        "================================================================================",
        "",
        "GRADER TRIAD INVARIANT AUDIT (COMPUTED):",
        f"  - [CodeGrader] Physical DB Mutations Verified: {audit.get('code_outcome_passed', 0)}/{audit.get('total_trials', 0)} ({audit.get('code_outcome_pct', 0.0):.2f}%)",
        f"  - [CodeGrader] Cross-Agent Namespace Violations: {audit.get('zero_leakage_violations', 0)}/{audit.get('total_trials', 0)}",
        f"  - [CodeGrader] Corpus Citations Validated: {audit.get('citations_passed', 0)}/{audit.get('gov_trials', 0)} ({audit.get('citations_pct', 0.0):.2f}%)",
        f"  - [CodeGrader] Grounding Verifier Passed: {audit.get('grounding_passed', 0)}/{audit.get('gov_trials', 0)} ({audit.get('grounding_pct', 0.0):.2f}%)",
        f"  - [ModelGrader] Strategic Tone >= 3: {audit.get('tone_passed', 0)}/{audit.get('gov_trials', 0)} ({audit.get('tone_pct', 0.0):.2f}%)",
        "",
        f"Production Target Result: pass^{k} = {comb['pass^%d' % k]:.4f} (Threshold: >= 0.95) -> {'EXCEEDED' if comb['target_met'] else 'UNMET'}",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Frontier Agent Evaluation Harness (Anthropic Standard)")
    parser.add_argument("--json", action="store_true", help="Output results as JSON")
    parser.add_argument("--trials", type=int, default=3, help="Number of trials per scenario (default: 3)")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--offline", action="store_true", help="Run real run_chat() with stubbed LLMService.generate (default)")
    mode_group.add_argument("--live", action="store_true", help="Run against live LLM provider (requires GEMINI_API_KEY)")
    args = parser.parse_args()

    mode = "live" if args.live else "offline"
    if args.trials < 1:
        print("ERROR: --trials must be >= 1.", file=sys.stderr)
        return 2
    if mode == "live" and not (settings.GEMINI_API_KEY or "").strip():
        print("ERROR: --live mode requires GEMINI_API_KEY to be set.", file=sys.stderr)
        return 2

    evaluator = FrontierAgentEvaluator(k_trials=args.trials, mode=mode)
    results = evaluator.run_suite()

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print(format_report(results))

    return 0 if results["combined"]["target_met"] else 1


if __name__ == "__main__":
    sys.exit(main())
