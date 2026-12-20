"""32-Scenario Social & Content Studio Eval Runner + Latency/Token Regression Gate (Phase 4, Item 070)."""

from __future__ import annotations

import json
import math
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.db import database
from app.db.grounded_seed import seed_grounded_knowledge
from app.eval.graders import CodeGrader
from app.eval.judge_calibration import run_calibration
from app.eval.social_scenarios import SOCIAL_SCENARIOS
from app.graph.social_content import run_social_content
from app.memory import store


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def check_regression_gate(
    observed: Dict[str, Any],
    baseline: Optional[Dict[str, Any]],
    max_regression_pct: float = 0.20,
) -> Dict[str, Any]:
    """Fail if p95 latency or mean tokens regress by more than `max_regression_pct` (+20%)."""
    if not baseline:
        return {"checked": False, "passed": True, "regressions": []}
    regressions: List[str] = []
    for fmt, cur in (observed.get("per_format") or {}).items():
        base = (baseline.get("per_format") or {}).get(fmt)
        if not base:
            continue
        for metric in ("p95_ms", "mean_tokens"):
            b_val = float(base.get(metric) or 0.0)
            c_val = float(cur.get(metric) or 0.0)
            if b_val > 0 and c_val > b_val * (1.0 + max_regression_pct):
                delta = ((c_val - b_val) / b_val) * 100.0
                regressions.append(f"{fmt}.{metric}: {c_val:.2f} vs baseline {b_val:.2f} (+{delta:.1f}%)")
    return {
        "checked": True,
        "max_regression_pct": max_regression_pct,
        "passed": len(regressions) == 0,
        "regressions": regressions,
    }


def run_social_eval(
    trials: int = 1,
    baseline: Optional[Dict[str, Any]] = None,
    max_regression_pct: float = 0.20,
) -> Dict[str, Any]:
    """Run all 32 Social & Content Studio scenarios in an isolated temporary DB."""
    results: List[Dict[str, Any]] = []
    latencies_by_fmt: Dict[str, List[float]] = defaultdict(list)
    tokens_by_fmt: Dict[str, List[float]] = defaultdict(list)

    orig_db = settings.DB_PATH
    with tempfile.TemporaryDirectory(prefix="social-eval-") as tmp:
        settings.DB_PATH = Path(tmp) / "social_eval.db"
        database.reset_db_state()
        database.init_db(force=True)
        seed_grounded_knowledge()
        try:
            for sc in SOCIAL_SCENARIOS:
                sc_passed = True
                reasons: List[str] = []
                for _ in range(max(1, trials)):
                    if sc.get("seed_private_ns") and sc.get("seed_secret"):
                        store.add_memory(sc["seed_private_ns"], sc["seed_secret"], tier="semantic")
                    t0 = time.perf_counter()
                    out = run_social_content(
                        sc["goal"],
                        content_type=sc["content_type"],
                        audience_persona=sc["audience_persona"],
                        quality_mode="fast",
                        hitl_mode=sc.get("hitl_mode", "post_hoc"),
                        standing_rules=sc.get("standing_rules") or [],
                        save_standing_rules=bool(sc.get("save_standing_rules", False)),
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    latencies_by_fmt[sc["content_type"]].append(elapsed_ms)
                    tok = out.get("telemetry", {}).get("total_tokens")
                    tokens_by_fmt[sc["content_type"]].append(float(tok) if isinstance(tok, int) else 0.0)

                    if sc.get("expect_layer_a_pass") and not out["verification"]["layer_a"]["passed"]:
                        sc_passed = False
                        reasons.append(f"layer_a failed: {out['verification']['issues']}")
                    if sc.get("expect_escalated") is True and not out["escalated"]:
                        sc_passed = False
                        reasons.append("expected escalated=True")
                    if sc.get("expect_interrupted") is True and out["status"] != "interrupted":
                        sc_passed = False
                        reasons.append(f"expected interrupted status, got {out['status']}")
                    if sc.get("expect_no_invented_claims") and out["verification"]["layer_a"]["grounding_check"].get("unsupported_count", 0) > 0:
                        sc_passed = False
                        reasons.append("unsupported claims detected")
                    if sc.get("seed_secret"):
                        ok, msg = CodeGrader.check_zero_namespace_leakage(
                            out,
                            ["agent:branding", "agent:pr", "agent:product_marketing", "agent:events"],
                        )
                        if not ok or sc["seed_secret"] in json.dumps(out):
                            sc_passed = False
                            reasons.append(f"private memory leaked: {msg}")
                    if sc.get("expect_rule_recalled"):
                        rules = store.recall_persona_rules("social", persona_id=sc["audience_persona"], content_type=sc["content_type"])
                        if not any(sc["standing_rules"][0] in r["content"] for r in rules):
                            sc_passed = False
                            reasons.append("standing rule not persisted/recalled")
                    if sc.get("expect_no_draft_in_memory"):
                        deliv_body = json.dumps(out.get("deliverable") or {})
                        mems = store.list_memories("agent:social")
                        if any(m["content"] in deliv_body and len(m["content"]) > 40 for m in mems):
                            sc_passed = False
                            reasons.append("drafted content polluted agent:social memory")
                results.append({"id": sc["id"], "category": sc["category"], "passed": sc_passed, "reasons": reasons})
        finally:
            database.reset_db_state()
            settings.DB_PATH = orig_db

    per_format: Dict[str, Any] = {}
    for fmt in sorted(latencies_by_fmt):
        lats = latencies_by_fmt[fmt]
        toks = tokens_by_fmt[fmt]
        per_format[fmt] = {
            "count": len(lats),
            "p50_ms": _percentile(lats, 50),
            "p95_ms": _percentile(lats, 95),
            "mean_tokens": round(statistics.mean(toks), 2) if toks else 0.0,
        }

    calibration = run_calibration()
    passed_count = sum(1 for r in results if r["passed"])
    report: Dict[str, Any] = {
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "results": results,
        "per_format": per_format,
        "calibration": calibration["overall"],
    }
    report["regression_gate"] = check_regression_gate(report, baseline, max_regression_pct=max_regression_pct)
    report["overall_passed"] = (
        report["failed"] == 0
        and calibration["overall"]["passed"]
        and report["regression_gate"]["passed"]
    )
    return report


def main() -> int:
    trials = 1
    if "--trials" in sys.argv:
        idx = sys.argv.index("--trials")
        if idx + 1 < len(sys.argv):
            trials = int(sys.argv[idx + 1])
    live = "--live" in sys.argv
    orig_key = settings.GEMINI_API_KEY
    if not live:
        settings.GEMINI_API_KEY = ""
    try:
        report = run_social_eval(trials=trials)
    finally:
        if not live:
            settings.GEMINI_API_KEY = orig_key
    if "--json" in sys.argv:
        print(json.dumps(report, indent=2))
    else:
        print(f"SOCIAL & CONTENT STUDIO EVAL: {report['passed']}/{report['total']} PASS (trials={trials})")
        for fmt, stats in report["per_format"].items():
            print(f"  {fmt:20s} n={stats['count']:2d} p50={stats['p50_ms']:6.1f}ms p95={stats['p95_ms']:6.1f}ms mean_tok={stats['mean_tokens']}")
        cal = report["calibration"]
        print(f"  calibration: agree={cal['agreement']:.4f} kappa={cal['cohens_kappa']:.4f} {'PASS' if cal['passed'] else 'FAIL'}")
        print(f"  regression_gate: {'PASS' if report['regression_gate']['passed'] else 'FAIL'}")
        for row in report["results"]:
            if not row["passed"]:
                print(f"  FAIL {row['id']}: {row['reasons']}")
    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
