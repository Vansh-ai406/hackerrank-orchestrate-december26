"""Full-run evaluator for generated campaign plans."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))

from agent import (  # noqa: E402
    CampaignAgent,
    EvidenceStore,
    OUTPUT_COLUMNS,
    _copy_matches_language,
    _required_copy_language,
    _required_image_tone,
)


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return list(reader.fieldnames or []), list(reader)


def _read_json_array(value: str, column: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as error:
        return [], f"{column} is invalid JSON ({error})"
    if not isinstance(parsed, list):
        return [], f"{column} is not a JSON array"
    if any(not isinstance(item, dict) for item in parsed):
        return [], f"{column} contains a non-object array entry"
    return parsed, None


def _within(value: float, limit: float) -> bool:
    return value <= limit + 0.0100001


def _close_number(actual: Any, expected: float, tolerance: float = 0.011) -> bool:
    try:
        return math.isclose(float(actual), expected, rel_tol=0.0001, abs_tol=tolerance)
    except (TypeError, ValueError):
        return False


def _load_trace(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    traces = {}
    with path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            item = json.loads(line)
            if item.get("case_id") in traces:
                raise ValueError(f"Duplicate trace case_id {item['case_id']} at line {line_number}")
            traces[item["case_id"]] = item
    return traces


def _source_inventory(store: EvidenceStore) -> dict[str, dict[str, Any]]:
    inventory: dict[str, dict[str, Any]] = {}
    inventory.update({row["case_id"]: {"kind": "case", **row} for row in store.requests})
    for campaign_id, brief in store.briefs.items():
        inventory[campaign_id] = {"kind": "brief", "campaign_id": campaign_id, **brief}
    for table, field, kind in (
        ("case_scopes", "scope_id", "scope"),
        ("ads", "ad_id", "ad"),
        ("delivery_report", "delivery_id", "delivery"),
        ("outcome_reports", "report_id", "outcome"),
        ("secondary_reports", "report_id", "secondary"),
        ("ad_limits", "limit_id", "limit"),
        ("ab_tests", "comparison_id", "comparison"),
        ("video_segment_metrics", "segment_report_id", "segment"),
    ):
        for row in store.tables[table]:
            inventory[row[field]] = {"kind": kind, **row}
    return inventory


def _has_matching_cta_approval(
    store: EvidenceStore,
    request: dict[str, str],
    metric: dict[str, Any],
    ad: dict[str, Any],
) -> bool:
    scope_id = (metric.get("scope") or {}).get("scope_id")
    applicable = [
        limit for limit in store.limits_by_scope.get(scope_id, [])
        if limit.get("ad_id") == ad["ad_id"]
        and limit.get("reported_on", "") <= request["as_of"]
        and limit.get("effective_on", "") <= request["as_of"]
    ]
    latest = max(
        applicable,
        key=lambda limit: (limit.get("effective_on", ""), limit.get("limit_id", "")),
        default=None,
    )
    if not latest:
        return True
    destination = re.search(
        r"\bdestination requires\s+([^.;]+)", latest.get("reason") or "", re.I
    )
    return (
        not destination
        or (ad.get("cta") or "").strip().casefold()
        == destination.group(1).strip().casefold()
    )


def _evaluate_case(
    request: dict[str, str],
    row: dict[str, str] | None,
    trace: dict[str, Any] | None,
    store: EvidenceStore,
    inventory: dict[str, dict[str, Any]],
) -> tuple[list[str], dict[str, Any]]:
    issues: list[str] = []
    checked: Counter[str] = Counter()
    if row is None:
        return ["missing output row"], checked

    arrays: dict[str, list[dict[str, Any]]] = {}
    for column in (
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    ):
        arrays[column], error = _read_json_array(row.get(column, ""), column)
        if error:
            issues.append(error)
    allocations = arrays["allocations_json"]
    metrics = arrays["decision_metrics_json"]
    comparisons = arrays["comparisons_json"]
    references = arrays["evidence_refs_json"]
    try:
        budget = float(request["budget_usd"])
        unallocated = float(row["unallocated_budget_usd"])
        allocated = sum(float(item["allocation_usd"]) for item in allocations)
    except (KeyError, TypeError, ValueError):
        issues.append("budget fields are missing or non-numeric")
        budget, unallocated, allocated = 0.0, 0.0, 0.0
    if not math.isclose(allocated + unallocated, budget, abs_tol=0.011):
        issues.append(f"budget does not reconcile (${allocated:.2f} + ${unallocated:.2f} != ${budget:.2f})")
    if allocated < -0.001 or unallocated < -0.001:
        issues.append("negative allocation or unallocated budget")
    checked["budget"] += 1

    case_scopes = {s["scope_id"]: s for s in store.get_scopes(request["case_id"])}
    candidate_metrics = {
        (item.get("ad_variant_id"), (item.get("scope") or {}).get("scope_id")): item
        for item in metrics
    }
    scoped_deliveries = store.get_performance(set(case_scopes), request["campaign_id"], request["as_of"])
    deliveries_by_candidate: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for delivery in scoped_deliveries:
        if case_scopes.get(delivery["scope_id"], {}).get("eligible") == 1:
            deliveries_by_candidate[(delivery["ad_id"], delivery["scope_id"])].append(delivery)

    def latest_report(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        return max(rows, key=lambda source: (source.get("reported_on") or "", source.get("report_id") or "")) if rows else None

    def metric_totals(deliveries: list[dict[str, Any]], source_kind: str) -> tuple[bool, int, int, bool]:
        total_first = total_second = 0
        available = bool(deliveries)
        settled = bool(deliveries)
        for delivery in deliveries:
            report_rows = (
                store.outcomes_by_delivery.get(delivery["delivery_id"], [])
                if source_kind == "outcome"
                else store.secondaries_by_delivery.get(delivery["delivery_id"], [])
            )
            target_key = "event" if source_kind == "outcome" else "metric"
            target_value = request["success_event"] if source_kind == "outcome" else request["secondary_metric"]
            relevant = [
                report for report in report_rows
                if report.get(target_key) == target_value
                and report.get("reported_on", "") <= request["as_of"]
            ]
            report = latest_report(relevant)
            if not report:
                available = False
                settled = False
                continue
            if report.get("settles_on") and report["settles_on"] > request["as_of"]:
                settled = False
                continue
            if source_kind == "outcome":
                total_first += int(report.get("count") or 0)
            else:
                denominator = int(report.get("denominator") or 0)
                if denominator <= 0:
                    available = False
                    settled = False
                    continue
                total_first += int(report.get("numerator") or 0)
                total_second += denominator
        return available, total_first, total_second, settled

    for metric in metrics:
        key = (metric.get("ad_variant_id"), (metric.get("scope") or {}).get("scope_id"))
        deliveries = deliveries_by_candidate.get(key, [])
        if not deliveries:
            issues.append(f"decision metric has no matching eligible campaign deliveries: {key[0]}/{key[1]}")
            continue
        actual_spend = sum(float(delivery.get("spend_usd") or 0) for delivery in deliveries)
        if "spend_usd" not in metric or not _close_number(metric.get("spend_usd"), actual_spend):
            issues.append(f"historical spend does not match delivery records for {key[0]}/{key[1]}")

        outcome_available, outcomes, _, outcomes_settled = metric_totals(deliveries, "outcome")
        primary = metric.get("primary") or {}
        if outcome_available and outcomes_settled:
            if metric.get("qualifying_outcomes") != outcomes:
                issues.append(f"qualifying outcome count does not match settled reports for {key[0]}/{key[1]}")
            if request["objective"] == "cost_per_outcome":
                expected_value = actual_spend / outcomes if outcomes > 0 else None
                if expected_value is not None and not _close_number(primary.get("value"), expected_value):
                    issues.append(f"cost per outcome is not reproducible from spend/count for {key[0]}/{key[1]}")
        if request["objective"] == "max_confirmed_outcomes" and primary.get("value") is not None:
            if outcome_available and outcomes_settled and not _close_number(primary["value"], outcomes, 0.001):
                issues.append(f"max-confirmed-outcomes value does not match settled reports for {key[0]}/{key[1]}")
        is_full_budget_projection = (
            request["objective"] == "net_value"
            and re.search(r"\bfull[- ]budget alternatives\b", request["question"], re.I)
            and re.search(r"\bproject whole qualifying outcomes\b", request["question"], re.I)
        )
        if is_full_budget_projection and primary.get("status") == "projected":
            reservation = float(primary.get("reservation_usd") or 0)
            projected_outcomes = (
                math.floor(reservation * outcomes / actual_spend + 1e-9)
                if actual_spend and outcome_available and outcomes_settled
                else None
            )
            latest_limits = [
                limit for limit in store.limits_by_scope.get(key[1], [])
                if limit.get("ad_id") == key[0]
                and limit.get("reported_on", "") <= request["as_of"]
                and limit.get("effective_on", "") <= request["as_of"]
            ]
            latest_limit = max(
                latest_limits,
                key=lambda limit: (limit.get("effective_on", ""), limit.get("limit_id", "")),
                default=None,
            )
            terms = re.search(
                r"\bcontribution\s+is\s+\$\s*([\d,]+(?:\.\d+)?)\s+per\s+qualifying\s+(?:order|unit|outcome)\b",
                (latest_limit or {}).get("reason") or "",
                re.I,
            )
            if projected_outcomes is None or not terms:
                issues.append(f"projected net value lacks reproducible historical inputs for {key[0]}/{key[1]}")
            else:
                gross = float(terms.group(1).replace(",", ""))
                incentive = float(request.get("incentive_cost_usd") or 0)
                unit_contribution = gross - incentive
                expected_net = projected_outcomes * unit_contribution - reservation
                expected_historical_net = outcomes * unit_contribution - actual_spend
                raw_scope_cap = case_scopes[key[1]].get("max_spend_usd")
                scope_cap = float(raw_scope_cap) if raw_scope_cap is not None else budget
                signed_cap = (
                    float(latest_limit["max_spend_usd"])
                    if latest_limit and latest_limit.get("max_spend_usd") is not None
                    else budget
                )
                expected_reservation = min(budget, scope_cap, signed_cap)
                if primary.get("projected_qualifying_outcomes") != projected_outcomes:
                    issues.append(f"projected outcome count does not follow booking price and historical rate for {key[0]}/{key[1]}")
                if not _close_number(primary.get("value"), expected_net):
                    issues.append(f"projected net value does not follow signed economics for {key[0]}/{key[1]}")
                if not _close_number(
                    primary.get("unit_contribution_after_incentive"), unit_contribution
                ):
                    issues.append(f"per-order contribution does not reconcile to finance terms for {key[0]}/{key[1]}")
                if not _close_number(primary.get("historical_net_value"), expected_historical_net):
                    issues.append(f"historical net value does not reconcile for {key[0]}/{key[1]}")
                if not _close_number(reservation, expected_reservation):
                    issues.append(f"reservation amount does not match the applicable signed cap for {key[0]}/{key[1]}")

        secondary = metric.get("secondary") or {}
        secondary_available, secondary_numerator, secondary_denominator, secondary_settled = metric_totals(deliveries, "secondary")
        if secondary_available and secondary_settled:
            expected_rate = secondary_numerator / secondary_denominator * 100
            if not _close_number(secondary.get("value"), expected_rate):
                issues.append(f"secondary rate does not match underlying counts for {key[0]}/{key[1]}")
            if secondary.get("numerator") != secondary_numerator or secondary.get("denominator") != secondary_denominator:
                issues.append(f"secondary numerator/denominator do not match reports for {key[0]}/{key[1]}")
            limit = float(request["secondary_limit_pct"])
            expected_pass = expected_rate <= limit if request["secondary_operator"] == "<=" else expected_rate >= limit
            if secondary.get("meets_limit") is not expected_pass:
                issues.append(f"secondary limit verdict is incorrect for {key[0]}/{key[1]}")
        checked["metric_calculation"] += 1
    aggregate_by_scope: Counter[str] = Counter()
    for allocation in allocations:
        ad_id = allocation.get("ad_variant_id")
        scope_id = (allocation.get("scope") or {}).get("scope_id")
        amount = float(allocation.get("allocation_usd", 0))
        scope = case_scopes.get(scope_id)
        ad = store.ads_by_id.get(ad_id)
        if not ad or ad.get("campaign_id") != request["campaign_id"]:
            issues.append(f"allocation references non-campaign ad {ad_id}")
        if not scope or scope.get("eligible") != 1:
            issues.append(f"allocation uses unknown or ineligible scope {scope_id}")
        if amount <= 0:
            issues.append(f"allocation for {ad_id}/{scope_id} is not positive")
        if scope:
            aggregate_by_scope[scope_id] += amount
            if scope.get("max_spend_usd") is not None and not _within(
                aggregate_by_scope[scope_id], float(scope["max_spend_usd"])
            ):
                issues.append(f"scope spend cap exceeded for {scope_id}")
            applicable_limits = [
                limit
                for limit in store.limits_by_scope.get(scope_id, [])
                if limit.get("ad_id") == ad_id
                and limit.get("reported_on", "") <= request["as_of"]
                and limit.get("effective_on", "") <= request["as_of"]
            ]
            if applicable_limits:
                latest_limit = max(
                    applicable_limits,
                    key=lambda limit: (limit.get("effective_on", ""), limit.get("limit_id", "")),
                )
                if latest_limit.get("max_spend_usd") is not None and not _within(
                    amount, float(latest_limit["max_spend_usd"])
                ):
                    issues.append(f"ad-specific spend cap exceeded for {ad_id}/{scope_id}")
                destination = re.search(
                    r"\bdestination requires\s+([^.;]+)",
                    latest_limit.get("reason") or "",
                    re.I,
                )
                if destination and (
                    not ad
                    or (ad.get("cta") or "").strip().casefold()
                    != destination.group(1).strip().casefold()
                ):
                    issues.append(f"allocation violates signed CTA approval for {ad_id}/{scope_id}")
                reason = latest_limit.get("reason") or ""
                required_tone = _required_image_tone(reason)
                if required_tone and ad:
                    media = store.inspect_media(ad.get("media_path"))
                    image_assets = [
                        asset for asset in (media or {}).get("assets", [])
                        if asset.get("format") in {"jpg", "jpeg", "png"}
                    ]
                    if not image_assets or any(
                        (asset.get("appearance") or {}).get("tone") != required_tone
                        for asset in image_assets
                    ):
                        issues.append(
                            f"allocation violates signed image-tone approval for {ad_id}/{scope_id}"
                        )
                    if re.search(r"\bcontrasting\b", reason, re.I) and any(
                        float((asset.get("appearance") or {}).get("dark_share") or 0) < 0.05
                        or float((asset.get("appearance") or {}).get("light_share") or 0) < 0.6
                        for asset in image_assets
                    ):
                        issues.append(
                            f"allocation lacks the signed image contrast signal for {ad_id}/{scope_id}"
                        )
                required_language = _required_copy_language(reason)
                if required_language and ad and not _copy_matches_language(
                    ad.get("ad_copy"), required_language
                ):
                    issues.append(
                        f"allocation violates signed body-copy language for {ad_id}/{scope_id}"
                    )
                if "apply the limit to the footage that actually played" in reason.casefold():
                    issues.append(
                        f"allocation has unverified signed video-scene clearance for {ad_id}/{scope_id}"
                    )
        metric = candidate_metrics.get((ad_id, scope_id))
        if not metric:
            issues.append(f"allocation {ad_id}/{scope_id} lacks decision metrics")
        else:
            secondary = metric.get("secondary") or {}
            if secondary.get("status") != "confirmed" or secondary.get("meets_limit") is not True:
                issues.append(f"allocation {ad_id}/{scope_id} is not supported by a confirmed passing secondary metric")
        checked["allocation"] += 1

    if (
        request["objective"] == "net_value"
        and re.search(r"\bfull[- ]budget alternatives\b", request["question"], re.I)
        and re.search(r"\bproject whole qualifying outcomes\b", request["question"], re.I)
    ):
        if len(allocations) > 1:
            issues.append("full-budget alternatives must fund at most one option")
        profitable = [
            metric for metric in metrics
            if (metric.get("secondary") or {}).get("meets_limit") is True
            and (metric.get("primary") or {}).get("status") == "projected"
            and float((metric.get("primary") or {}).get("value") or 0) > 0
            and metric.get("ad_variant_id") in store.ads_by_id
            and _has_matching_cta_approval(
                store,
                request,
                metric,
                store.ads_by_id[metric["ad_variant_id"]],
            )
        ]
        if profitable and not allocations:
            issues.append("a positive net-value alternative passed the limit but was left unallocated")
        if allocations and profitable:
            chosen = allocations[0]
            chosen_metric = candidate_metrics.get(
                (chosen.get("ad_variant_id"), (chosen.get("scope") or {}).get("scope_id"))
            )
            best_value = max(float((metric.get("primary") or {}).get("value") or 0) for metric in profitable)
            if not chosen_metric or not _close_number(
                (chosen_metric.get("primary") or {}).get("value"), best_value
            ):
                issues.append("full-budget booking is not the highest positive projected net-value option")
            elif not _close_number(
                chosen.get("allocation_usd"),
                (chosen_metric.get("primary") or {}).get("reservation_usd", 0),
            ):
                issues.append("full-budget allocation does not equal its signed reservation amount")

    refs_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for reference in references:
        source_id = reference.get("source_id")
        if source_id:
            refs_by_id[source_id].append(reference)
        if source_id not in inventory and not (
            isinstance(source_id, str) and source_id.endswith(":media")
            and source_id[:-6] in store.ads_by_id
        ):
            issues.append(f"unknown evidence source {source_id}")
            continue
        source = inventory.get(source_id)
        if not source:
            continue
        kind = source["kind"]
        cutoff = request["as_of"]
        if kind == "delivery":
            if source.get("delivery_date", "") > cutoff:
                issues.append(f"future delivery cited: {source_id}")
            scope = next(
                (s for s in store.tables["case_scopes"] if s["scope_id"] == source.get("scope_id")),
                None,
            )
            ad = store.ads_by_id.get(source.get("ad_id"))
            if not scope or scope.get("case_id") != request["case_id"]:
                issues.append(f"delivery from another case cited: {source_id}")
            if not ad or ad.get("campaign_id") != request["campaign_id"]:
                issues.append(f"non-client delivery cited as client performance: {source_id}")
        elif kind in {"outcome", "secondary", "limit"}:
            if source.get("reported_on", "") > cutoff:
                issues.append(f"future report cited: {source_id}")
        elif kind == "comparison":
            if source.get("reported_on", "") > cutoff:
                issues.append(f"future comparison assignment cited: {source_id}")
        elif kind == "segment":
            if source.get("reported_on", "") > cutoff:
                issues.append(f"future video segment cited: {source_id}")
        elif kind == "scope" and source.get("case_id") != request["case_id"]:
            issues.append(f"scope from another case cited: {source_id}")
        elif kind == "ad" and source.get("campaign_id") != request["campaign_id"]:
            issues.append(f"peer creative used as client evidence: {source_id}")
        checked["evidence_reference"] += 1
    if references and request["case_id"] not in refs_by_id:
        issues.append("request brief/cutoff is not cited")
    if not references:
        issues.append("no evidence references")

    for comparison in comparisons:
        status = comparison.get("status")
        comparison_id = comparison.get("comparison_id")
        if status == "analyzed":
            assignments = [
                row for row in store.tables["ab_tests"]
                if row["comparison_id"] == comparison_id and row.get("reported_on", "") <= request["as_of"]
            ]
            actual_arms = {row["arm_id"] for row in assignments}
            if len(actual_arms) < 2:
                issues.append(f"analyzed comparison {comparison_id} lacks two cutoff-valid arms")
            if not actual_arms.issubset(set(comparison.get("arms") or [])):
                issues.append(f"analyzed comparison {comparison_id} omits a recorded arm")
            if comparison_id not in refs_by_id:
                issues.append(f"analyzed comparison {comparison_id} is not cited in evidence_refs_json")
        elif status == "proposed" and comparison_id is not None:
            issues.append("proposed comparison must have null comparison_id")
        elif status not in {"analyzed", "proposed"}:
            issues.append(f"unsupported comparison status {status}")
        checked["comparison"] += 1

    if trace is None:
        issues.append("missing agent retrieval trace")
    else:
        retrieved = trace.get("retrieved") or {}
        expected_scope_ids = {s["scope_id"] for s in case_scopes.values()}
        observed_scope_ids = set(retrieved.get("scope_ids") or [])
        if observed_scope_ids != expected_scope_ids:
            issues.append("retrieval trace does not show all and only this case's scopes")
        expected_delivery_ids = {
            delivery["delivery_id"]
            for delivery in store.get_performance(expected_scope_ids, request["campaign_id"], request["as_of"])
        }
        observed_delivery_ids = set(retrieved.get("delivery_ids") or [])
        if observed_delivery_ids != expected_delivery_ids:
            issues.append("retrieval trace has missing, extra, or future campaign deliveries")
        expected_media = {
            store.ads_by_id[delivery["ad_id"]].get("media_path")
            for delivery in store.get_performance(expected_scope_ids, request["campaign_id"], request["as_of"])
            if delivery["ad_id"] in store.ads_by_id
            and store.ads_by_id[delivery["ad_id"]].get("media_path")
            and case_scopes.get(delivery["scope_id"], {}).get("eligible") == 1
        }
        if not expected_media.issubset(set(retrieved.get("creative_files_read") or [])):
            issues.append("trace does not confirm local inspection of every eligible candidate creative")
        model = trace.get("model") or {}
        if model.get("calls", 0) < 0:
            issues.append("model call count cannot be negative")
        checked["retrieval_trace"] += 1

    summary = {
        "allocated": round(allocated, 2),
        "unallocated": round(unallocated, 2),
        "allocation_count": len(allocations),
        "candidate_count": len(metrics),
        "comparison_count": len(comparisons),
        "reference_count": len(references),
        "checked": checked,
    }
    return issues, summary


def _sample_calibration(store: EvidenceStore) -> tuple[int, int, list[str]]:
    dataset = store.dataset_dir
    sample_path = dataset / "sample_marketing_requests.csv"
    expected_path = dataset / "sample_output.csv"
    if not sample_path.is_file() or not expected_path.is_file():
        return 0, 0, []
    expected_rows = {row["case_id"]: row for row in _read_csv(expected_path)[1]}
    sample_store = EvidenceStore(dataset, sample_path)
    agent = CampaignAgent(sample_store, use_model=False)
    exact = 0
    decisions: list[str] = []
    for request in sample_store.requests:
        generated, _ = agent.plan(request)
        expected = expected_rows.get(request["case_id"])
        if not expected:
            decisions.append(f"{request['case_id']}: missing worked-plan reference")
            continue
        expected_allocations = sorted(
            (
                item["ad_variant_id"],
                item["scope"]["scope_id"],
                round(float(item["allocation_usd"]), 2),
            )
            for item in json.loads(expected["allocations_json"])
        )
        actual_allocations = sorted(
            (
                item["ad_variant_id"],
                item["scope"]["scope_id"],
                round(float(item["allocation_usd"]), 2),
            )
            for item in json.loads(generated["allocations_json"])
        )
        if expected_allocations == actual_allocations:
            exact += 1
        else:
            decisions.append(
                f"{request['case_id']}: allocation differs; expected {expected_allocations}, generated {actual_allocations}"
            )
    return exact, len(sample_store.requests), decisions


def _write_usage_report(
    path: Path, traces: dict[str, dict[str, Any]], request_count: int
) -> None:
    usage: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {"calls": 0, "input": 0, "output": 0, "cost": 0.0, "priced_calls": 0}
    )
    for trace in traces.values():
        model = trace.get("model") or {}
        key = (str(model.get("provider", "unknown")), str(model.get("name", "unknown")))
        item = usage[key]
        item["calls"] += int(model.get("calls", 0) or 0)
        item["input"] += int(model.get("input_tokens", 0) or 0)
        item["output"] += int(model.get("output_tokens", 0) or 0)
        if model.get("estimated_cost_usd") is not None:
            item["cost"] += float(model["estimated_cost_usd"])
            item["priced_calls"] += int(model.get("calls", 0) or 0)

    total_calls = sum(item["calls"] for item in usage.values())
    total_input = sum(item["input"] for item in usage.values())
    total_output = sum(item["output"] for item in usage.values())
    total_cost = sum(item["cost"] for item in usage.values())
    all_costs_priced = all(item["calls"] == item["priced_calls"] for item in usage.values())
    lines = [
        "# Token Usage and Cost Analysis",
        "",
        f"Run represented by `code/agent_traces.jsonl`: {request_count} scored requests.",
        "",
        "| Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Estimated cost (USD) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for (provider, model_name), item in sorted(usage.items()):
        cost = f"{item['cost']:.6f}" if item["calls"] == item["priced_calls"] else "not priced"
        lines.append(
            f"| {provider} | {model_name} | {int(item['calls'])} | {int(item['input'])} | "
            f"{int(item['output'])} | {int(item['input'] + item['output'])} | {cost} |"
        )
    if not usage:
        lines.append("| none | No language model configured; local evidence planner only | 0 | 0 | 0 | 0 | 0.000000 |")
    total_cost_text = f"${total_cost:.6f}" if all_costs_priced else "not fully priced"
    average_tokens = (total_input + total_output) / request_count if request_count else 0
    average_cost = f"${total_cost / request_count:.6f}" if request_count and all_costs_priced else "not fully priced"
    lines.extend(
        [
            "",
            f"- **Model calls:** {total_calls}",
            f"- **Input tokens:** {total_input}",
            f"- **Output tokens:** {total_output}",
            f"- **Total tokens:** {total_input + total_output}",
            f"- **Average tokens per request:** {average_tokens:.2f}",
            f"- **Estimated total cost:** {total_cost_text}",
            f"- **Estimated cost per request:** {average_cost}",
            "",
            "Token values are taken from the recorded model response usage fields. The local planner does not make model calls. "
            "If an endpoint does not return token usage or no rate configuration is available, cost is reported as unpriced rather than inferred.",
            "",
        ]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def _optimization_benchmark(traces: dict[str, dict[str, Any]]) -> dict[str, Any]:
    records = []
    for trace in traces.values():
        decision = trace.get("decision") or {}
        optimization = decision.get("optimization")
        if not isinstance(optimization, dict):
            continue
        configuration = trace.get("configuration") or {}
        budget = float(configuration.get("budget_usd") or 0)
        baseline = optimization.get("ranked_baseline") or {}
        optimized = optimization.get("optimized_result") or {}
        if budget <= 0 or "estimated_outcomes" not in baseline or "estimated_outcomes" not in optimized:
            continue
        records.append(
            {
                "status": optimization.get("status", "unknown"),
                "objective": optimization.get("objective", configuration.get("objective")),
                "runtime_ms": float(optimization.get("runtime_ms") or 0),
                "baseline_utilization": float(baseline.get("allocated_usd") or 0) / budget,
                "optimized_utilization": float(optimized.get("allocated_usd") or 0) / budget,
                "baseline_outcomes": float(baseline["estimated_outcomes"]),
                "optimized_outcomes": float(optimized["estimated_outcomes"]),
                "baseline_supported": baseline.get("within_historical_spend_support") is True,
                "optimized_supported": optimized.get("within_historical_spend_support") is True,
                "baseline_net_value": baseline.get("estimated_net_value_usd"),
                "optimized_net_value": optimized.get("estimated_net_value_usd"),
            }
        )

    outcome_deltas = []
    net_value_deltas = []
    for record in records:
        if (
            record["status"] != "optimized"
            or not record["baseline_supported"]
            or not record["optimized_supported"]
        ):
            continue
        baseline_outcomes = record["baseline_outcomes"]
        if record["objective"] in {"cost_per_outcome", "max_confirmed_outcomes"} and baseline_outcomes > 0:
            outcome_deltas.append(
                (record["optimized_outcomes"] - baseline_outcomes) / baseline_outcomes
            )
        baseline_net = record["baseline_net_value"]
        optimized_net = record["optimized_net_value"]
        if (
            record["objective"] == "net_value"
            and baseline_net is not None
            and optimized_net is not None
        ):
            net_value_deltas.append(float(optimized_net) - float(baseline_net))

    return {
        "records": records,
        "outcome_deltas": outcome_deltas,
        "net_value_deltas": net_value_deltas,
    }


def evaluate(root: Path) -> tuple[int, int]:
    dataset = root / "dataset"
    output_path = root / "output.csv"
    trace_path = root / "code" / "agent_traces.jsonl"
    report_path = root / "code" / "evaluation" / "evaluation.md"
    usage_path = root / "code" / "evaluation" / "usage_report.md"
    store = EvidenceStore(dataset)
    request_rows = store.requests
    header, output_rows = _read_csv(output_path)
    row_by_id: dict[str, dict[str, str]] = {}
    duplicate_ids: set[str] = set()
    for row in output_rows:
        case_id = row.get("case_id", "")
        if case_id in row_by_id:
            duplicate_ids.add(case_id)
        row_by_id[case_id] = row
    trace_by_id = _load_trace(trace_path)
    inventory = _source_inventory(store)
    scored_ids = {row["case_id"] for row in request_rows}
    extra_ids = set(row_by_id) - scored_ids
    missing_ids = scored_ids - set(row_by_id)
    trace_extra = set(trace_by_id) - scored_ids
    trace_missing = scored_ids - set(trace_by_id)
    failures: dict[str, list[str]] = {}
    summaries: dict[str, dict[str, Any]] = {}
    for request in request_rows:
        case_id = request["case_id"]
        issues, summary = _evaluate_case(
            request, row_by_id.get(case_id), trace_by_id.get(case_id), store, inventory
        )
        if case_id in duplicate_ids:
            issues.append("duplicate output case_id")
        failures[case_id] = issues
        summaries[case_id] = summary
    if header != OUTPUT_COLUMNS:
        for case_id in failures:
            failures[case_id].append("CSV header does not match the required schema")

    sample_exact, sample_total, sample_diffs = _sample_calibration(store)
    total_issues = sum(len(items) for items in failures.values())
    passed = sum(not items for items in failures.values())
    benchmark = _optimization_benchmark(trace_by_id)
    benchmark_records = benchmark["records"]
    optimized_count = sum(record["status"] == "optimized" for record in benchmark_records)
    mean_runtime_ms = (
        sum(record["runtime_ms"] for record in benchmark_records)
        / len(benchmark_records)
        if benchmark_records
        else 0.0
    )
    mean_baseline_utilization = (
        sum(record["baseline_utilization"] for record in benchmark_records)
        / len(benchmark_records)
        if benchmark_records
        else 0.0
    )
    mean_optimized_utilization = (
        sum(record["optimized_utilization"] for record in benchmark_records)
        / len(benchmark_records)
        if benchmark_records
        else 0.0
    )
    mean_outcome_delta = (
        sum(benchmark["outcome_deltas"]) / len(benchmark["outcome_deltas"])
        if benchmark["outcome_deltas"]
        else 0.0
    )
    mean_net_value_delta = (
        sum(benchmark["net_value_deltas"]) / len(benchmark["net_value_deltas"])
        if benchmark["net_value_deltas"]
        else 0.0
    )
    if abs(mean_net_value_delta) < 0.005:
        mean_net_value_delta = 0.0
    lines = [
        "# Full-Run Evaluation",
        "",
        f"- Scored requests: **{len(request_rows)}**",
        f"- Output records: **{len(output_rows)}**",
        f"- Correct output schema: **{'yes' if header == OUTPUT_COLUMNS else 'no'}**",
        f"- Missing/extra output case IDs: **{len(missing_ids)} / {len(extra_ids)}**",
        f"- Duplicate output case IDs: **{len(duplicate_ids)}**",
        f"- Retrieval traces present: **{len(trace_by_id)} / {len(request_rows)}**",
        f"- Missing/extra trace case IDs: **{len(trace_missing)} / {len(trace_extra)}**",
        f"- Cases passing all automated checks: **{passed} / {len(request_rows)}**",
        f"- Automated check findings: **{total_issues}**",
        f"- Worked-sample allocation matches: **{sample_exact} / {sample_total}**",
        "",
        "## Evaluation method",
        "",
        "Each verdict checks output coverage and JSON shape, budget reconciliation, eligible case scope and campaign ad ownership, "
        "scope and ad-specific caps, signed CTA approvals, and confirmed passing secondary evidence for funded placements. "
        "It recomputes delivery spend, settled outcome counts, cost per outcome, and secondary rates from their source reports; "
        "full-budget net-value forecasts are checked against signed contribution terms, incentives, and reservation costs. "
        "It also checks cited source existence and cutoff dates, comparison-arm support, and a per-request trace for scoped "
        "deliveries and locally read creative files. "
        "Sample calibration compares generated allocations with the 37 supplied worked plans; it is separate from the scored run.",
        "",
        "Automated checks establish evidence integrity and hard constraints, not causal certainty or guaranteed future performance. "
        "The generated plans remain historical-evidence-based and should be reviewed before spend is committed.",
        "",
        "## Ranked baseline comparison",
        "",
        f"- Requests with optimization diagnostics: **{len(benchmark_records)}**",
        f"- Requests optimized with confirmed historical segments: **{optimized_count}**",
        f"- Mean optimizer runtime: **{mean_runtime_ms:.3f} ms**",
        f"- Mean budget utilization, ranked baseline: **{mean_baseline_utilization:.1%}**",
        f"- Mean budget utilization, selected result: **{mean_optimized_utilization:.1%}**",
        f"- Fully supported outcome-objective comparisons: **{len(benchmark['outcome_deltas'])}**; mean outcome change: **{mean_outcome_delta:+.2%}**",
        f"- Fully supported net-value comparisons: **{len(benchmark['net_value_deltas'])}**; mean net-value change: **${mean_net_value_delta:.2f}**",
        "",
        "Baseline and optimizer outcomes use the same delivery-level historical response segments. Comparisons are "
        "included only when the ranked baseline also fits within those observed segments. These are historical-response "
        "estimates, not causal forecasts; changes are normalized per request and do not treat outcomes from different "
        "campaigns as interchangeable. Requests without complete delivery-level primary and protected-metric support "
        "retain the ranked allocator.",
        "",
        "## Per-case verdicts",
        "",
    ]
    for request in request_rows:
        case_id = request["case_id"]
        summary = summaries[case_id]
        issues = failures[case_id]
        if issues:
            lines.append(
                f"- **{case_id} — REVIEW:** {'; '.join(issues)}. "
                f"Allocated ${summary.get('allocated', 0):.2f}; {summary.get('allocation_count', 0)} placement(s)."
            )
        else:
            lines.append(
                f"- **{case_id} — PASS:** budget, eligibility, protected-metric, evidence cutoff, and trace checks passed; "
                f"{summary['allocation_count']} placement(s), ${summary['allocated']:.2f} allocated, "
                f"${summary['unallocated']:.2f} unallocated, {summary['reference_count']} evidence reference(s)."
            )
    if sample_diffs:
        lines.extend(["", "## Worked-sample allocation differences", ""])
        lines.extend(f"- {item}" for item in sample_diffs)
    lines.append("")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    _write_usage_report(usage_path, trace_by_id, len(request_rows))
    return passed, len(request_rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the full campaign-planning run.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="Repository root containing dataset/ and output.csv.",
    )
    args = parser.parse_args()
    passed, total = evaluate(args.root)
    print(f"Automated case checks: {passed}/{total} passed")
    print(f"Evaluation: {args.root / 'code' / 'evaluation' / 'evaluation.md'}")
    print(f"Usage report: {args.root / 'code' / 'evaluation' / 'usage_report.md'}")
    if passed != total:
        raise SystemExit(1)


if __name__ == "__main__":
    main()