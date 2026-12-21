"""Thread-safe Prometheus text-exposition metrics registry with strictly bounded label sets.

Layer rule: stdlib only (zero external dependencies, zero import cycles).
Never accept user_id, tenant_id, request_id, raw URLs, or error text as labels.
"""

from __future__ import annotations

import threading
from typing import Dict, List, Tuple

CONTENT_TYPE_PROMETHEUS = "text/plain; version=0.0.4; charset=utf-8"

_DURATION_BUCKETS: Tuple[float, ...] = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)

_FORBIDDEN_LABEL_NAMES = frozenset({
    "user_id", "tenant_id", "request_id", "session_id", "trace_id", "url", "raw_url", "query",
})

_VALID_STATUS_CLASSES = frozenset({"1xx", "2xx", "3xx", "4xx", "5xx", "other"})
_VALID_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "OTHER"})


def _status_class(status_code: int) -> str:
    cls = f"{int(status_code) // 100}xx"
    return cls if cls in _VALID_STATUS_CLASSES else "other"


def _escape_label(val: str) -> str:
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")


def _fmt_labels(items: Tuple[Tuple[str, str], ...]) -> str:
    if not items:
        return ""
    body = ",".join(f'{k}="{_escape_label(v)}"' for k, v in items)
    return "{" + body + "}"


class MetricsRegistry:
    """Minimal thread-safe Prometheus counter/histogram registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: Dict[Tuple[str, str, str], int] = {}
        self._http_errors: Dict[Tuple[str, str, str], int] = {}
        self._http_dur_buckets: Dict[Tuple[str, str], List[int]] = {}
        self._http_dur_count: Dict[Tuple[str, str], int] = {}
        self._http_dur_sum: Dict[Tuple[str, str], float] = {}
        self._llm_tokens: Dict[Tuple[str, str, str], int] = {}
        self._llm_cost: Dict[Tuple[str, str], float] = {}
        self._quota_exhausted: Dict[str, int] = {}
        self._grounding_checks: Dict[Tuple[str, str], int] = {}
        self._grounding_rejected: Dict[str, int] = {}

    def reset(self) -> None:
        with self._lock:
            self._http_requests.clear()
            self._http_errors.clear()
            self._http_dur_buckets.clear()
            self._http_dur_count.clear()
            self._http_dur_sum.clear()
            self._llm_tokens.clear()
            self._llm_cost.clear()
            self._quota_exhausted.clear()
            self._grounding_checks.clear()
            self._grounding_rejected.clear()

    def record_http(self, method: str, route_template: str, status_code: int, duration_seconds: float) -> None:
        m = (method or "OTHER").upper()
        if m not in _VALID_METHODS:
            m = "OTHER"
        route = route_template if route_template and route_template.startswith("/") else "/other"
        scls = _status_class(status_code)
        dur = max(0.0, float(duration_seconds or 0.0))
        with self._lock:
            rk = (m, route, scls)
            self._http_requests[rk] = self._http_requests.get(rk, 0) + 1
            if int(status_code) >= 400:
                self._http_errors[rk] = self._http_errors.get(rk, 0) + 1
            dk = (m, route)
            if dk not in self._http_dur_buckets:
                self._http_dur_buckets[dk] = [0] * len(_DURATION_BUCKETS)
                self._http_dur_count[dk] = 0
                self._http_dur_sum[dk] = 0.0
            for idx, bound in enumerate(_DURATION_BUCKETS):
                if dur <= bound:
                    self._http_dur_buckets[dk][idx] += 1
            self._http_dur_count[dk] += 1
            self._http_dur_sum[dk] += dur

    def record_llm(
        self,
        model: str,
        source: str,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        thoughts_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        m = (model or "unknown")[:64]
        src = (source or "unknown")[:24]
        with self._lock:
            for ttype, qty in (
                ("prompt", prompt_tokens),
                ("completion", completion_tokens),
                ("thoughts", thoughts_tokens),
            ):
                if qty and int(qty) > 0:
                    key = (m, ttype, src)
                    self._llm_tokens[key] = self._llm_tokens.get(key, 0) + int(qty)
            if cost_usd and float(cost_usd) > 0.0:
                ck = (m, src)
                self._llm_cost[ck] = self._llm_cost.get(ck, 0.0) + float(cost_usd)

    def record_quota_exhausted(self, limit_type: str) -> None:
        lt = (limit_type or "unknown")[:40]
        with self._lock:
            self._quota_exhausted[lt] = self._quota_exhausted.get(lt, 0) + 1

    def record_grounding(self, workflow: str, *, grounded: bool, rejected_claims: int = 0) -> None:
        wf = (workflow or "unknown")[:40]
        outcome = "pass" if grounded else "reject"
        with self._lock:
            gk = (wf, outcome)
            self._grounding_checks[gk] = self._grounding_checks.get(gk, 0) + 1
            if rejected_claims and int(rejected_claims) > 0:
                self._grounding_rejected[wf] = self._grounding_rejected.get(wf, 0) + int(rejected_claims)

    def render_prometheus(self) -> str:
        lines: List[str] = []
        with self._lock:
            lines.append("# HELP assay_http_requests_total Total HTTP requests handled.")
            lines.append("# TYPE assay_http_requests_total counter")
            for (m, route, scls), val in sorted(self._http_requests.items()):
                lines.append(
                    f"assay_http_requests_total{_fmt_labels((('method', m), ('route', route), ('status_class', scls)))} {val}"
                )

            lines.append("# HELP assay_http_request_errors_total Total HTTP 4xx/5xx responses.")
            lines.append("# TYPE assay_http_request_errors_total counter")
            for (m, route, scls), val in sorted(self._http_errors.items()):
                lines.append(
                    f"assay_http_request_errors_total{_fmt_labels((('method', m), ('route', route), ('status_class', scls)))} {val}"
                )

            lines.append("# HELP assay_http_request_duration_seconds HTTP request latency histogram.")
            lines.append("# TYPE assay_http_request_duration_seconds histogram")
            for (m, route), buckets in sorted(self._http_dur_buckets.items()):
                for bound, count in zip(_DURATION_BUCKETS, buckets):
                    lines.append(
                        f"assay_http_request_duration_seconds_bucket"
                        f"{_fmt_labels((('method', m), ('route', route), ('le', f'{bound:g}')))} {count}"
                    )
                total = self._http_dur_count[(m, route)]
                lines.append(
                    f"assay_http_request_duration_seconds_bucket"
                    f"{_fmt_labels((('method', m), ('route', route), ('le', '+Inf')))} {total}"
                )
                lines.append(
                    f"assay_http_request_duration_seconds_sum{_fmt_labels((('method', m), ('route', route)))} "
                    f"{self._http_dur_sum[(m, route)]:.6f}"
                )
                lines.append(
                    f"assay_http_request_duration_seconds_count{_fmt_labels((('method', m), ('route', route)))} {total}"
                )

            lines.append("# HELP assay_llm_tokens_total Total LLM tokens processed.")
            lines.append("# TYPE assay_llm_tokens_total counter")
            for (m, ttype, src), val in sorted(self._llm_tokens.items()):
                lines.append(
                    f"assay_llm_tokens_total{_fmt_labels((('model', m), ('token_type', ttype), ('source', src)))} {val}"
                )

            lines.append("# HELP assay_llm_cost_usd_total Estimated LLM cost in USD.")
            lines.append("# TYPE assay_llm_cost_usd_total counter")
            for (m, src), val in sorted(self._llm_cost.items()):
                lines.append(
                    f"assay_llm_cost_usd_total{_fmt_labels((('model', m), ('source', src)))} {val:.8f}"
                )

            lines.append("# HELP assay_quota_exhausted_total Total HTTP 429 quota or rate-limit rejections.")
            lines.append("# TYPE assay_quota_exhausted_total counter")
            for lt, val in sorted(self._quota_exhausted.items()):
                lines.append(
                    f"assay_quota_exhausted_total{_fmt_labels((('limit_type', lt),))} {val}"
                )

            lines.append("# HELP assay_grounding_checks_total Total runtime grounding checks.")
            lines.append("# TYPE assay_grounding_checks_total counter")
            for (wf, outcome), val in sorted(self._grounding_checks.items()):
                lines.append(
                    f"assay_grounding_checks_total{_fmt_labels((('workflow', wf), ('outcome', outcome)))} {val}"
                )

            lines.append("# HELP assay_grounding_rejected_claims_total Total unsupported claims rejected.")
            lines.append("# TYPE assay_grounding_rejected_claims_total counter")
            for wf, val in sorted(self._grounding_rejected.items()):
                lines.append(
                    f"assay_grounding_rejected_claims_total{_fmt_labels((('workflow', wf),))} {val}"
                )

        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()
