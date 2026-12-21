"""Confidence intervals and configurable evidence-strength categories."""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any


@dataclass(frozen=True)
class ConfidencePolicy:
    confidence_level: float = 0.95
    prior_alpha: float = 0.5
    prior_beta: float = 0.5
    high_min_sample_size: int = 200
    high_max_interval_width_pct: float = 5.0
    moderate_min_sample_size: int = 50
    moderate_max_interval_width_pct: float = 15.0
    require_secondary_interval_pass: bool = False

    def __post_init__(self) -> None:
        if not 0 < self.confidence_level < 1:
            raise ValueError("confidence_level must be between zero and one")
        if self.prior_alpha <= 0 or self.prior_beta <= 0:
            raise ValueError("Beta prior parameters must be positive")
        if self.high_min_sample_size < self.moderate_min_sample_size:
            raise ValueError("high_min_sample_size must not be below moderate_min_sample_size")
        if self.moderate_min_sample_size < 1:
            raise ValueError("moderate_min_sample_size must be positive")
        if (
            self.high_max_interval_width_pct <= 0
            or self.moderate_max_interval_width_pct < self.high_max_interval_width_pct
        ):
            raise ValueError("interval-width thresholds must be positive and ordered")


def wilson_interval(
    successes: int,
    trials: int,
    confidence_level: float = 0.95,
) -> dict[str, float | int | str] | None:
    """Return a two-sided Wilson score interval for a binomial proportion."""
    if trials < 0 or successes < 0 or successes > trials:
        raise ValueError("Binomial counts must satisfy 0 <= successes <= trials")
    if not 0 < confidence_level < 1:
        raise ValueError("confidence_level must be between zero and one")
    if trials == 0:
        return None

    z = NormalDist().inv_cdf(0.5 + confidence_level / 2)
    proportion = successes / trials
    denominator = 1 + z * z / trials
    center = (proportion + z * z / (2 * trials)) / denominator
    margin = (
        z
        * math.sqrt(
            proportion * (1 - proportion) / trials
            + z * z / (4 * trials * trials)
        )
        / denominator
    )
    return {
        "point_estimate": proportion,
        "lower_bound": max(0.0, center - margin),
        "upper_bound": min(1.0, center + margin),
        "sample_size": trials,
        "confidence_level": confidence_level,
        "method": "Wilson score interval",
    }


def beta_binomial_posterior(
    successes: int,
    trials: int,
    policy: ConfidencePolicy,
) -> dict[str, float | int | str] | None:
    """Return the posterior mean and equal-tailed credible interval for a rate."""
    if trials < 0 or successes < 0 or successes > trials:
        raise ValueError("Binomial counts must satisfy 0 <= successes <= trials")
    if trials == 0:
        return None

    from scipy.stats import beta

    alpha = policy.prior_alpha + successes
    beta_parameter = policy.prior_beta + trials - successes
    tail_probability = (1 - policy.confidence_level) / 2
    return {
        "point_estimate": alpha / (alpha + beta_parameter),
        "lower_bound": float(beta.ppf(tail_probability, alpha, beta_parameter)),
        "upper_bound": float(beta.ppf(1 - tail_probability, alpha, beta_parameter)),
        "sample_size": trials,
        "confidence_level": policy.confidence_level,
        "method": "Beta-Binomial posterior credible interval",
        "prior_alpha": policy.prior_alpha,
        "prior_beta": policy.prior_beta,
    }


def poisson_cost_interval(
    outcomes: int,
    spend_usd: float,
    confidence_level: float = 0.95,
) -> dict[str, float | int | str | None] | None:
    """Transform an exact Poisson count interval into cost per outcome."""
    if outcomes < 0:
        raise ValueError("outcomes must be non-negative")
    if not math.isfinite(spend_usd) or spend_usd < 0:
        raise ValueError("spend_usd must be finite and non-negative")
    if not 0 < confidence_level < 1:
        raise ValueError("confidence_level must be between zero and one")
    if spend_usd == 0:
        return None

    from scipy.stats import chi2

    tail_probability = (1 - confidence_level) / 2
    lower_rate = (
        0.5 * float(chi2.ppf(tail_probability, 2 * outcomes)) / spend_usd
        if outcomes > 0
        else 0.0
    )
    upper_rate = (
        0.5 * float(chi2.ppf(1 - tail_probability, 2 * (outcomes + 1)))
        / spend_usd
    )
    point_estimate = spend_usd / outcomes if outcomes > 0 else None
    return {
        "point_estimate": point_estimate,
        "lower_bound": 1 / upper_rate if upper_rate > 0 else None,
        "upper_bound": 1 / lower_rate if lower_rate > 0 else None,
        "sample_size": outcomes,
        "exposure_usd": spend_usd,
        "confidence_level": confidence_level,
        "method": "Garwood exact Poisson interval transformed to cost per outcome",
    }


def evidence_confidence_category(
    interval: dict[str, Any] | None,
    policy: ConfidencePolicy,
    outcome_status: str,
    secondary_status: str,
) -> str:
    if outcome_status in {"partial_window", "pending"} or secondary_status in {
        "partial_window",
        "pending",
    }:
        return "pending outcome data"
    if interval is None:
        return "insufficient evidence"

    sample_size = int(interval["sample_size"])
    width_pct = (float(interval["upper_bound"]) - float(interval["lower_bound"])) * 100
    if (
        sample_size >= policy.high_min_sample_size
        and width_pct <= policy.high_max_interval_width_pct
    ):
        return "high evidence confidence"
    if (
        sample_size >= policy.moderate_min_sample_size
        and width_pct <= policy.moderate_max_interval_width_pct
    ):
        return "moderate evidence confidence"
    return "low evidence confidence"


def interval_satisfies_limit(
    interval: dict[str, Any] | None,
    operator: str,
    limit_pct: float,
) -> bool | None:
    if interval is None:
        return None
    lower = float(interval["lower_bound"]) * 100
    upper = float(interval["upper_bound"]) * 100
    if operator == "<":
        return upper < limit_pct
    if operator == "<=":
        return upper <= limit_pct
    if operator == ">":
        return lower > limit_pct
    if operator == ">=":
        return lower >= limit_pct
    if operator == "==":
        return lower == limit_pct and upper == limit_pct
    raise ValueError(f"Unsupported metric operator: {operator}")
