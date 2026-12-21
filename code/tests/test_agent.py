"""Focused tests for campaign-evidence interpretation."""

from __future__ import annotations

import json
import math
import unittest
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from agent import (
    CampaignAgent,
    EvidenceStore,
    _copy_matches_language,
    _required_copy_language,
    _required_image_tone,
)


class EvidenceInterpretationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(ROOT / "dataset")
        cls.agent = CampaignAgent(cls.store, use_model=False)

    def test_extracts_each_signed_contribution_from_request_text(self) -> None:
        request = {
            "question": (
                "The signed contribution terms are $22 per qualifying unit for ad_09 "
                "and $25 for ad_11."
            ),
            "outcome_value_usd": "",
            "incentive_cost_usd": "",
        }

        self.assertEqual(self.agent._unit_values(request), {"ad_09": 22.0, "ad_11": 25.0})

    def test_reads_every_asset_in_a_multimage_creative(self) -> None:
        ad = next(
            creative
            for creative in self.store.tables["ads"]
            if len(creative.get("media_path", "").splitlines()) > 1
        )
        details = self.store.inspect_media(ad["media_path"])

        self.assertEqual(details["format"], "collection")
        self.assertEqual(len(details["assets"]), len(ad["media_path"].splitlines()))
        self.assertTrue(all(asset["bytes_read"] > 0 for asset in details["assets"]))
        self.assertTrue(all(asset.get("width_px") and asset.get("height_px") for asset in details["assets"]))

    def test_signed_crop_requirements_appear_in_the_creative_plan(self) -> None:
        target = None
        for request in self.store.requests:
            scope_ids = {scope["scope_id"] for scope in self.store.get_scopes(request["case_id"])}
            for scope_id in scope_ids:
                scope = next(
                    scope for scope in self.store.get_scopes(request["case_id"])
                    if scope["scope_id"] == scope_id
                )
                if scope.get("eligible") != 1:
                    continue
                for limit in self.store.limits_by_scope.get(scope_id, []):
                    if (
                        limit.get("reported_on", "") <= request["as_of"]
                        and limit.get("effective_on", "") <= request["as_of"]
                        and re.search(r"\btop\s+\d+(?:\.\d+)?%\s+of its height\b", limit.get("reason") or "", re.I)
                    ):
                        target = (request, limit)
                        break
                if target:
                    break
            if target:
                break

        self.assertIsNotNone(target, "Expected at least one current signed crop clearance in the input set.")
        request, limit = target
        row, _ = self.agent.plan(request)
        recommendations = json.loads(row["creative_recommendations_json"])
        recommendation = next(
            (item for item in recommendations if item.get("source_id") == limit["limit_id"]),
            None,
        )

        self.assertIsNotNone(recommendation)
        self.assertRegex(recommendation["proposed_change"], r"\btop\s+\d+(?:\.\d+)?%")

    def test_allocations_obey_current_destination_approvals(self) -> None:
        checked = False
        for request in self.store.requests:
            scopes = self.store.get_scopes(request["case_id"])
            scope_by_id = {scope["scope_id"]: scope for scope in scopes}
            has_cta_approval = any(
                limit.get("reported_on", "") <= request["as_of"]
                and limit.get("effective_on", "") <= request["as_of"]
                and re.search(r"\bdestination requires\s+([^.;]+)", limit.get("reason") or "", re.I)
                for scope_id in scope_by_id
                for limit in self.store.limits_by_scope.get(scope_id, [])
            )
            if not has_cta_approval:
                continue
            checked = True
            row, _ = self.agent.plan(request)
            for allocation in json.loads(row["allocations_json"]):
                ad = self.store.ads_by_id[allocation["ad_variant_id"]]
                scope_id = allocation["scope"]["scope_id"]
                applicable = [
                    limit for limit in self.store.limits_by_scope.get(scope_id, [])
                    if limit.get("ad_id") == ad["ad_id"]
                    and limit.get("reported_on", "") <= request["as_of"]
                    and limit.get("effective_on", "") <= request["as_of"]
                ]
                if not applicable:
                    continue
                latest = max(
                    applicable,
                    key=lambda limit: (limit.get("effective_on", ""), limit.get("limit_id", "")),
                )
                destination = re.search(
                    r"\bdestination requires\s+([^.;]+)", latest.get("reason") or "", re.I
                )
                if destination:
                    self.assertEqual(
                        ad.get("cta", "").strip().casefold(),
                        destination.group(1).strip().casefold(),
                    )
            break
        self.assertTrue(checked, "Expected at least one current destination approval in the input set.")

    def test_full_budget_alternatives_use_projected_whole_outcomes(self) -> None:
        request = next(
            item for item in self.store.requests
            if item["objective"] == "net_value"
            and self.agent._is_full_budget_alternative(item)
        )
        row, _ = self.agent.plan(request)
        allocations = json.loads(row["allocations_json"])
        self.assertLessEqual(len(allocations), 1)

        for metric in json.loads(row["decision_metrics_json"]):
            primary = metric["primary"]
            if primary["status"] != "projected":
                continue
            expected_outcomes = math.floor(
                primary["reservation_usd"]
                * metric["qualifying_outcomes"]
                / metric["spend_usd"]
                + 1e-9
            )
            self.assertEqual(primary["projected_qualifying_outcomes"], expected_outcomes)
            self.assertAlmostEqual(
                primary["value"],
                expected_outcomes * primary["unit_contribution_after_incentive"]
                - primary["reservation_usd"],
            )

    def test_test_slot_selection_uses_audience_and_full_delivery_timeline(self) -> None:
        request = next(
            item
            for item in self.store.requests
            if any(
                "17 approved unique users per arm" in (limit.get("reason") or "")
                and limit.get("reported_on", "") <= item["as_of"]
                and limit.get("effective_on", "") <= item["as_of"]
                for scope in self.store.get_scopes(item["case_id"])
                for limit in self.store.limits_by_scope.get(scope["scope_id"], [])
            )
        )
        row, _ = self.agent.plan(request)
        comparison = next(
            item for item in json.loads(row["comparisons_json"])
            if item.get("status") == "proposed"
        )
        options = comparison["test_options"]
        feasible = [option for option in options if option["feasible"]]
        selected = [option for option in options if option.get("selected")]

        self.assertEqual(len(feasible), 1)
        self.assertEqual(selected, feasible)
        self.assertEqual(
            selected[0]["minimum_users_per_arm"],
            max(option["minimum_users_per_arm"] for option in feasible),
        )
        for option in options:
            if option["delivery_days"] is not None:
                from datetime import date, timedelta

                expected_date = date.fromisoformat(option["start_date"]) + timedelta(
                    days=option["delivery_days"] + option["review_days"]
                )
                self.assertEqual(option["estimated_result_date"], expected_date.isoformat())
        self.assertIn("2026-02-26", {option["estimated_result_date"] for option in options})
        self.assertIn("2026-02-25", {option["estimated_result_date"] for option in options})

    def test_infeasible_roster_does_not_select_an_accelerated_slot(self) -> None:
        request = next(
            item
            for item in self.store.requests
            if any(
                "13 approved unique users per arm" in (limit.get("reason") or "")
                and limit.get("reported_on", "") <= item["as_of"]
                and limit.get("effective_on", "") <= item["as_of"]
                for scope in self.store.get_scopes(item["case_id"])
                for limit in self.store.limits_by_scope.get(scope["scope_id"], [])
            )
        )
        row, _ = self.agent.plan(request)
        comparison = next(
            item for item in json.loads(row["comparisons_json"])
            if item.get("status") == "proposed"
        )

        self.assertFalse(any(option.get("selected") for option in comparison["test_options"]))
        self.assertTrue(
            any(
                option["minimum_users_per_arm"] > option["available_users_per_arm"]
                for option in comparison["test_options"]
            )
        )

    def test_test_slot_includes_setup_delivery_review_and_conflicting_deadlines(self) -> None:
        request = next(
            item
            for item in self.store.requests
            if any(
                "media floor is $" in (limit.get("reason") or "")
                and limit.get("reported_on", "") <= item["as_of"]
                and limit.get("effective_on", "") <= item["as_of"]
                for scope in self.store.get_scopes(item["case_id"])
                for limit in self.store.limits_by_scope.get(scope["scope_id"], [])
            )
        )
        row, _ = self.agent.plan(request)
        comparison = next(
            item for item in json.loads(row["comparisons_json"])
            if item.get("status") == "proposed"
        )
        option = comparison["test_options"][0]

        self.assertEqual(option["estimated_cost_usd"], 50.0)
        self.assertEqual(option["delivery_days"], 1)
        self.assertEqual(option["review_days"], 2)
        self.assertFalse(option["fits_deadline"])
        self.assertFalse(option["selected"])
        self.assertIn("deadline_conflict", comparison)

    def test_signed_visual_language_and_video_handoffs_gate_allocations(self) -> None:
        checked_visual = checked_language = checked_video = 0
        for request in self.store.requests:
            scopes = self.store.get_scopes(request["case_id"])
            latest_limits = {}
            for scope in scopes:
                for limit in self.store.limits_by_scope.get(scope["scope_id"], []):
                    if (
                        limit.get("reported_on", "") <= request["as_of"]
                        and limit.get("effective_on", "") <= request["as_of"]
                    ):
                        key = (scope["scope_id"], limit.get("ad_id"))
                        previous = latest_limits.get(key)
                        if previous is None or (
                            limit.get("effective_on", ""), limit.get("limit_id", "")
                        ) > (
                            previous.get("effective_on", ""), previous.get("limit_id", "")
                        ):
                            latest_limits[key] = limit

            if not any(
                _required_image_tone(limit.get("reason") or "")
                or _required_copy_language(limit.get("reason") or "")
                or "apply the limit to the footage that actually played"
                in (limit.get("reason") or "").casefold()
                for limit in latest_limits.values()
            ):
                continue
            row, _ = self.agent.plan(request)
            allocations = json.loads(row["allocations_json"])
            for allocation in allocations:
                ad_id = allocation["ad_variant_id"]
                scope_id = allocation["scope"]["scope_id"]
                limit = latest_limits.get((scope_id, ad_id))
                reason = (limit or {}).get("reason") or ""
                required_tone = _required_image_tone(reason)
                required_language = _required_copy_language(reason)
                ad = self.store.ads_by_id[ad_id]
                if required_tone:
                    media = self.store.inspect_media(ad.get("media_path"))
                    images = [
                        asset for asset in (media or {}).get("assets", [])
                        if asset.get("format") in {"jpg", "jpeg", "png"}
                    ]
                    self.assertTrue(images)
                    self.assertTrue(
                        all(
                            (asset.get("appearance") or {}).get("tone") == required_tone
                            for asset in images
                        )
                    )
                    checked_visual += 1
                if required_language:
                    self.assertTrue(
                        _copy_matches_language(ad.get("ad_copy"), required_language)
                    )
                    checked_language += 1
                self.assertFalse(
                    "apply the limit to the footage that actually played" in reason.casefold()
                )

            for (scope_id, ad_id), limit in latest_limits.items():
                if "apply the limit to the footage that actually played" in (
                    limit.get("reason") or ""
                ).casefold():
                    self.assertFalse(
                        any(
                            item["ad_variant_id"] == ad_id
                            and item["scope"]["scope_id"] == scope_id
                            for item in allocations
                        )
                    )
                    checked_video += 1

        self.assertGreater(checked_visual, 0)
        self.assertGreater(checked_language, 0)
        self.assertGreater(checked_video, 0)


if __name__ == "__main__":
    unittest.main()
