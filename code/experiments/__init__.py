"""Advanced A/B testing and experimentation engine."""

from experiments.duration_estimator import estimate_experiment_duration
from experiments.experiment_analyzer import analyze_completed_experiment
from experiments.experiment_decision import (
    ExperimentDecisionPolicy,
    decide_experiment_outcome,
)
from experiments.sample_size_calculator import required_sample_size_per_arm
from experiments.statistical_tests import (
    bayesian_ab_comparison,
    fishers_exact_test,
    holm_bonferroni_adjust,
    two_proportion_test,
)

__all__ = [
    "ExperimentDecisionPolicy",
    "analyze_completed_experiment",
    "bayesian_ab_comparison",
    "decide_experiment_outcome",
    "estimate_experiment_duration",
    "fishers_exact_test",
    "holm_bonferroni_adjust",
    "required_sample_size_per_arm",
    "two_proportion_test",
]
