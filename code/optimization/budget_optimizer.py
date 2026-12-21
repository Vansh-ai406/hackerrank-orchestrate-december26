"""Linear budget allocation over historically supported spend segments."""

from __future__ import annotations

import math
from dataclasses import dataclass
from time import perf_counter
from typing import Literal


Objective = Literal["cost_per_outcome", "max_confirmed_outcomes", "net_value"]
CandidateKey = tuple[str, str]


@dataclass(frozen=True)
class SpendSegment:
    candidate_key: CandidateKey
    scope_id: str
    max_spend_usd: float
    outcomes_per_dollar: float
    unit_value_usd: float | None
    source_id: str


@dataclass(frozen=True)
class OptimizationResult:
    status: str
    message: str
    allocations: dict[CandidateKey, float]
    expected_outcomes: float
    expected_net_value_usd: float | None
    runtime_ms: float
    segment_count: int


def estimate_segment_allocations(
    segments: list[SpendSegment],
    allocations: dict[CandidateKey, float],
) -> dict[str, float | bool | None]:
    """Estimate legacy allocations only within the same supported response segments."""
    grouped: dict[CandidateKey, list[SpendSegment]] = {}
    for segment in segments:
        grouped.setdefault(segment.candidate_key, []).append(segment)

    estimated_outcomes = 0.0
    estimated_net_value = 0.0
    net_value_available = True
    allocated = 0.0
    supported = True
    for key, amount in allocations.items():
        remaining = max(0.0, amount)
        allocated += remaining
        candidate_segments = sorted(
            grouped.get(key, []),
            key=lambda segment: (-segment.outcomes_per_dollar, segment.source_id),
        )
        for segment in candidate_segments:
            spend = min(remaining, segment.max_spend_usd)
            estimated_outcomes += spend * segment.outcomes_per_dollar
            if segment.unit_value_usd is None:
                net_value_available = False
            else:
                estimated_net_value += spend * (
                    segment.outcomes_per_dollar * segment.unit_value_usd - 1.0
                )
            remaining = round(remaining - spend, 8)
            if remaining <= 1e-8:
                break
        if remaining > 0.01:
            supported = False

    return {
        "allocated_usd": round(allocated, 2),
        "estimated_outcomes": round(estimated_outcomes, 4),
        "estimated_net_value_usd": (
            round(estimated_net_value, 2) if net_value_available else None
        ),
        "within_historical_spend_support": supported,
    }


def optimize_budget(
    segments: list[SpendSegment],
    budget_usd: float,
    candidate_caps: dict[CandidateKey, float],
    scope_caps: dict[str, float],
    objective: Objective,
) -> OptimizationResult:
    """Optimize across supported segments without exceeding any spend cap."""
    if not math.isfinite(budget_usd) or budget_usd < 0:
        raise ValueError("budget_usd must be finite and non-negative")
    if objective not in {
        "cost_per_outcome",
        "max_confirmed_outcomes",
        "net_value",
    }:
        raise ValueError(f"Unsupported optimization objective: {objective}")
    if not segments:
        return OptimizationResult(
            "no_supported_response",
            "No fully confirmed spend-response segments are available.",
            {},
            0.0,
            0.0 if objective == "net_value" else None,
            0.0,
            0,
        )

    ordered = sorted(
        segments,
        key=lambda segment: (
            segment.candidate_key,
            -segment.outcomes_per_dollar,
            segment.source_id,
        ),
    )
    for segment in ordered:
        if (
            not math.isfinite(segment.max_spend_usd)
            or segment.max_spend_usd < 0
            or not math.isfinite(segment.outcomes_per_dollar)
            or segment.outcomes_per_dollar < 0
        ):
            raise ValueError("Spend segments must have finite non-negative spend and response rates")
        if objective == "net_value" and (
            segment.unit_value_usd is None
            or not math.isfinite(segment.unit_value_usd)
        ):
            return OptimizationResult(
                "unsupported_net_value",
                "A segment is missing a finite signed value per qualifying outcome.",
                {},
                0.0,
                None,
                0.0,
                len(ordered),
            )

    try:
        from scipy.optimize import linprog
    except ImportError:
        return OptimizationResult(
            "optimizer_unavailable",
            "SciPy is unavailable; use the ranked allocator as a safe fallback.",
            {},
            0.0,
            None,
            0.0,
            len(ordered),
        )

    candidate_keys = sorted({segment.candidate_key for segment in ordered})
    scope_ids = sorted({segment.scope_id for segment in ordered})
    constraints: list[list[float]] = []
    limits: list[float] = []

    constraints.append([1.0] * len(ordered))
    limits.append(budget_usd)

    for key in candidate_keys:
        row = [float(segment.candidate_key == key) for segment in ordered]
        constraints.append(row)
        limits.append(max(0.0, candidate_caps.get(key, 0.0)))

    for scope_id in scope_ids:
        row = [float(segment.scope_id == scope_id) for segment in ordered]
        constraints.append(row)
        limits.append(max(0.0, scope_caps.get(scope_id, 0.0)))

    coefficients = []
    for segment in ordered:
        if objective == "net_value":
            coefficient = (
                segment.outcomes_per_dollar * float(segment.unit_value_usd) - 1.0
            )
        else:
            coefficient = segment.outcomes_per_dollar
        coefficients.append(-coefficient)

    started = perf_counter()
    result = linprog(
        coefficients,
        A_ub=constraints,
        b_ub=limits,
        bounds=[
            (0.0, min(segment.max_spend_usd, budget_usd))
            for segment in ordered
        ],
        method="highs",
    )
    runtime_ms = (perf_counter() - started) * 1000
    if not result.success:
        return OptimizationResult(
            "solver_failed",
            f"Linear optimization failed: {result.message}",
            {},
            0.0,
            None,
            runtime_ms,
            len(ordered),
        )

    allocations: dict[CandidateKey, float] = {}
    expected_outcomes = 0.0
    expected_net_value = 0.0
    for segment, amount in zip(ordered, result.x):
        rounded_amount = math.floor((float(amount) + 1e-9) * 100) / 100
        if rounded_amount <= 0:
            continue
        allocations[segment.candidate_key] = round(
            allocations.get(segment.candidate_key, 0.0) + rounded_amount,
            2,
        )
        expected_outcomes += rounded_amount * segment.outcomes_per_dollar
        if objective == "net_value":
            expected_net_value += rounded_amount * (
                segment.outcomes_per_dollar * float(segment.unit_value_usd) - 1.0
            )

    return OptimizationResult(
        "optimized",
        "Optimized within confirmed historical response segments and hard spend caps.",
        allocations,
        expected_outcomes,
        expected_net_value if objective == "net_value" else None,
        runtime_ms,
        len(ordered),
    )
