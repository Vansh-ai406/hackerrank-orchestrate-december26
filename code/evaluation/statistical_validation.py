"""Independent Monte Carlo validation of confidence intervals, Type I error, and statistical power."""

from __future__ import annotations

import random
from typing import Any

from campaign_statistics.uncertainty import ConfidencePolicy, beta_binomial_posterior, wilson_interval
from experiments.sample_size_calculator import required_sample_size_per_arm
from experiments.statistical_tests import two_proportion_test


def run_statistical_validation(seed: int = 20261216) -> dict[str, Any]:
    """Validate Wilson CI coverage, Bayesian shrinkage, Type I error, and power on synthetic data."""
    rng = random.Random(seed)
    coverage_trials = 400
    coverage_results = []
    for true_p, n in ((0.08, 100), (0.20, 200), (0.05, 50)):
        covered = 0
        for _ in range(coverage_trials):
            k = rng.binomialvariate(n, true_p)
            interval = wilson_interval(k, n, confidence_level=0.95)
            if interval and interval["lower_bound"] <= true_p <= interval["upper_bound"]:
                covered += 1
        coverage_results.append(
            {
                "true_p": true_p,
                "n": n,
                "empirical_coverage": round(covered / coverage_trials, 4),
            }
        )

    # Null false-positive rate (Type I error) for two_proportion_test at alpha=0.05
    null_trials = 300
    false_positives = 0
    for _ in range(null_trials):
        k_a = rng.binomialvariate(200, 0.12)
        k_b = rng.binomialvariate(200, 0.12)
        res = two_proportion_test(k_a, 200, k_b, 200)
        if res["valid"] and float(res["p_value"]) < 0.05:
            false_positives += 1
    false_positive_rate = round(false_positives / null_trials, 4)

    # Empirical power at required_sample_size_per_arm(0.10, 0.05, alpha=0.05, power=0.80)
    plan = required_sample_size_per_arm(0.10, 0.05, alpha=0.05, power=0.80)
    n_arm = int(plan["required_per_arm"])
    power_trials = 200
    detections = 0
    for _ in range(power_trials):
        k_a = rng.binomialvariate(n_arm, 0.10)
        k_b = rng.binomialvariate(n_arm, 0.15)
        res = two_proportion_test(k_a, n_arm, k_b, n_arm)
        if res["valid"] and float(res["p_value"]) < 0.05:
            detections += 1
    empirical_power = round(detections / power_trials, 4)

    # Bayesian shrinkage check on low-volume sample
    policy = ConfidencePolicy(prior_alpha=1.0, prior_beta=9.0)
    posterior = beta_binomial_posterior(1, 2, policy)
    shrinkage_ok = posterior is not None and 0.10 < float(posterior["point_estimate"]) < 0.50

    return {
        "wilson_coverage": coverage_results,
        "false_positive_rate_alpha_0_05": false_positive_rate,
        "empirical_power_target_0_80": empirical_power,
        "power_sample_per_arm": n_arm,
        "bayesian_shrinkage_verified": shrinkage_ok,
        "passed": (
            all(item["empirical_coverage"] >= 0.90 for item in coverage_results)
            and false_positive_rate <= 0.08
            and empirical_power >= 0.70
            and shrinkage_ok
        ),
    }
