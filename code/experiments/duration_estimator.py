"""Experiment duration estimation from required sample size, traffic, and reporting lag."""

from __future__ import annotations

import math
from typing import Any


def estimate_experiment_duration(
    required_per_arm: int,
    daily_traffic_per_arm: float,
    review_days: int = 0,
    reporting_lag_days: int = 0,
    max_available_days: int | None = None,
) -> dict[str, Any]:
    """Estimate experiment runtime and flag insufficient traffic or deadline infeasibility."""
    if required_per_arm <= 0:
        raise ValueError("required_per_arm must be positive.")
    if daily_traffic_per_arm <= 0:
        return {
            "feasible": False,
            "delivery_days": None,
            "total_days": None,
            "reason": "Daily traffic per arm must be positive to estimate duration.",
            "assumptions": ["No eligible traffic available for the test slot."],
        }

    delivery_days = math.ceil(required_per_arm / daily_traffic_per_arm)
    total_days = delivery_days + max(0, review_days) + max(0, reporting_lag_days)
    feasible = True
    reason = "Estimated traffic supports the target sample size."
    if max_available_days is not None and total_days > max_available_days:
        feasible = False
        reason = (
            f"Estimated {total_days} total days ({delivery_days} delivery + "
            f"{reporting_lag_days} lag + {review_days} review) exceeds available {max_available_days} days."
        )
    return {
        "feasible": feasible,
        "required_per_arm": required_per_arm,
        "daily_traffic_per_arm": daily_traffic_per_arm,
        "delivery_days": delivery_days,
        "reporting_lag_days": max(0, reporting_lag_days),
        "review_days": max(0, review_days),
        "total_days": total_days,
        "reason": reason,
        "assumptions": [
            "Constant expected daily eligible traffic per arm.",
            "Includes full reporting settlement and human review days before readout.",
        ],
    }
