"""Tests for Stage 5 A/B testing and experimentation engine."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from agent import CampaignAgent, EvidenceStore
from experiments import (
    ExperimentDecisionPolicy,
    bayesian_ab_comparison,
    decide_experiment_outcome,
    estimate_experiment_duration,
    fishers_exact_test,
    holm_bonferroni_adjust,
    required_sample_size_per_arm,
    two_proportion_test,
)


class ExperimentationEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(ROOT / "dataset")
        cls.agent = CampaignAgent(cls.store, use_model=False)

    def test_statistical_tests_and_multiple_comparisons(self) -> None:
        z_res = two_proportion_test(20, 500, 45, 500)
        self.assertTrue(z_res["valid"])
        self.assertLess(z_res["p_value"], 0.01)
        self.assertGreater(z_res["ci_lower"], 0)

        fisher_res = fishers_exact_test(1, 15, 8, 15)
        self.assertTrue(fisher_res["valid"])
        self.assertLess(fisher_res["p_value"], 0.02)

        bayes_res = bayesian_ab_comparison(10, 200, 30, 200)
        self.assertTrue(bayes_res["valid"])
        self.assertGreater(bayes_res["prob_b_beats_a"], 0.99)

        adjusted = holm_bonferroni_adjust([0.01, 0.04, 0.20])
        self.assertAlmostEqual(adjusted[0], 0.03)
        self.assertAlmostEqual(adjusted[1], 0.08)
        self.assertAlmostEqual(adjusted[2], 0.20)

    def test_sample_size_and_duration_estimator(self) -> None:
        sample = required_sample_size_per_arm(0.10, 0.03, alpha=0.05, power=0.80)
        self.assertGreater(sample["required_per_arm"], 500)
        self.assertEqual(sample["total_required"], sample["required_per_arm"] * 2)

        feasible = estimate_experiment_duration(
            sample["required_per_arm"], daily_traffic_per_arm=200, review_days=2, reporting_lag_days=3, max_available_days=30
        )
        self.assertTrue(feasible["feasible"])

        infeasible = estimate_experiment_duration(
            sample["required_per_arm"], daily_traffic_per_arm=20, review_days=2, reporting_lag_days=3, max_available_days=14
        )
        self.assertFalse(infeasible["feasible"])

        zero_traffic = estimate_experiment_duration(100, daily_traffic_per_arm=0)
        self.assertFalse(zero_traffic["feasible"])

    def test_decision_rules_cover_all_safety_and_sample_cases(self) -> None:
        policy = ExperimentDecisionPolicy(alpha=0.05, min_sample_per_arm=30)

        stop = decide_experiment_outcome(
            {"arm_id": "arm_01", "trials": 100, "outcome_status": "confirmed", "secondary_pass": True},
            {"arm_id": "arm_02", "trials": 100, "outcome_status": "confirmed", "secondary_pass": False},
            {"p_value": 0.001, "diff_b_minus_a": 0.1},
            policy=policy,
        )
        self.assertEqual(stop["verdict"], "Stop because of a protected-metric risk")

        pending = decide_experiment_outcome(
            {"arm_id": "arm_01", "trials": 100, "outcome_status": "pending", "secondary_pass": True},
            {"arm_id": "arm_02", "trials": 100, "outcome_status": "confirmed", "secondary_pass": True},
            {"p_value": 0.001, "diff_b_minus_a": 0.1},
            policy=policy,
        )
        self.assertEqual(pending["verdict"], "Continue collecting evidence")

        small = decide_experiment_outcome(
            {"arm_id": "arm_01", "trials": 10, "outcome_status": "confirmed", "secondary_pass": True},
            {"arm_id": "arm_02", "trials": 10, "outcome_status": "confirmed", "secondary_pass": True},
            {"p_value": 0.01, "diff_b_minus_a": 0.2},
            policy=policy,
        )
        self.assertEqual(small["verdict"], "Inconclusive due to insufficient sample")

        adopt_b = decide_experiment_outcome(
            {"arm_id": "arm_01", "trials": 200, "outcome_status": "confirmed", "secondary_pass": True},
            {"arm_id": "arm_02", "trials": 200, "outcome_status": "confirmed", "secondary_pass": True},
            {"p_value": 0.005, "diff_b_minus_a": 0.1},
            policy=policy,
        )
        self.assertEqual(adopt_b["verdict"], "Adopt variant B")

        no_diff = decide_experiment_outcome(
            {"arm_id": "arm_01", "trials": 200, "outcome_status": "confirmed", "secondary_pass": True},
            {"arm_id": "arm_02", "trials": 200, "outcome_status": "confirmed", "secondary_pass": True},
            {"p_value": 0.65, "diff_b_minus_a": 0.01},
            policy=policy,
        )
        self.assertEqual(no_diff["verdict"], "No reliable difference")

    def test_completed_comparisons_flag_multifactor_designs_and_respect_cutoff(self) -> None:
        # Find a request that triggers an analyzed ab-test with multi-factor change (e.g. ab-test_393 or ab-test_32)
        multi_found = False
        analyzed_found = False
        for request in self.store.requests:
            scopes = self.store.get_scopes(request["case_id"])
            deliveries = self.store.get_performance(
                {s["scope_id"] for s in scopes}, request["campaign_id"], request["as_of"]
            )
            candidates = self.agent._build_candidates(request, scopes, deliveries)
            completed = self.agent._completed_comparisons(request, candidates)
            for comp in completed:
                analyzed_found = True
                self.assertIn("design_validation", comp)
                self.assertIn("experiment_decision", comp)
                self.assertEqual(comp["cutoff_as_of"], request["as_of"])
                if not comp["design_validation"]["design_isolated"]:
                    multi_found = True
                    self.assertEqual(
                        comp["design_validation"]["attribution_scope"],
                        "complete_variants_only",
                    )
            if analyzed_found and multi_found:
                break
        self.assertTrue(analyzed_found)
        self.assertTrue(multi_found)


if __name__ == "__main__":
    unittest.main()
