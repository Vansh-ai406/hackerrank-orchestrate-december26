"""Statistical tests for A/B experiments: two-proportion z-test, Fisher exact, Bayesian, and multiplicity."""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Any


def two_proportion_test(
    successes_a: int,
    trials_a: int,
    successes_b: int,
    trials_b: int,
    confidence_level: float = 0.95,
) -> dict[str, Any]:
    """Compare two binomial proportions with pooled z-test and unpooled difference CI."""
    if trials_a <= 0 or trials_b <= 0:
        return {
            "method": "two_proportion_z_test",
            "valid": False,
            "reason": "Both arms require positive trial counts.",
            "p_value": None,
            "diff_b_minus_a": None,
            "ci_lower": None,
            "ci_upper": None,
        }
    if not (0 <= successes_a <= trials_a and 0 <= successes_b <= trials_b):
        raise ValueError("Success counts must lie within [0, trials] for both arms.")

    p_a = successes_a / trials_a
    p_b = successes_b / trials_b
    diff = p_b - p_a
    pooled = (successes_a + successes_b) / (trials_a + trials_b)
    se_pooled = math.sqrt(max(pooled * (1.0 - pooled) * (1.0 / trials_a + 1.0 / trials_b), 0.0))

    if se_pooled == 0.0:
        z_stat = 0.0
        p_value = 1.0
    else:
        z_stat = diff / se_pooled
        p_value = 2.0 * (1.0 - NormalDist().cdf(abs(z_stat)))

    se_unpooled = math.sqrt(
        max(
            p_a * (1.0 - p_a) / trials_a + p_b * (1.0 - p_b) / trials_b,
            0.0,
        )
    )
    z_crit = NormalDist().inv_cdf(0.5 + confidence_level / 2.0)
    return {
        "method": "two_proportion_z_test",
        "valid": True,
        "rate_a": p_a,
        "rate_b": p_b,
        "diff_b_minus_a": diff,
        "z_statistic": z_stat,
        "p_value": p_value,
        "confidence_level": confidence_level,
        "ci_lower": diff - z_crit * se_unpooled,
        "ci_upper": diff + z_crit * se_unpooled,
    }


def fishers_exact_test(
    successes_a: int,
    trials_a: int,
    successes_b: int,
    trials_b: int,
) -> dict[str, Any]:
    """Run two-sided Fisher's exact test for small-sample contingency tables."""
    if trials_a <= 0 or trials_b <= 0:
        return {
            "method": "fishers_exact_test",
            "valid": False,
            "p_value": None,
            "odds_ratio": None,
        }
    from scipy.stats import fisher_exact

    table = [
        [successes_b, trials_b - successes_b],
        [successes_a, trials_a - successes_a],
    ]
    result = fisher_exact(table, alternative="two-sided")
    return {
        "method": "fishers_exact_test",
        "valid": True,
        "rate_a": successes_a / trials_a,
        "rate_b": successes_b / trials_b,
        "diff_b_minus_a": (successes_b / trials_b) - (successes_a / trials_a),
        "odds_ratio": float(result.statistic),
        "p_value": float(result.pvalue),
    }


def bayesian_ab_comparison(
    successes_a: int,
    trials_a: int,
    successes_b: int,
    trials_b: int,
    prior_alpha: float = 0.5,
    prior_beta: float = 0.5,
    grid_points: int = 400,
) -> dict[str, Any]:
    """Deterministic numerical integration of P(p_B > p_A | data) under Beta-Binomial model."""
    if trials_a <= 0 or trials_b <= 0:
        return {
            "method": "beta_binomial_quadrature",
            "valid": False,
            "prob_b_beats_a": None,
            "prob_a_beats_b": None,
        }
    from scipy.stats import beta

    alpha_a = prior_alpha + successes_a
    beta_a = prior_beta + trials_a - successes_a
    alpha_b = prior_alpha + successes_b
    beta_b = prior_beta + trials_b - successes_b

    step = 1.0 / grid_points
    xs = [(i + 0.5) * step for i in range(grid_points)]
    prob_b_beats_a = 0.0
    for x in xs:
        pdf_b = float(beta.pdf(x, alpha_b, beta_b))
        cdf_a = float(beta.cdf(x, alpha_a, beta_a))
        prob_b_beats_a += pdf_b * cdf_a * step
    prob_b_beats_a = max(0.0, min(1.0, prob_b_beats_a))
    return {
        "method": "beta_binomial_quadrature",
        "valid": True,
        "prior_alpha": prior_alpha,
        "prior_beta": prior_beta,
        "posterior_mean_a": alpha_a / (alpha_a + beta_a),
        "posterior_mean_b": alpha_b / (alpha_b + beta_b),
        "prob_b_beats_a": round(prob_b_beats_a, 6),
        "prob_a_beats_b": round(1.0 - prob_b_beats_a, 6),
    }


def holm_bonferroni_adjust(p_values: list[float]) -> list[float]:
    """Apply Holm-Bonferroni step-down adjustment for multiple hypothesis tests."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda pair: pair[1])
    adjusted = [0.0] * m
    running_max = 0.0
    for rank, (orig_idx, p_val) in enumerate(indexed):
        scaled = min(1.0, p_val * (m - rank))
        running_max = max(running_max, scaled)
        adjusted[orig_idx] = running_max
    return adjusted
