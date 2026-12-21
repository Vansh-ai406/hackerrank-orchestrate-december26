"""Completed experiment analysis and design-isolation validation."""

from __future__ import annotations

import re
from typing import Any

from experiments.experiment_decision import ExperimentDecisionPolicy, decide_experiment_outcome
from experiments.statistical_tests import (
    bayesian_ab_comparison,
    fishers_exact_test,
    two_proportion_test,
)


def validate_experiment_design(
    arm_records: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Verify whether a completed comparison isolates a single factor or tests bundled variants."""
    all_rows = [row for rows in arm_records.values() for row in rows]
    changed_texts = [str(test.get("changed_element") or "") for test, _, _ in all_rows]
    held_texts = [str(test.get("held_fixed") or "") for test, _, _ in all_rows]
    joined_changed = " ".join(changed_texts)

    # Detect multi-factor changes explicitly noted in ab_tests metadata
    multi_factor_signals = []
    if re.search(r"\b(?:both|and|also)\b", joined_changed, re.I) and (
        re.search(r"\bCTA\s+changed\b", joined_changed, re.I)
        or re.search(r"\bchanged\s+in\s+both\b", joined_changed, re.I)
    ):
        multi_factor_signals.append("Multiple creative changes reported between arms.")

    scopes_by_arm = {
        arm_id: {
            (
                candidate.scope.get("region"),
                candidate.scope.get("platform"),
                candidate.scope.get("placement"),
                candidate.scope.get("audience"),
            )
            for _, _, candidate in rows
        }
        for arm_id, rows in arm_records.items()
    }
    arm_scope_sets = list(scopes_by_arm.values())
    if len(arm_scope_sets) >= 2 and arm_scope_sets[0] != arm_scope_sets[1]:
        multi_factor_signals.append(
            "Arms ran across different market, platform, placement, or audience scopes."
        )

    isolated = len(multi_factor_signals) == 0
    return {
        "design_isolated": isolated,
        "attribution_scope": (
            "single_factor" if isolated else "complete_variants_only"
        ),
        "warnings": (
            multi_factor_signals
            if multi_factor_signals
            else []
        ),
        "held_fixed_summary": held_texts[0][:500] if held_texts else "",
    }


def analyze_completed_experiment(
    comparison_id: str,
    arm_records: dict[str, list[tuple[dict[str, Any], dict[str, Any], Any]]],
    arm_summaries: list[dict[str, Any]],
    policy: ExperimentDecisionPolicy | None = None,
) -> dict[str, Any]:
    """Run design validation, frequentist/Bayesian tests, and decision verdict on an A/B test."""
    cfg = policy or ExperimentDecisionPolicy()
    design = validate_experiment_design(arm_records)

    if len(arm_summaries) < 2:
        return {
            "comparison_id": comparison_id,
            "design_validation": design,
            "statistical_test": None,
            "bayesian_comparison": None,
            "decision": {
                "verdict": "Inconclusive due to insufficient sample",
                "winning_arm": None,
                "reason": "Fewer than two arms available by cutoff.",
            },
        }

    arm_a, arm_b = arm_summaries[0], arm_summaries[1]
    trials_a = int(arm_a.get("trials") or 0)
    trials_b = int(arm_b.get("trials") or 0)
    succ_a = int(arm_a.get("outcomes") or 0) if arm_a.get("outcomes") is not None else 0
    succ_b = int(arm_b.get("outcomes") or 0) if arm_b.get("outcomes") is not None else 0

    if trials_a <= 0 or trials_b <= 0 or arm_a.get("outcomes") is None or arm_b.get("outcomes") is None:
        stat_result: dict[str, Any] = {
            "method": "none",
            "valid": False,
            "p_value": None,
            "diff_b_minus_a": None,
        }
        bayes_result: dict[str, Any] = {
            "method": "beta_binomial_quadrature",
            "valid": False,
            "prob_b_beats_a": None,
        }
    else:
        if min(trials_a, trials_b) < cfg.use_fisher_below_sample or min(succ_a, succ_b) < 5:
            stat_result = fishers_exact_test(succ_a, trials_a, succ_b, trials_b)
        else:
            stat_result = two_proportion_test(succ_a, trials_a, succ_b, trials_b)
        bayes_result = bayesian_ab_comparison(succ_a, trials_a, succ_b, trials_b)

    decision = decide_experiment_outcome(
        arm_a,
        arm_b,
        stat_result,
        policy=cfg,
        bayesian_result=bayes_result,
    )
    return {
        "comparison_id": comparison_id,
        "design_validation": design,
        "statistical_test": stat_result,
        "bayesian_comparison": bayes_result,
        "decision": decision,
    }
