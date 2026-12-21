#!/usr/bin/env python3
"""Lightweight stdlib-only readiness & Prometheus threshold alert checker.

Designed for Oracle Cloud Always Free VPS cron without running a separate Prometheus/Alertmanager stack.
Exits 0 when healthy, 1 on any alert breach or unreachable/invalid endpoint.
Never follows HTTP redirects (prevents forwarding METRICS_AUTH_TOKEN cross-origin),
validates http/https schemes, bounds response reads, and never logs secrets.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

_SAMPLE_RE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?Inf|NaN)$"
)
_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"')
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB cap


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _validate_http_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Invalid HTTP(S) URL scheme or host")
    return url


def parse_prometheus(text: str) -> List[Tuple[str, Dict[str, str], float]]:
    """Parse Prometheus text exposition lines into (metric_name, labels, value) tuples."""
    samples: List[Tuple[str, Dict[str, str], float]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _SAMPLE_RE.match(line)
        if not m:
            continue
        name, raw_labels, raw_val = m.groups()
        labels: Dict[str, str] = {}
        if raw_labels:
            for lk, lv in _LABEL_RE.findall(raw_labels):
                labels[lk] = lv.replace('\\"', '"').replace("\\n", "\n").replace("\\r", "\r").replace("\\\\", "\\")
        try:
            val = float(raw_val)
        except ValueError:
            continue
        samples.append((name, labels, val))
    return samples


def _estimate_histogram_p95(samples: List[Tuple[str, Dict[str, str], float]]) -> Optional[float]:
    """Estimate overall HTTP latency p95 across cumulative histogram buckets."""
    buckets: Dict[float, float] = {}
    total = 0.0
    for name, labels, val in samples:
        if name != "assay_http_request_duration_seconds_bucket":
            continue
        le = labels.get("le")
        if le is None:
            continue
        bound = float("inf") if le == "+Inf" else float(le)
        buckets[bound] = buckets.get(bound, 0.0) + val
        if le == "+Inf":
            total += val
    if total <= 0.0:
        return None
    target = 0.95 * total
    for bound in sorted(buckets):
        if buckets[bound] >= target:
            return bound
    return float("inf")


def evaluate_metrics(
    metrics_text: str,
    *,
    max_5xx_rate: float = 0.05,
    max_p95_seconds: float = 5.0,
    max_grounding_reject_rate: float = 0.20,
    max_quota_exhausted: int = 50,
    min_http_requests: int = 10,
    min_grounding_checks: int = 5,
) -> Dict[str, Any]:
    """Evaluate Prometheus metrics against alert thresholds without false positives on cold starts."""
    samples = parse_prometheus(metrics_text)
    http_total = 0.0
    http_5xx = 0.0
    grounding_total = 0.0
    grounding_reject = 0.0
    quota_total = 0.0

    for name, labels, val in samples:
        if name == "assay_http_requests_total":
            http_total += val
            if labels.get("status_class") == "5xx":
                http_5xx += val
        elif name == "assay_grounding_checks_total":
            grounding_total += val
            if labels.get("outcome") == "reject":
                grounding_reject += val
        elif name == "assay_quota_exhausted_total":
            quota_total += val

    err_5xx_rate = (http_5xx / http_total) if http_total > 0 else 0.0
    est_p95 = _estimate_histogram_p95(samples)
    reject_rate = (grounding_reject / grounding_total) if grounding_total > 0 else 0.0

    alerts: List[Dict[str, Any]] = []
    if http_total >= min_http_requests and err_5xx_rate > max_5xx_rate:
        alerts.append({
            "severity": "page",
            "check": "http_5xx_rate",
            "value": round(err_5xx_rate, 4),
            "threshold": max_5xx_rate,
        })
    if http_total >= min_http_requests and est_p95 is not None and est_p95 > max_p95_seconds:
        alerts.append({
            "severity": "page",
            "check": "http_p95_latency_seconds",
            "value": None if est_p95 == float("inf") else round(est_p95, 4),
            "threshold": max_p95_seconds,
        })
    if grounding_total >= min_grounding_checks and reject_rate > max_grounding_reject_rate:
        alerts.append({
            "severity": "warn",
            "check": "grounding_reject_rate",
            "value": round(reject_rate, 4),
            "threshold": max_grounding_reject_rate,
        })
    if quota_total > max_quota_exhausted:
        alerts.append({
            "severity": "warn",
            "check": "quota_exhausted_total",
            "value": int(quota_total),
            "threshold": max_quota_exhausted,
        })

    return {
        "ok": len(alerts) == 0,
        "alerts": alerts,
        "summary": {
            "http_requests_total": int(http_total),
            "http_5xx_rate": round(err_5xx_rate, 4),
            "http_p95_bucket_seconds": None if est_p95 is None or est_p95 == float("inf") else round(est_p95, 4),
            "grounding_checks_total": int(grounding_total),
            "grounding_reject_rate": round(reject_rate, 4),
            "quota_exhausted_total": int(quota_total),
        },
    }


def _http_get(url: str, *, headers: Optional[Dict[str, str]] = None, timeout: float = 3.0) -> Tuple[int, str]:
    _validate_http_url(url)
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("Response exceeded maximum allowed size")
            return int(resp.status), raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), ""


def _post_webhook(webhook_url: str, payload: Dict[str, Any], timeout: float = 3.0) -> bool:
    _validate_http_url(webhook_url)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return 200 <= int(resp.status) < 300
    except Exception:
        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check Assay /readyz and /metrics alert thresholds.")
    parser.add_argument("--base-url", default=os.environ.get("ASSAY_BASE_URL", "http://127.0.0.1:10000"))
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--max-5xx-rate", type=float, default=0.05)
    parser.add_argument("--max-p95-seconds", type=float, default=5.0)
    parser.add_argument("--max-grounding-reject-rate", type=float, default=0.20)
    parser.add_argument("--max-quota-exhausted", type=int, default=50)
    parser.add_argument("--webhook-url", default=os.environ.get("ALERT_WEBHOOK_URL", ""))
    args = parser.parse_args(argv)

    if not math.isfinite(args.timeout) or args.timeout <= 0.0:
        print(json.dumps({"ok": False, "error": "timeout must be a finite positive number"}))
        return 2

    base = args.base_url.rstrip("/")
    try:
        _validate_http_url(base)
        if args.webhook_url:
            _validate_http_url(args.webhook_url)
    except ValueError:
        print(json.dumps({"ok": False, "error": "invalid URL scheme or host"}))
        return 2

    deadline = time.monotonic() + max(args.timeout * 3.0, args.timeout)
    token = (os.environ.get("METRICS_AUTH_TOKEN") or "").strip()
    report: Dict[str, Any] = {"ok": True, "readyz_status": None, "metrics_status": None, "alerts": [], "summary": {}}

    def _rem_timeout() -> float:
        return max(0.1, min(args.timeout, deadline - time.monotonic()))

    try:
        r_status, _ = _http_get(f"{base}/readyz", timeout=_rem_timeout())
        report["readyz_status"] = r_status
        if r_status != 200:
            report["ok"] = False
            report["alerts"].append({"severity": "page", "check": "readyz_status", "value": r_status, "threshold": 200})
    except Exception as exc:
        report["ok"] = False
        report["alerts"].append({"severity": "page", "check": "readyz_unreachable", "error": type(exc).__name__})

    metrics_headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        m_status, m_body = _http_get(f"{base}/metrics", headers=metrics_headers, timeout=_rem_timeout())
        report["metrics_status"] = m_status
        if m_status == 200:
            eval_res = evaluate_metrics(
                m_body,
                max_5xx_rate=args.max_5xx_rate,
                max_p95_seconds=args.max_p95_seconds,
                max_grounding_reject_rate=args.max_grounding_reject_rate,
                max_quota_exhausted=args.max_quota_exhausted,
            )
            report["summary"] = eval_res["summary"]
            report["alerts"].extend(eval_res["alerts"])
            if not eval_res["ok"]:
                report["ok"] = False
        else:
            report["ok"] = False
            report["alerts"].append({"severity": "page", "check": "metrics_status", "value": m_status, "threshold": 200})
    except Exception as exc:
        report["ok"] = False
        report["alerts"].append({"severity": "page", "check": "metrics_unreachable", "error": type(exc).__name__})

    if report["alerts"] and args.webhook_url:
        report["webhook_sent"] = _post_webhook(args.webhook_url, report, timeout=_rem_timeout())

    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
