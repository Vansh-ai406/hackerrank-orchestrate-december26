"""Configurable experiment decision rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


VERDICT_ADOPT_A = "Adopt variant A"
VERDICT_ADOPT_B = "Adopt variant B"
VERDICT_CONTINUE = "Continue collecting evidence"
VERDICT_NO_DIFF = "No reliable difference"
VERDICT_INSUFFICIENT = "Inconclusive due to insufficient sample"
VERDICT_STOP_RISK = "Stop because of a protected-metric risk"


@dataclass(frozen=True)
class ExperimentDecisionPolicy:
    alpha: float = 0.05
    min_sample_per_arm: int = 30
    use_fisher_below_sample: int = 100
    require_settled_outcomes: bool = True
    require_secondary_safety: bool = True
    bayesian_prob_threshold: float = 0.95


def decide_experiment_outcome(
    arm_a: dict[str, Any],
    arm_b: dict[str, Any],
    statistical_result: dict[str, Any],
    policy: ExperimentDecisionPolicy | None = None,
    bayesian_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a structured verdict among the six supported experiment decision rules."""
    cfg = policy or ExperimentDecisionPolicy()

    if cfg.require_secondary_safety:
        if arm_a.get("secondary_pass") is False or arm_b.get("secondary_pass") is False:
            failing = [
                arm["arm_id"]
                for arm in (arm_a, arm_b)
                if arm.get("secondary_pass") is False
            ]
            return {
                "verdict": VERDICT_STOP_RISK,
                "winning_arm": None,
                "reason": (
                    f"Protected secondary metric breached limit on arm(s): {', '.join(failing)}."
                ),
            }

    if cfg.require_settled_outcomes and (
        arm_a.get("outcome_status") != "confirmed"
        or arm_b.get("outcome_status") != "confirmed"
    ):
        return {
            "verdict": VERDICT_CONTINUE,
            "winning_arm": None,
            "reason": "Outcome reports are not yet settled for both arms by the cutoff.",
        }

    trials_a = int(arm_a.get("trials") or 0)
    trials_b = int(arm_b.get("trials") or 0)
    if trials_a < cfg.min_sample_per_arm or trials_b < cfg.min_sample_per_arm:
        return {
            "verdict": VERDICT_INSUFFICIENT,
            "winning_arm": None,
            "reason": (
                f"Sample sizes ({trials_a}, {trials_b}) are below the configured "
                f"minimum {cfg.min_sample_per_arm} per arm."
            ),
        }

    p_value = statistical_result.get("p_value")
    diff = statistical_result.get("diff_b_minus_a")
    if p_value is None or diff is None:
        return {
            "verdict": VERDICT_INSUFFICIENT,
            "winning_arm": None,
            "reason": "Statistical comparison could not be computed from available arm totals.",
        }

    if float(p_value) < cfg.alpha:
        if float(diff) > 0:
            return {
                "verdict": VERDICT_ADOPT_B,
                "winning_arm": arm_b.get("arm_id"),
                "reason": (
                    f"{arm_b.get('arm_id')} outperformed {arm_a.get('arm_id')} "
                    f"(diff={diff:+.4f}, p={p_value:.4f} < {cfg.alpha})."
                ),
            }
        if float(diff) < 0:
            return {
                "verdict": VERDICT_ADOPT_A,
                "winning_arm": arm_a.get("arm_id"),
                "reason": (
                    f"{arm_a.get('arm_id')} outperformed {arm_b.get('arm_id')} "
                    f"(diff={diff:+.4f}, p={p_value:.4f} < {cfg.alpha})."
                ),
            }

    if bayesian_result and bayesian_result.get("valid"):
        prob_b = float(bayesian_result["prob_b_beats_a"])
        if prob_b >= cfg.bayesian_prob_threshold and float(p_value) < cfg.alpha * 2:
            return {
                "verdict": VERDICT_ADOPT_B,
                "winning_arm": arm_b.get("arm_id"),
                "reason": (
                    f"Bayesian posterior P(B > A)={prob_b:.3f} reached threshold {cfg.bayesian_prob_threshold}."
                ),
            }

    return {
        "verdict": VERDICT_NO_DIFF,
        "winning_arm": None,
        "reason": (
            f"Observed difference ({diff:+.4f}) is not statistically reliable (p={p_value:.4f} >= {cfg.alpha})."
        ),
    }
