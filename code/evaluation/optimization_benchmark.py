"""Fair benchmark comparing the ranked allocator baseline with the constrained optimizer."""

from __future__ import annotations

import time
from typing import Any

from agent import CampaignAgent, EvidenceStore


def run_optimization_benchmark(store: EvidenceStore) -> dict[str, Any]:
    """Compare ranked baseline and constrained LP optimizer on identical evidence segments."""
    agent = CampaignAgent(store, use_model=False)
    total_requests = len(store.requests)
    optimized_requests = 0
    total_opt_ms = 0.0
    baseline_util_sum = 0.0
    optimized_util_sum = 0.0
    outcome_deltas: list[float] = []
    net_value_deltas: list[float] = []
    constraint_violations = 0

    for request in store.requests:
        budget = float(request["budget_usd"])
        t0 = time.perf_counter()
        row, trace = agent.plan(request)
        total_opt_ms += (time.perf_counter() - t0) * 1000.0
        opt = (trace.get("decision") or {}).get("optimization") or {}
        if opt.get("status") == "optimized":
            optimized_requests += 1
        base = opt.get("ranked_baseline") or {}
        sel = opt.get("optimized_result") or {}
        if budget > 0:
            baseline_util_sum += float(base.get("allocated_usd") or 0.0) / budget
            optimized_util_sum += float(sel.get("allocated_usd") or 0.0) / budget
        if float(sel.get("allocated_usd") or 0.0) > budget + 0.01:
            constraint_violations += 1

        if (
            opt.get("status") == "optimized"
            and base.get("within_historical_spend_support") is True
            and sel.get("within_historical_spend_support") is True
        ):
            b_out = float(base.get("estimated_outcomes") or 0.0)
            s_out = float(sel.get("estimated_outcomes") or 0.0)
            if b_out > 0 and request["objective"] in {"cost_per_outcome", "max_confirmed_outcomes"}:
                outcome_deltas.append((s_out - b_out) / b_out)
            if (
                request["objective"] == "net_value"
                and base.get("estimated_net_value_usd") is not None
                and sel.get("estimated_net_value_usd") is not None
            ):
                net_value_deltas.append(
                    float(sel["estimated_net_value_usd"]) - float(base["estimated_net_value_usd"])
                )

    return {
        "total_requests": total_requests,
        "optimized_requests": optimized_requests,
        "mean_request_ms": round(total_opt_ms / max(total_requests, 1), 3),
        "mean_baseline_utilization": round(baseline_util_sum / max(total_requests, 1), 4),
        "mean_optimized_utilization": round(optimized_util_sum / max(total_requests, 1), 4),
        "outcome_comparison_count": len(outcome_deltas),
        "mean_projected_outcome_delta": (
            round(sum(outcome_deltas) / len(outcome_deltas), 5) if outcome_deltas else 0.0
        ),
        "net_value_comparison_count": len(net_value_deltas),
        "mean_projected_net_value_delta_usd": (
            round(sum(net_value_deltas) / len(net_value_deltas), 2) if net_value_deltas else 0.0
        ),
        "constraint_violations": constraint_violations,
        "note": "Outcome and net-value comparisons are historical-segment projections, not causal guarantees.",
    }
