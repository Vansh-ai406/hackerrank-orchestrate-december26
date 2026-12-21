"""Tests for constrained campaign budget optimization."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from optimization.budget_optimizer import (
    SpendSegment,
    estimate_segment_allocations,
    optimize_budget,
)


class BudgetOptimizerTests(unittest.TestCase):
    def test_respects_budget_candidate_and_scope_caps(self) -> None:
        segments = [
            SpendSegment(("ad_a", "scope_a"), "scope_a", 100, 0.2, None, "delivery_a"),
            SpendSegment(("ad_b", "scope_b"), "scope_b", 100, 0.1, None, "delivery_b"),
        ]

        result = optimize_budget(
            segments,
            budget_usd=120,
            candidate_caps={("ad_a", "scope_a"): 100, ("ad_b", "scope_b"): 100},
            scope_caps={"scope_a": 60, "scope_b": 100},
            objective="max_confirmed_outcomes",
        )

        self.assertEqual(result.status, "optimized")
        self.assertEqual(result.allocations, {("ad_a", "scope_a"): 60, ("ad_b", "scope_b"): 60})
        self.assertLessEqual(sum(result.allocations.values()), 120)
        self.assertLessEqual(result.allocations[("ad_a", "scope_a")], 60)

    def test_net_value_objective_leaves_negative_marginal_spend_unallocated(self) -> None:
        segments = [
            SpendSegment(("ad_low", "scope"), "scope", 100, 0.02, 20, "delivery_low"),
            SpendSegment(("ad_high", "scope"), "scope", 100, 0.1, 20, "delivery_high"),
        ]

        result = optimize_budget(
            segments,
            budget_usd=200,
            candidate_caps={("ad_low", "scope"): 100, ("ad_high", "scope"): 100},
            scope_caps={"scope": 200},
            objective="net_value",
        )

        self.assertEqual(result.allocations, {("ad_high", "scope"): 100})
        self.assertEqual(result.expected_net_value_usd, 100)

    def test_piecewise_response_beats_average_rate_ranking_baseline(self) -> None:
        ad_a = ("ad_a", "scope_a")
        ad_b = ("ad_b", "scope_b")
        segments = [
            SpendSegment(ad_a, "scope_a", 50, 0.2, None, "delivery_a_high"),
            SpendSegment(ad_a, "scope_a", 50, 0.05, None, "delivery_a_low"),
            SpendSegment(ad_b, "scope_b", 100, 0.12, None, "delivery_b"),
        ]

        result = optimize_budget(
            segments,
            budget_usd=100,
            candidate_caps={ad_a: 100, ad_b: 100},
            scope_caps={"scope_a": 100, "scope_b": 100},
            objective="cost_per_outcome",
        )
        ranked_baseline_estimate = 100 * ((50 * 0.2 + 50 * 0.05) / 100)

        self.assertEqual(result.allocations, {ad_a: 50, ad_b: 50})
        self.assertGreater(result.expected_outcomes, ranked_baseline_estimate)

    def test_empty_historical_support_is_explicit(self) -> None:
        result = optimize_budget(
            [],
            budget_usd=50,
            candidate_caps={},
            scope_caps={},
            objective="cost_per_outcome",
        )

        self.assertEqual(result.status, "no_supported_response")
        self.assertEqual(result.allocations, {})

    def test_baseline_estimate_uses_same_segments_and_flags_extrapolation(self) -> None:
        key = ("ad_a", "scope")
        segments = [
            SpendSegment(key, "scope", 50, 0.2, 10, "delivery_1"),
            SpendSegment(key, "scope", 50, 0.1, 10, "delivery_2"),
        ]

        supported = estimate_segment_allocations(segments, {key: 75})
        unsupported = estimate_segment_allocations(segments, {key: 101})

        self.assertEqual(supported["estimated_outcomes"], 12.5)
        self.assertTrue(supported["within_historical_spend_support"])
        self.assertFalse(unsupported["within_historical_spend_support"])


if __name__ == "__main__":
    unittest.main()
