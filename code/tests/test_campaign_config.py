"""Tests for structured campaign configuration and safe text normalization."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from agent import CampaignAgent, EvidenceStore
from extraction.campaign_parser import (
    AmbiguousConstraintError,
    normalize_metric_constraint,
    parse_campaign_config,
)
from models.campaign import CampaignConfig, MetricConstraint


class CampaignConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(ROOT / "dataset")
        cls.agent = CampaignAgent(cls.store, use_model=False)

    def test_equivalent_instruction_phrasings_normalize_to_same_constraint(self) -> None:
        constraints = [
            normalize_metric_constraint("Keep return rate below 8%.", "return_rate"),
            normalize_metric_constraint(
                "Return percentage must not exceed 8%.", "return_rate"
            ),
            normalize_metric_constraint(
                "Maximum acceptable return rate is 8%.", "return_rate"
            ),
        ]

        self.assertEqual(
            [(item.operator, item.threshold, item.unit) for item in constraints],
            [("<", 8.0, "percent"), ("<=", 8.0, "percent"), ("<=", 8.0, "percent")],
        )

    def test_ambiguous_or_unitless_instruction_requires_review(self) -> None:
        for phrase in (
            "Return rate is probably around 8.",
            "Return rate below 8% or at least 3%.",
            "Return rate below 8% and less than 10%.",
        ):
            with self.subTest(phrase=phrase):
                with self.assertRaises(AmbiguousConstraintError):
                    normalize_metric_constraint(phrase, "return_rate")

    def test_operator_symbol_and_nested_phrases_normalize(self) -> None:
        self.assertEqual(
            normalize_metric_constraint("Rate must be <= 8%.", "return_rate").operator,
            "<=",
        )
        self.assertEqual(
            normalize_metric_constraint("Rate must be at or below 8%.", "return_rate").operator,
            "<=",
        )

    def test_invalid_metric_constraint_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            MetricConstraint(name="return_rate", operator="!=", threshold=8)
        with self.assertRaises(ValidationError):
            MetricConstraint(name="return_rate", operator="<=", threshold=101, unit="percent")
        with self.assertRaises(ValidationError):
            MetricConstraint(name="return_rate", operator="<=", threshold=-1, unit="percent")

    def test_all_scored_requests_build_valid_configs_without_review_flags(self) -> None:
        self.assertEqual(len(self.store.requests), 500)
        for request in self.store.requests:
            config = parse_campaign_config(
                request,
                self.store.get_scopes(request["case_id"]),
                self.store.get_brief(request["campaign_id"]),
            )
            self.assertIsInstance(config, CampaignConfig)
            self.assertFalse(config.review_required, request["case_id"])
            self.assertEqual(config.case_id, request["case_id"])
            self.assertEqual(config.brief.campaign_id, request["campaign_id"])
            self.assertIsNotNone(config.secondary_constraint)

    def test_missing_structured_constraint_blocks_spend_and_preserves_budget(self) -> None:
        request = dict(self.store.requests[0])
        request["secondary_operator"] = ""
        row, trace = self.agent.plan(request)

        self.assertEqual(row["allocations_json"], "[]")
        self.assertEqual(row["unallocated_budget_usd"], request["budget_usd"] + ".00")
        self.assertEqual(trace["configuration"]["validation"], "review_required")
        self.assertTrue(trace["configuration"]["review_flags"])
        self.assertIn("configuration is reviewed", row["rationale"])
        self.assertIn("requires review", row["rationale"])

    def test_invalid_budget_and_unknown_objective_are_rejected(self) -> None:
        request = dict(self.store.requests[0])
        request["budget_usd"] = "-1"
        with self.assertRaises(ValidationError):
            parse_campaign_config(
                request,
                self.store.get_scopes(request["case_id"]),
                self.store.get_brief(request["campaign_id"]),
            )

        request = dict(self.store.requests[0])
        request["objective"] = "maximize_clicks"
        with self.assertRaises(ValidationError):
            parse_campaign_config(
                request,
                self.store.get_scopes(request["case_id"]),
                self.store.get_brief(request["campaign_id"]),
            )

    def test_mismatched_brief_campaign_is_flagged_for_review(self) -> None:
        request = dict(self.store.requests[0])
        other_campaign = next(
            campaign_id for campaign_id in self.store.briefs
            if campaign_id != request["campaign_id"]
        )
        config = parse_campaign_config(
            request,
            self.store.get_scopes(request["case_id"]),
            self.store.get_brief(other_campaign),
        )

        self.assertTrue(config.review_required)
        self.assertIn("does not match request campaign ID", " ".join(config.review_flags))

    def test_missing_structured_constraint_uses_only_unambiguous_text(self) -> None:
        request = dict(self.store.requests[0])
        request["secondary_operator"] = ""
        request["secondary_limit_pct"] = ""
        request["question"] = "The late gift fulfillment rate must not exceed 6%."
        config = parse_campaign_config(
            request,
            self.store.get_scopes(request["case_id"]),
            self.store.get_brief(request["campaign_id"]),
        )

        self.assertFalse(config.review_required)
        self.assertEqual(config.secondary_constraint.operator, "<=")
        self.assertEqual(config.secondary_constraint.threshold, 6)
        self.assertEqual(config.secondary_constraint.unit, "percent")

    def test_text_conflict_with_structured_constraint_requires_review(self) -> None:
        request = dict(self.store.requests[0])
        request["question"] = "Late gift fulfillment rate must not exceed 5%."
        config = parse_campaign_config(
            request,
            self.store.get_scopes(request["case_id"]),
            self.store.get_brief(request["campaign_id"]),
        )

        self.assertTrue(config.review_required)
        self.assertIn("conflicts", " ".join(config.review_flags))

    def test_performance_evidence_uses_stable_scope_order(self) -> None:
        request = next(item for item in self.store.requests if item["case_id"] == "case_50")
        scopes = self.store.get_scopes(request["case_id"])
        scope_ids = {scope["scope_id"] for scope in scopes}

        deliveries = self.store.get_performance(
            scope_ids, request["campaign_id"], request["as_of"]
        )

        self.assertEqual(
            [delivery["scope_id"] for delivery in deliveries],
            sorted(delivery["scope_id"] for delivery in deliveries),
        )

    def test_creative_evidence_reports_status_for_each_placement(self) -> None:
        request = next(item for item in self.store.requests if item["case_id"] == "case_50")

        row, trace = self.agent.plan(request)
        evidence = json.loads(row["evidence_refs_json"])
        ad_reference = next(item for item in evidence if item["source_id"] == "ad_05")

        self.assertIn("Chicago: Selected for rollout", ad_reference["detail"])
        self.assertIn(
            "New York City: Not eligible: secondary limit not confirmed or not met",
            ad_reference["detail"],
        )
        self.assertEqual(trace["decision"]["optimization"]["status"], "optimized")
        self.assertTrue(
            trace["decision"]["optimization"]["optimized_result"][
                "within_historical_spend_support"
            ]
        )


if __name__ == "__main__":
    unittest.main()
