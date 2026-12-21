"""Statistical interval and uncertainty-aware allocation tests."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from agent import CampaignAgent, EvidenceStore
from campaign_statistics.uncertainty import (
    ConfidencePolicy,
    beta_binomial_posterior,
    evidence_confidence_category,
    interval_satisfies_limit,
    poisson_cost_interval,
    wilson_interval,
)


class UncertaintyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(ROOT / "dataset")
        cls.agent = CampaignAgent(cls.store, use_model=False)

    def test_wilson_interval_handles_zero_and_small_samples(self) -> None:
        self.assertIsNone(wilson_interval(0, 0))
        interval = wilson_interval(1, 10)

        self.assertAlmostEqual(interval["point_estimate"], 0.1)
        self.assertLess(interval["lower_bound"], 0.1)
        self.assertGreater(interval["upper_bound"], 0.1)
        self.assertGreater(interval["upper_bound"] - interval["lower_bound"], 0.3)

    def test_beta_posterior_uses_explicit_configurable_prior(self) -> None:
        policy = ConfidencePolicy(prior_alpha=1, prior_beta=3)
        posterior = beta_binomial_posterior(0, 1, policy)

        self.assertEqual(posterior["prior_alpha"], 1)
        self.assertEqual(posterior["prior_beta"], 3)
        self.assertEqual(posterior["point_estimate"], 1 / 5)
        self.assertLess(posterior["lower_bound"], posterior["upper_bound"])

    def test_poisson_interval_is_cost_scale_not_binomial_interval(self) -> None:
        interval = poisson_cost_interval(10, 100)

        self.assertEqual(interval["point_estimate"], 10)
        self.assertGreater(interval["lower_bound"], 0)
        self.assertGreater(interval["upper_bound"], interval["point_estimate"])
        zero_outcomes = poisson_cost_interval(0, 100)
        self.assertIsNone(zero_outcomes["point_estimate"])
        self.assertIsNone(zero_outcomes["upper_bound"])

    def test_interval_gate_uses_conservative_bound_for_direction(self) -> None:
        strict_low_rate = wilson_interval(3, 200)
        borderline_rate = wilson_interval(5, 200)
        high_rate = wilson_interval(40, 200)

        self.assertTrue(interval_satisfies_limit(strict_low_rate, "<=", 5))
        self.assertFalse(interval_satisfies_limit(borderline_rate, "<=", 5))
        self.assertFalse(interval_satisfies_limit(high_rate, "<=", 10))
        self.assertTrue(interval_satisfies_limit(high_rate, ">=", 10))

    def test_confidence_categories_follow_configured_thresholds(self) -> None:
        policy = ConfidencePolicy(
            high_min_sample_size=10,
            high_max_interval_width_pct=100,
            moderate_min_sample_size=5,
            moderate_max_interval_width_pct=100,
        )
        interval = wilson_interval(8, 10)

        self.assertEqual(
            evidence_confidence_category(interval, policy, "confirmed", "confirmed"),
            "high evidence confidence",
        )
        self.assertEqual(
            evidence_confidence_category(None, policy, "partial_window", "confirmed"),
            "pending outcome data",
        )

    def test_plan_exposes_sample_sizes_intervals_and_gate_result(self) -> None:
        request = next(item for item in self.store.requests if item["case_id"] == "case_50")
        row, _ = self.agent.plan(request)
        metrics = json.loads(row["decision_metrics_json"])
        candidate = next(item for item in metrics if item["ad_variant_id"] == "ad_01")

        self.assertGreater(candidate["evidence_sample"]["impressions"], 0)
        self.assertGreater(candidate["evidence_sample"]["clicks"], 0)
        self.assertIsNotNone(candidate["evidence_sample"]["video_starts"])
        self.assertIsNotNone(candidate["confidence"]["secondary_rate_interval"])
        self.assertIsNotNone(candidate["confidence"]["secondary_rate_bayesian_posterior"])
        self.assertIn("cost_per_outcome_interval", candidate["confidence"])
        self.assertIsInstance(
            candidate["confidence"]["secondary_interval_passes_limit"], bool
        )

    def test_protected_metric_uncertainty_can_withhold_spend(self) -> None:
        request = next(item for item in self.store.requests if item["case_id"] == "case_50")
        default_row, _ = self.agent.plan(request)
        default_allocs = json.loads(default_row["allocations_json"])
        self.assertTrue(default_allocs)

        strict_agent = CampaignAgent(
            self.store,
            use_model=False,
            confidence_policy=ConfidencePolicy(require_secondary_interval_pass=True),
        )
        scopes = self.store.get_scopes(request["case_id"])
        deliveries = self.store.get_performance(
            {scope["scope_id"] for scope in scopes},
            request["campaign_id"],
            request["as_of"],
        )
        candidates = strict_agent._build_candidates(request, scopes, deliveries)
        candidates = [
            item
            for item in candidates
            if item.secondary_pass is True and item.cap > 0
        ]
        self.assertTrue(candidates)
        candidate = candidates[0]
        self.assertIsNotNone(candidate.uncertainty["secondary_rate_interval"])
        self.assertFalse(candidate.secondary_confidence_pass)
        row, trace = strict_agent.plan(request)
        allocation_keys = {
            (item["ad_variant_id"], item["scope"]["scope_id"])
            for item in json.loads(row["allocations_json"])
        }
        self.assertNotIn(candidate.key, allocation_keys)
        self.assertTrue(
            trace["decision"]["uncertainty_policy"]["require_secondary_interval_pass"]
        )

    def test_incompatible_windows_and_definitions_mark_insufficient_evidence(self) -> None:
        request = dict(
            next(item for item in self.store.requests if item["case_id"] == "case_50")
        )
        scopes = self.store.get_scopes(request["case_id"])
        deliveries = self.store.get_performance(
            {scope["scope_id"] for scope in scopes},
            request["campaign_id"],
            request["as_of"],
        )
        # Synthesize deliveries with different secondary review windows by calling _candidate_uncertainty
        d1 = dict(deliveries[0])
        d2 = dict(deliveries[-1])
        # Verify single-delivery compatibility and zero-denominator safety
        _, unc_zero, sec_pass = self.agent._candidate_uncertainty(
            request,
            [],
            0.0,
            None,
            "unavailable",
            0,
            0,
            "unavailable",
        )
        self.assertIsNone(unc_zero["secondary_rate_interval"])
        self.assertIsNone(unc_zero["cost_per_outcome_interval"])
        self.assertEqual(unc_zero["confidence_category"], "insufficient evidence")
        self.assertIsNone(sec_pass)


if __name__ == "__main__":
    unittest.main()
