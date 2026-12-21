"""Provider measurements shared by every workflow. Missing measurements stay null."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings

# Estimated USD per 1M tokens (input, output). Unknown live models stay None (never invented).
MODEL_PRICING_PER_1M: Dict[str, Tuple[float, float]] = {
    "gemini-3.8-flash": (0.15, 0.60),
    "gemini-3.5-flash-lite": (0.075, 0.30),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
}

FIELDS = (
    "latency_ms", "total_wall_ms", "retrieval_ms", "attempts", "prompt_tokens", "completion_tokens",
    "thoughts_tokens", "total_tokens", "cost_usd", "source", "model", "requested_model",
    "fallback_used", "finish_reason", "served_model_verified", "request_id", "trace_id",
)


def estimate_cost_usd(
    model: Optional[str],
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    *,
    thoughts_tokens: Optional[int] = 0,
    source: Optional[str] = "live",
) -> Optional[float]:
    """Compute estimated USD cost from token counts and MODEL_PRICING_PER_1M.

    Mock runs return 0.0. Live runs with missing tokens or unknown model prices return None.
    """
    src = (source or "unknown").lower()
    if src in ("mock", "fallback", "deterministic"):
        return 0.0
    if prompt_tokens is None or completion_tokens is None:
        return None
    norm_model = (model or "").strip().lower()
    rates = MODEL_PRICING_PER_1M.get(norm_model)
    if rates is None:
        return None
    in_rate, out_rate = rates
    p_tok = max(0, int(prompt_tokens))
    c_tok = max(0, int(completion_tokens))
    t_tok = max(0, int(thoughts_tokens or 0))
    cost = (p_tok * in_rate + (c_tok + t_tok) * out_rate) / 1_000_000.0
    return round(cost, 8)


def _active_trace_id() -> Optional[str]:
    try:
        from app.core.otel import current_trace_id

        return current_trace_id()
    except Exception:
        return None


def provider_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    metrics = {key: result.get(key) for key in FIELDS}
    total_tokens = result.get("total_tokens", result.get("tokens"))
    source = result.get("source", "unknown")
    model = result.get("model") or result.get("model_used") or "unknown"
    cost_usd = result.get("cost_usd")
    if cost_usd is None and result:
        cost_usd = estimate_cost_usd(
            model,
            result.get("prompt_tokens"),
            result.get("completion_tokens"),
            thoughts_tokens=result.get("thoughts_tokens"),
            source=source,
        )
    metrics.update({
        "total_tokens": total_tokens,
        "cost_usd": cost_usd,
        "source": source,
        "model": model,
        "requested_model": result.get("requested_model", settings.DEFAULT_MODEL),
        "fallback_used": bool(result.get("fallback_used", False)),
        "served_model_verified": bool(result.get("served_model_verified", False)),
        "trace_id": result.get("trace_id") or _active_trace_id(),
    })
    return metrics


def aggregate_metrics(
    calls: List[Dict[str, Any]],
    *,
    wall_ms: Optional[float] = None,
    retrieval_ms: Optional[float] = None,
    request_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    sequential: bool = False,
) -> Dict[str, Any]:
    """Aggregate parallel/sequential call metrics without inventing nulls or summing parallel latencies."""
    metrics = provider_metrics({})
    metrics["calls"] = calls

    def _is_int(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    def _is_num(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    for field in ("attempts", "prompt_tokens", "completion_tokens", "thoughts_tokens", "total_tokens"):
        values = [call.get(field) for call in calls]
        metrics[field] = sum(values) if values and all(_is_int(v) for v in values) else None

    if calls:
        for field in ("source", "model", "requested_model", "finish_reason"):
            values = {call.get(field) for call in calls}
            metrics[field] = next(iter(values)) if len(values) == 1 else "mixed"

    # Never sum parallel latencies: use max() for parallel fan-out, sum() only when sequential=True.
    lat_values = [float(c["latency_ms"]) for c in calls if _is_num(c.get("latency_ms"))]
    wall_values = [float(c["total_wall_ms"]) for c in calls if _is_num(c.get("total_wall_ms"))]
    if wall_ms is not None:
        eff_wall = round(max(0.0, float(wall_ms)), 2)
    elif wall_values:
        eff_wall = round(sum(wall_values) if sequential else max(wall_values), 2)
    elif lat_values:
        eff_wall = round(sum(lat_values) if sequential else max(lat_values), 2)
    else:
        eff_wall = None

    if sequential and calls and all(_is_num(c.get("latency_ms")) for c in calls):
        metrics["latency_ms"] = round(sum(lat_values), 2)
    elif lat_values:
        metrics["latency_ms"] = round(sum(lat_values) if sequential else max(lat_values), 2)
    else:
        # Preserve None when provider latency was never measured (do not conflate with wall_ms).
        metrics["latency_ms"] = None
    metrics["total_wall_ms"] = eff_wall

    if retrieval_ms is not None:
        metrics["retrieval_ms"] = round(max(0.0, float(retrieval_ms)), 2)
    else:
        ret_values = [float(c["retrieval_ms"]) for c in calls if _is_num(c.get("retrieval_ms"))]
        metrics["retrieval_ms"] = round(sum(ret_values), 2) if ret_values else 0.0

    # Aggregate cost_usd across all calls; preserve None if any live call lacks cost data.
    call_costs = []
    for c in calls:
        cv = c.get("cost_usd")
        if cv is None:
            cv = estimate_cost_usd(
                c.get("model"),
                c.get("prompt_tokens"),
                c.get("completion_tokens"),
                thoughts_tokens=c.get("thoughts_tokens"),
                source=c.get("source"),
            )
        call_costs.append(cv)
    if not calls:
        metrics["cost_usd"] = 0.0
    elif all(v is not None for v in call_costs):
        metrics["cost_usd"] = round(sum(float(v) for v in call_costs), 8)
    else:
        metrics["cost_usd"] = None

    req_ids = [c.get("request_id") for c in calls if c.get("request_id")]
    tr_ids = [c.get("trace_id") for c in calls if c.get("trace_id")]
    metrics["request_id"] = request_id or (req_ids[0] if req_ids else None)
    metrics["trace_id"] = trace_id or (tr_ids[0] if tr_ids else _active_trace_id())

    metrics["fallback_used"] = any(c.get("fallback_used") for c in calls)
    metrics["served_model_verified"] = bool(calls) and all(c.get("served_model_verified") for c in calls)
    return metrics


def persistence_metrics(metrics: Dict[str, Any]) -> Dict[str, Any]:
    return {key: metrics.get(key) for key in FIELDS}
