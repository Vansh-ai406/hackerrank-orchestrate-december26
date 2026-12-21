"""Sample-size calculation for A/B experiments."""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Any


def required_sample_size_per_arm(
    baseline_rate: float,
    minimum_detectable_effect: float,
    alpha: float = 0.05,
    power: float = 0.80,
    two_sided: bool = True,
) -> dict[str, Any]:
    """Compute approximate required sample size per arm for comparing two proportions."""
    if not (0.0 < baseline_rate < 1.0):
        raise ValueError("baseline_rate must be strictly between 0 and 1.")
    if minimum_detectable_effect == 0.0:
        raise ValueError("minimum_detectable_effect must be non-zero.")
    target_rate = baseline_rate + minimum_detectable_effect
    if not (0.0 < target_rate < 1.0):
        raise ValueError("baseline_rate + minimum_detectable_effect must lie in (0, 1).")
    if not (0.0 < alpha < 1.0) or not (0.0 < power < 1.0):
        raise ValueError("alpha and power must lie strictly between 0 and 1.")

    dist = NormalDist()
    z_alpha = dist.inv_cdf(1.0 - (alpha / 2.0 if two_sided else alpha))
    z_beta = dist.inv_cdf(power)
    pooled = 0.5 * (baseline_rate + target_rate)
    numerator = (
        z_alpha * math.sqrt(2.0 * pooled * (1.0 - pooled))
        + z_beta
        * math.sqrt(
            baseline_rate * (1.0 - baseline_rate) + target_rate * (1.0 - target_rate)
        )
    ) ** 2
    per_arm = math.ceil(numerator / (minimum_detectable_effect ** 2))
    return {
        "required_per_arm": per_arm,
        "total_required": per_arm * 2,
        "baseline_rate": baseline_rate,
        "target_rate": target_rate,
        "minimum_detectable_effect": minimum_detectable_effect,
        "alpha": alpha,
        "power": power,
        "two_sided": two_sided,
        "assumptions": [
            "Equal 50/50 randomized traffic split between control and treatment arms.",
            "Normal approximation to binomial two-proportion comparison.",
            "Assumes outcomes settle within the planned observation and reporting window.",
        ],
    }
