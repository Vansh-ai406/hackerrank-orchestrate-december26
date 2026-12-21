"""Evidence retrieval and budget planning for the Orchestrate campaign task."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import struct
import urllib.request
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from PIL import Image

from extraction.campaign_parser import parse_campaign_config
from models.campaign import CampaignConfig
from creative import (
    AssetCache,
    OCREngine,
    VisionClient,
    analyze_image_asset,
    analyze_video_asset,
    validate_creative_asset,
)
from experiments import (
    ExperimentDecisionPolicy,
    analyze_completed_experiment,
    estimate_experiment_duration,
    holm_bonferroni_adjust,
    required_sample_size_per_arm,
)
from campaign_statistics.uncertainty import (
    ConfidencePolicy,
    beta_binomial_posterior,
    evidence_confidence_category,
    interval_satisfies_limit,
    poisson_cost_interval,
    wilson_interval,
)
from optimization.budget_optimizer import (
    SpendSegment,
    estimate_segment_allocations,
    optimize_budget,
)


OUTPUT_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

DATABASE_TABLES = {
    "case_scopes.sqlite": "case_scopes",
    "ads.sqlite": "ads",
    "delivery_report.sqlite": "delivery_report",
    "outcome_reports.sqlite": "outcome_reports",
    "secondary_reports.sqlite": "secondary_reports",
    "ad_limits.sqlite": "ad_limits",
    "ab_tests.sqlite": "ab_tests",
    "video_segment_metrics.sqlite": "video_segment_metrics",
}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _read_table(path: Path, table: str) -> list[dict[str, Any]]:
    resolved = path.resolve()
    connection = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(f'SELECT * FROM "{table}"')]
    finally:
        connection.close()


def _as_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _latest(rows: Iterable[dict[str, Any]], date_key: str) -> dict[str, Any] | None:
    usable = list(rows)
    if not usable:
        return None
    return max(usable, key=lambda row: (row.get(date_key) or "", row.get("report_id") or ""))


def _is_settled(row: dict[str, Any], cutoff: str) -> bool:
    return not row.get("settles_on") or row["settles_on"] <= cutoff


def _number(value: float, digits: int = 2) -> float:
    return round(value, digits)


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _required_image_tone(reason: str) -> str | None:
    for sentence in re.split(r"(?<=[.!?])\s+", reason):
        if not re.search(
            r"\b(?:only approved|reserved for|version cleared|cleared for|requires|must (?:visibly )?show)\b",
            sentence,
            re.I,
        ):
            continue
        if re.search(r"\b(?:all[- ]black|black|dark)\b", sentence, re.I):
            return "dark"
        if re.search(r"\b(?:white|light|silver)\b", sentence, re.I):
            return "light"
    return None


def _required_copy_language(reason: str) -> str | None:
    match = re.search(
        r"\b(?:requires?.*?\bin\s+|signed off only the\s+)([A-Za-z]+)\s+body copy\b",
        reason,
        re.I,
    )
    return match.group(1).capitalize() if match else None


def _copy_matches_language(copy: str | None, language: str) -> bool:
    letters = [character for character in (copy or "") if character.isalpha()]
    if not letters:
        return False
    expected_script = "LATIN" if language.casefold() == "english" else language.upper()
    matching = sum(
        expected_script in unicodedata.name(character, "")
        for character in letters
    )
    return matching / len(letters) >= 0.75


class EvidenceStore:
    """Loads source files once and exposes case-scoped evidence tools."""

    def __init__(self, dataset_dir: Path, requests_path: Path | None = None):
        self.dataset_dir = dataset_dir
        self.requests = _read_csv(requests_path or dataset_dir / "marketing_requests.csv")
        self.requests_by_id = {row["case_id"]: row for row in self.requests}
        self.tables: dict[str, list[dict[str, Any]]] = {}
        for filename, table in DATABASE_TABLES.items():
            path = dataset_dir / filename
            if not path.is_file():
                raise FileNotFoundError(f"Required source database is missing: {path}")
            self.tables[table] = _read_table(path, table)

        self.indexes: dict[str, dict[Any, list[dict[str, Any]]]] = {}
        for table, field in (
            ("case_scopes", "case_id"),
            ("ads", "campaign_id"),
            ("delivery_report", "scope_id"),
            ("outcome_reports", "delivery_id"),
            ("secondary_reports", "delivery_id"),
            ("ad_limits", "scope_id"),
            ("ab_tests", "delivery_id"),
            ("video_segment_metrics", "delivery_id"),
        ):
            index: dict[Any, list[dict[str, Any]]] = defaultdict(list)
            for row in self.tables[table]:
                index[row.get(field)].append(row)
            self.indexes[table] = index

        self.ads_by_id = {row["ad_id"]: row for row in self.tables["ads"]}
        self.deliveries_by_id = {row["delivery_id"]: row for row in self.tables["delivery_report"]}
        self.outcomes_by_delivery = self.indexes["outcome_reports"]
        self.secondaries_by_delivery = self.indexes["secondary_reports"]
        self.limits_by_scope = self.indexes["ad_limits"]
        self.tests_by_delivery = self.indexes["ab_tests"]
        self.segments_by_delivery = self.indexes["video_segment_metrics"]
        self.briefs = self._load_briefs()
        self.media_cache: dict[str, dict[str, Any]] = {}

    def _load_briefs(self) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        for path in sorted((self.dataset_dir / "campaign_briefs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            match = re.search(r"\*\*Campaign ID\*\*\s+`([^`]+)`", text)
            if match:
                result[match.group(1)] = {"path": str(path), "text": text}
        return result

    def get_brief(self, campaign_id: str) -> dict[str, str]:
        brief = self.briefs.get(campaign_id)
        if brief is None:
            raise KeyError(f"No campaign brief found for {campaign_id}")
        return brief

    def get_scopes(self, case_id: str) -> list[dict[str, Any]]:
        return list(self.indexes["case_scopes"].get(case_id, []))

    def get_creatives(self, campaign_id: str) -> list[dict[str, Any]]:
        return list(self.indexes["ads"].get(campaign_id, []))

    def get_performance(self, scope_ids: set[str], campaign_id: str, cutoff: str) -> list[dict[str, Any]]:
        ads = {row["ad_id"] for row in self.get_creatives(campaign_id)}
        rows = []
        for scope_id in sorted(scope_ids):
            for delivery in self.indexes["delivery_report"].get(scope_id, []):
                ad = self.ads_by_id.get(delivery["ad_id"])
                if (
                    ad
                    and ad.get("campaign_id") == campaign_id
                    and delivery.get("ad_id") in ads
                    and delivery.get("delivery_date", "") <= cutoff
                ):
                    rows.append(delivery)
        return rows

    def inspect_media(self, media_path: str | None) -> dict[str, Any] | None:
        if not media_path:
            return None
        if media_path in self.media_cache:
            return self.media_cache[media_path]
        assets = []
        for relative_path in (part.strip() for part in media_path.splitlines()):
            if not relative_path:
                continue
            path = (self.dataset_dir / relative_path).resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Creative media referenced by the catalog is missing: {path}")
            data = path.read_bytes()
            suffix = path.suffix.lower()
            asset: dict[str, Any] = {
                "path": relative_path,
                "format": suffix.lstrip(".") or "unknown",
                "bytes_read": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            dimensions = _image_dimensions(data, suffix)
            if dimensions:
                asset["width_px"], asset["height_px"] = dimensions
                appearance = _image_appearance(data)
                if appearance:
                    asset["appearance"] = appearance
            duration = _mp4_duration_seconds(data) if suffix == ".mp4" else None
            if duration is not None:
                asset["duration_seconds"] = duration
            assets.append(asset)
        if not assets:
            raise ValueError(f"Creative media path for {media_path!r} contains no usable asset paths")
        details: dict[str, Any] = {
            "path": media_path,
            "format": assets[0]["format"] if len(assets) == 1 else "collection",
            "bytes_read": sum(asset["bytes_read"] for asset in assets),
            "sha256": hashlib.sha256("".join(asset["sha256"] for asset in assets).encode("ascii")).hexdigest(),
            "assets": assets,
        }
        if len(assets) == 1:
            details.update({key: value for key, value in assets[0].items() if key not in {"path", "bytes_read", "sha256", "format"}})
        self.media_cache[media_path] = details
        return details


def _image_dimensions(data: bytes, suffix: str) -> tuple[int, int] | None:
    if suffix == ".png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    if suffix not in {".jpg", ".jpeg"} or len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    index = 2
    while index + 4 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        index += 2
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(data):
            return None
        length = int.from_bytes(data[index : index + 2], "big")
        if length < 2 or index + length > len(data):
            return None
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            if length < 7:
                return None
            height, width = struct.unpack(">HH", data[index + 3 : index + 7])
            return width, height
        index += length
    return None


def _image_appearance(data: bytes) -> dict[str, Any] | None:
    try:
        with Image.open(io.BytesIO(data)) as source:
            image = source.convert("RGB")
            image.thumbnail((96, 96))
            pixels = list(image.getdata())
    except (OSError, ValueError) as error:
        raise ValueError(f"Unable to decode referenced creative image: {error}") from error

    foreground_luminance = [
        (299 * red + 587 * green + 114 * blue) // 1000
        for red, green, blue in pixels
        if min(red, green, blue) < 248
    ]
    if not foreground_luminance:
        return None
    foreground_luminance.sort()
    count = len(foreground_luminance)
    dark_share = sum(value < 100 for value in foreground_luminance) / count
    light_share = sum(value >= 180 for value in foreground_luminance) / count
    tone = "dark" if dark_share >= 0.6 else "light" if light_share >= 0.6 else "unclear"
    return {
        "foreground_median_luminance": foreground_luminance[count // 2],
        "dark_share": _number(dark_share, 3),
        "light_share": _number(light_share, 3),
        "tone": tone,
    }


def _mp4_duration_seconds(data: bytes) -> float | None:
    marker = data.find(b"mvhd")
    if marker < 0 or marker + 24 > len(data):
        return None
    version = data[marker + 4]
    if version == 0 and marker + 24 <= len(data):
        timescale, duration = struct.unpack(">II", data[marker + 16 : marker + 24])
    elif version == 1 and marker + 32 <= len(data):
        timescale = struct.unpack(">I", data[marker + 24 : marker + 28])[0]
        duration = struct.unpack(">Q", data[marker + 28 : marker + 36])[0]
    else:
        return None
    return _number(duration / timescale, 2) if timescale else None


@dataclass
class Candidate:
    ad: dict[str, Any]
    scope: dict[str, Any]
    deliveries: list[dict[str, Any]]
    spend: float
    outcomes: int | None
    outcome_status: str
    secondary_value: float | None
    secondary_numerator: int | None
    secondary_denominator: int | None
    secondary_status: str
    secondary_pass: bool | None
    primary_value: float | None
    primary_status: str
    unit_value: float | None
    projected_outcomes: int | None
    projected_value: float | None
    reservation_price: float | None
    full_budget_alternative: bool
    cap: float
    score: float
    evidence_sample: dict[str, Any]
    uncertainty: dict[str, Any]
    secondary_confidence_pass: bool | None

    @property
    def key(self) -> tuple[str, str]:
        return self.ad["ad_id"], self.scope["scope_id"]


class LocalModelAdvisor:
    """Optional OpenAI-compatible semantic reranker; the deterministic guards stay authoritative."""

    def __init__(self) -> None:
        self.endpoint = os.getenv("CAMPAIGN_LLM_ENDPOINT")
        self.model = os.getenv("CAMPAIGN_LLM_MODEL")
        self.provider = os.getenv("CAMPAIGN_LLM_PROVIDER", "openai-compatible")
        self.api_key = os.getenv("CAMPAIGN_LLM_API_KEY")
        if bool(self.endpoint) != bool(self.model):
            raise ValueError("Set both CAMPAIGN_LLM_ENDPOINT and CAMPAIGN_LLM_MODEL to enable model ranking.")

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint and self.model)

    def rerank(
        self, request: dict[str, str], candidates: list[Candidate], store: EvidenceStore
    ) -> tuple[list[tuple[str, str]], dict[str, Any]]:
        if not self.enabled or not candidates:
            return [], {
                "provider": "none",
                "name": "local evidence-based planner",
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "estimated_cost_usd": 0.0,
            }
        shortlist = []
        for candidate in candidates:
            media = store.inspect_media(candidate.ad.get("media_path"))
            shortlist.append(
                {
                    "candidate_id": f"{candidate.ad['ad_id']}|{candidate.scope['scope_id']}",
                    "market": candidate.scope.get("region"),
                    "audience": candidate.scope.get("audience"),
                    "platform": candidate.scope.get("platform"),
                    "placement": candidate.scope.get("channel"),
                    "primary_metric": request["objective"],
                    "primary_value": candidate.primary_value,
                    "primary_status": candidate.primary_status,
                    "secondary_metric": request["secondary_metric"],
                    "secondary_value_pct": candidate.secondary_value,
                    "secondary_limit": request["secondary_limit_pct"],
                    "secondary_operator": request["secondary_operator"],
                    "confirmed_outcomes": candidate.outcomes,
                    "spend_usd": round(candidate.spend, 2),
                    "available_capacity_usd": round(candidate.cap, 2),
                    "copy": candidate.ad.get("ad_copy"),
                    "cta": candidate.ad.get("cta"),
                    "media_metadata": [
                        {
                            key: asset.get(key)
                            for key in ("format", "width_px", "height_px", "duration_seconds")
                            if asset.get(key) is not None
                        }
                        for asset in (media or {}).get("assets", [])
                    ],
                }
            )
        prompt = {
            "case_id": request["case_id"],
            "objective": request["objective"],
            "success_event": request["success_event"],
            "secondary_metric": request["secondary_metric"],
            "question": request["question"],
            "candidates": shortlist,
        }
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Rank only the supplied candidate_id values for the client's stated goal. "
                        "Use their creative text and market/audience context for semantic relevance, but do not "
                        "override a confirmed secondary limit, invent evidence, or return any ID not listed. "
                        "Return JSON only with {\"ranking\":[\"ad_id|scope_id\", ...]} in best-first order."
                    ),
                },
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.endpoint or "", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=90) as response:
            raw = json.loads(response.read().decode("utf-8"))
        content = raw["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not isinstance(content, str):
            raise ValueError("Configured language model returned a non-text response.")
        parsed = json.loads(content)
        ranking = parsed.get("ranking")
        if not isinstance(ranking, list) or any(not isinstance(item, str) for item in ranking):
            raise ValueError("Configured language model response must contain a string-array 'ranking'.")
        allowed = {item["candidate_id"] for item in shortlist}
        if any(item not in allowed for item in ranking) or len(set(ranking)) != len(ranking):
            raise ValueError("Configured language model ranked an unknown or duplicate candidate.")

        usage = raw.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
        output_tokens = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        input_rate = _as_float(os.getenv("CAMPAIGN_LLM_INPUT_COST_PER_MILLION"))
        output_rate = _as_float(os.getenv("CAMPAIGN_LLM_OUTPUT_COST_PER_MILLION"))
        estimated_cost = (
            (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000
            if input_rate is not None and output_rate is not None
            else None
        )
        return [
            tuple(item.split("|", 1)) for item in ranking
        ], {
            "provider": self.provider,
            "name": self.model,
            "calls": 1,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_cost_usd": estimated_cost,
        }


class CampaignAgent:
    def __init__(
        self,
        store: EvidenceStore,
        use_model: bool = True,
        confidence_policy: ConfidencePolicy | None = None,
        asset_cache: AssetCache | None = None,
        ocr_engine: OCREngine | None = None,
        vision_client: VisionClient | None = None,
        experiment_policy: ExperimentDecisionPolicy | None = None,
    ):
        self.store = store
        self.advisor = LocalModelAdvisor() if use_model else None
        self.confidence_policy = confidence_policy or ConfidencePolicy()
        self.asset_cache = asset_cache or AssetCache()
        self.ocr_engine = ocr_engine or OCREngine()
        self.vision_client = vision_client or VisionClient()
        self.experiment_policy = experiment_policy or ExperimentDecisionPolicy()

    def analyze_creative_for_ad(
        self,
        ad: dict[str, Any],
        active_limits: list[dict[str, Any]] | None = None,
        segment_metrics: list[dict[str, Any]] | None = None,
        ab_test_evidence: list[dict[str, Any]] | None = None,
        campaign_context: dict[str, Any] | None = None,
        extract_video_frames: bool = True,
    ) -> dict[str, Any]:
        """Run multimodal creative analysis and validation for an ad without crashing on model gaps."""
        media_path = ad.get("media_path")
        if not media_path:
            validation = validate_creative_asset(
                ad, None, active_limits=active_limits, ab_test_evidence=ab_test_evidence
            )
            return {
                "ad_id": ad.get("ad_id"),
                "assets": [],
                "validation": validation,
            }

        asset_results = []
        for idx, rel_path in enumerate(
            (part.strip() for part in media_path.splitlines() if part.strip()), start=1
        ):
            full_path = self.store.dataset_dir / rel_path
            asset_id = f"{ad.get('ad_id')}:asset_{idx}"
            if full_path.suffix.lower() == ".mp4":
                result = analyze_video_asset(
                    full_path,
                    asset_id=asset_id,
                    dataset_root=self.store.dataset_dir,
                    cache=self.asset_cache,
                    ocr_engine=self.ocr_engine,
                    vision_client=self.vision_client,
                    segment_metrics=segment_metrics,
                    campaign_context=campaign_context,
                    extract_frames=extract_video_frames,
                )
            else:
                result = analyze_image_asset(
                    full_path,
                    asset_id=asset_id,
                    dataset_root=self.store.dataset_dir,
                    cache=self.asset_cache,
                    ocr_engine=self.ocr_engine,
                    vision_client=self.vision_client,
                    campaign_context=campaign_context,
                )
            asset_results.append(result)

        primary_asset = asset_results[0] if asset_results else None
        validation = validate_creative_asset(
            ad,
            primary_asset,
            active_limits=active_limits,
            ab_test_evidence=ab_test_evidence,
        )
        return {
            "ad_id": ad.get("ad_id"),
            "assets": asset_results,
            "validation": validation,
        }

    def _review_required_plan(
        self, request: dict[str, str], config: CampaignConfig
    ) -> tuple[dict[str, str], dict[str, Any]]:
        budget = float(config.budget_usd)
        flags = list(config.review_flags)
        refs = [
            {
                "source_id": request["case_id"],
                "detail": "No allocation was made because configuration validation requires human review.",
            }
        ]
        rationale = (
            "No spend is recommended until the campaign configuration is reviewed: "
            + "; ".join(flags)
            + f". The full ${budget:.2f} budget remains unallocated."
        )
        row = {
            "case_id": request["case_id"],
            "allocations_json": _json([]),
            "unallocated_budget_usd": f"{budget:.2f}",
            "decision_metrics_json": _json([]),
            "creative_recommendations_json": _json([]),
            "comparisons_json": _json([]),
            "evidence_refs_json": _json(refs),
            "rationale": rationale,
        }
        trace = {
            "case_id": request["case_id"],
            "configuration": {
                "validation": "review_required",
                "review_flags": flags,
                "objective": config.primary_objective,
            },
            "retrieved": {
                "brief_campaign_id": request.get("campaign_id"),
                "scope_ids": [item.scope_id for item in config.eligible_placements],
                "delivery_ids": [],
                "candidate_count": 0,
                "eligible_candidate_count": 0,
                "creative_files_read": [],
            },
            "decision": {
                "allocation_count": 0,
                "allocated_usd": 0.0,
                "unallocated_usd": budget,
                "comparison_count": 0,
                "evidence_reference_count": len(refs),
            },
            "model": {
                "provider": "none",
                "name": "local evidence-based planner",
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "estimated_cost_usd": 0.0,
            },
        }
        return row, trace

    def _metric_reports(
        self, deliveries: list[dict[str, Any]], request: dict[str, str]
    ) -> tuple[int | None, str, float | None, int | None, int | None, str, bool | None]:
        cutoff = request["as_of"]
        event = request["success_event"]
        metric = request["secondary_metric"]
        outcome_total = 0
        has_outcome = False
        outcome_pending = False
        outcome_missing = False
        secondary_num = 0
        secondary_den = 0
        has_secondary = False
        secondary_pending = False
        secondary_missing = False

        for delivery in deliveries:
            reports = [
                row
                for row in self.store.outcomes_by_delivery.get(delivery["delivery_id"], [])
                if row.get("event") == event and row.get("reported_on", "") <= cutoff
            ]
            outcome = _latest(reports, "reported_on")
            if outcome:
                has_outcome = True
                if _is_settled(outcome, cutoff):
                    outcome_total += int(outcome.get("count") or 0)
                else:
                    outcome_pending = True
            else:
                outcome_missing = True

            secondary_reports = [
                row
                for row in self.store.secondaries_by_delivery.get(delivery["delivery_id"], [])
                if row.get("metric") == metric and row.get("reported_on", "") <= cutoff
            ]
            secondary = _latest(secondary_reports, "reported_on")
            if secondary:
                has_secondary = True
                if _is_settled(secondary, cutoff) and int(secondary.get("denominator") or 0) > 0:
                    secondary_num += int(secondary.get("numerator") or 0)
                    secondary_den += int(secondary["denominator"])
                else:
                    secondary_pending = True
            else:
                secondary_missing = True

        if has_outcome and not outcome_pending and not outcome_missing:
            outcomes, outcome_status = outcome_total, "confirmed"
        elif has_outcome or outcome_pending:
            outcomes, outcome_status = None, "partial_window"
        else:
            outcomes, outcome_status = None, "unavailable"

        if has_secondary and not secondary_pending and not secondary_missing and secondary_den > 0:
            secondary_value = secondary_num / secondary_den * 100
            secondary_status = "confirmed"
            operator = request["secondary_operator"]
            limit = float(request["secondary_limit_pct"])
            secondary_pass = (
                secondary_value <= limit
                if operator == "<="
                else secondary_value >= limit
            )
            numerator: int | None = secondary_num
            denominator: int | None = secondary_den
        elif has_secondary or secondary_pending:
            secondary_value, secondary_status, secondary_pass = None, "partial_window", None
            numerator, denominator = None, None
        else:
            pending_hint = bool(
                re.search(r"\b(pending|arriv(?:e|es|ing)|tomorrow|not yet|still coming)\b", request["question"], re.I)
            )
            secondary_value = None
            secondary_status = "pending" if pending_hint else "unavailable"
            secondary_pass = None
            numerator, denominator = None, None
        return outcomes, outcome_status, secondary_value, numerator, denominator, secondary_status, secondary_pass

    def _candidate_uncertainty(
        self,
        request: dict[str, str],
        deliveries: list[dict[str, Any]],
        spend: float,
        outcomes: int | None,
        outcome_status: str,
        secondary_numerator: int | None,
        secondary_denominator: int | None,
        secondary_status: str,
    ) -> tuple[dict[str, Any], dict[str, Any], bool | None]:
        cutoff = request["as_of"]
        outcome_reports = []
        secondary_reports = []
        for delivery in deliveries:
            eligible_outcomes = [
                report
                for report in self.store.outcomes_by_delivery.get(delivery["delivery_id"], [])
                if report.get("event") == request["success_event"]
                and report.get("reported_on", "") <= cutoff
            ]
            outcome_report = _latest(eligible_outcomes, "reported_on")
            if outcome_report:
                outcome_reports.append(outcome_report)

            eligible_secondary = [
                report
                for report in self.store.secondaries_by_delivery.get(delivery["delivery_id"], [])
                if report.get("metric") == request["secondary_metric"]
                and report.get("reported_on", "") <= cutoff
                and _is_settled(report, cutoff)
                and int(report.get("denominator") or 0) > 0
            ]
            secondary_report = _latest(eligible_secondary, "reported_on")
            if secondary_report:
                secondary_reports.append(secondary_report)

        outcome_definitions = {
            (report.get("stage"), report.get("measurement_definition"))
            for report in outcome_reports
        }
        outcome_compatible = len(outcome_definitions) <= 1
        secondary_windows = sorted(
            {
                int(report["window_days"])
                for report in secondary_reports
                if report.get("window_days") is not None
            }
        )
        secondary_compatible = len(secondary_windows) <= 1
        impressions = sum(int(delivery.get("impressions") or 0) for delivery in deliveries)
        clicks = sum(int(delivery.get("clicks") or 0) for delivery in deliveries)
        video_starts = sum(int(delivery.get("video_starts") or 0) for delivery in deliveries)
        reporting_dates = [report.get("reported_on") for report in outcome_reports if report.get("reported_on")]
        settlement_dates = [
            report.get("settles_on")
            for report in outcome_reports
            if report.get("settles_on")
        ]
        secondary_reporting_dates = [
            report.get("reported_on")
            for report in secondary_reports
            if report.get("reported_on")
        ]
        secondary_settlement_dates = [
            report.get("settles_on")
            for report in secondary_reports
            if report.get("settles_on")
        ]
        evidence_sample = {
            "impressions": impressions,
            "clicks": clicks,
            "video_starts": video_starts,
            "qualifying_outcomes": outcomes,
            "spend_usd": _number(spend),
            "secondary_numerator": secondary_numerator,
            "secondary_denominator": secondary_denominator,
            "secondary_window_days": secondary_windows,
            "outcome_reporting_date_range": (
                [min(reporting_dates), max(reporting_dates)] if reporting_dates else []
            ),
            "outcome_settlement_date_range": (
                [min(settlement_dates), max(settlement_dates)] if settlement_dates else []
            ),
            "secondary_reporting_date_range": (
                [min(secondary_reporting_dates), max(secondary_reporting_dates)]
                if secondary_reporting_dates
                else []
            ),
            "secondary_settlement_date_range": (
                [min(secondary_settlement_dates), max(secondary_settlement_dates)]
                if secondary_settlement_dates
                else []
            ),
            "outcome_measurement_compatible": outcome_compatible,
            "secondary_window_compatible": secondary_compatible,
        }

        proportion_interval = (
            wilson_interval(
                secondary_numerator,
                secondary_denominator,
                self.confidence_policy.confidence_level,
            )
            if secondary_status == "confirmed"
            and secondary_numerator is not None
            and secondary_denominator is not None
            and secondary_compatible
            else None
        )
        posterior = (
            beta_binomial_posterior(
                secondary_numerator,
                secondary_denominator,
                self.confidence_policy,
            )
            if proportion_interval is not None
            and secondary_numerator is not None
            and secondary_denominator is not None
            else None
        )
        secondary_confidence_pass = (
            interval_satisfies_limit(
                proportion_interval,
                request["secondary_operator"],
                float(request["secondary_limit_pct"]),
            )
            if proportion_interval is not None
            else None
        )
        if self.confidence_policy.require_secondary_interval_pass:
            secondary_confidence_pass = secondary_confidence_pass is True

        def percent_interval(
            interval: dict[str, Any] | None,
        ) -> dict[str, Any] | None:
            if interval is None:
                return None
            return {
                **interval,
                "point_estimate": round(float(interval["point_estimate"]) * 100, 4),
                "lower_bound": round(float(interval["lower_bound"]) * 100, 4),
                "upper_bound": round(float(interval["upper_bound"]) * 100, 4),
                "unit": "percent",
            }

        cost_interval = (
            poisson_cost_interval(
                outcomes,
                spend,
                self.confidence_policy.confidence_level,
            )
            if outcomes is not None
            and outcome_status == "confirmed"
            and outcome_compatible
            else None
        )
        confidence_category = evidence_confidence_category(
            proportion_interval,
            self.confidence_policy,
            outcome_status,
            secondary_status,
        )
        if not outcome_compatible or not secondary_compatible:
            confidence_category = "insufficient evidence"
        needs_more_evidence = (
            secondary_confidence_pass is not True
            or confidence_category
            in {
                "low evidence confidence",
                "insufficient evidence",
                "pending outcome data",
            }
        )
        recommended_action = (
            "withhold_spend_and_run_experiment"
            if self.confidence_policy.require_secondary_interval_pass
            and secondary_confidence_pass is not True
            else "collect_more_evidence_or_run_experiment"
            if needs_more_evidence
            else "evidence_sufficient"
        )
        uncertainty = {
            "secondary_rate_interval": percent_interval(proportion_interval),
            "secondary_rate_bayesian_posterior": percent_interval(posterior),
            "cost_per_outcome_interval": cost_interval,
            "confidence_category": confidence_category,
            "secondary_interval_passes_limit": secondary_confidence_pass,
            "allocation_requires_secondary_interval_pass": (
                self.confidence_policy.require_secondary_interval_pass
            ),
            "needs_more_evidence": needs_more_evidence,
            "recommended_action": recommended_action,
            "confidence_policy": {
                "confidence_level": self.confidence_policy.confidence_level,
                "prior_alpha": self.confidence_policy.prior_alpha,
                "prior_beta": self.confidence_policy.prior_beta,
                "high_min_sample_size": self.confidence_policy.high_min_sample_size,
                "high_max_interval_width_pct": (
                    self.confidence_policy.high_max_interval_width_pct
                ),
                "moderate_min_sample_size": (
                    self.confidence_policy.moderate_min_sample_size
                ),
                "moderate_max_interval_width_pct": (
                    self.confidence_policy.moderate_max_interval_width_pct
                ),
            },
        }
        return evidence_sample, uncertainty, secondary_confidence_pass

    def _unit_values(self, request: dict[str, str]) -> dict[str, float]:
        values: dict[str, float] = {}
        raw = request.get("question", "")
        patterns = (
            r"\$\s*([\d,]+(?:\.\d+)?)\s+per\s+(?:qualifying|confirmed|fulfilled|retained)\s+(?:unit|outcome|order)[^.;,\n]*?\bfor\s+((?:ad[_ -]?)?[a-z0-9_-]+)",
            r"\b((?:ad[_ -]?)?[a-z0-9_-]+)\s+(?:has|gets|earns|at)\s+\$\s*([\d,]+(?:\.\d+)?)\s+per\s+(?:qualifying|confirmed|fulfilled|retained)\s+(?:unit|outcome|order)",
        )
        for pattern_index, pattern in enumerate(patterns):
            for match in re.finditer(pattern, raw, re.I):
                if pattern_index == 0:
                    amount, ad_id = match.groups()
                else:
                    ad_id, amount = match.groups()
                ad_id = ad_id.lower().replace(" ", "_").replace("-", "_")
                if not ad_id.startswith("ad_"):
                    ad_id = "ad_" + ad_id
                values[ad_id] = float(amount.replace(",", ""))
        if re.search(r"\bper\s+(?:qualifying|confirmed|fulfilled|retained)\s+(?:unit|outcome|order)\b", raw, re.I):
            for match in re.finditer(
                r"\band\s+\$\s*([\d,]+(?:\.\d+)?)\s+for\s+((?:ad[_ -]?)?[a-z0-9_-]+)",
                raw,
                re.I,
            ):
                amount, ad_id = match.groups()
                ad_id = ad_id.lower().replace(" ", "_").replace("-", "_")
                if not ad_id.startswith("ad_"):
                    ad_id = "ad_" + ad_id
                values[ad_id] = float(amount.replace(",", ""))
        raw_incentive = _as_float(request.get("incentive_cost_usd"), 0.0) or 0.0
        if raw_incentive and re.search(
            r"\bbefore\s+(?:the\s+)?(?:per[- ]order\s+)?incentives?\b", raw, re.I
        ):
            for ad_id in list(values):
                if ad_id != "*":
                    values[ad_id] -= raw_incentive
        raw_value = _as_float(request.get("outcome_value_usd"))
        incentive = raw_incentive
        if raw_value is not None:
            values["*"] = raw_value - incentive
        return values

    def _limit_unit_value(
        self, request: dict[str, str], scope: dict[str, Any], ad_id: str
    ) -> float | None:
        _, limits = self._effective_cap(
            request, scope, ad_id, float(request["budget_usd"])
        )
        if not limits:
            return None
        reason = limits[0].get("reason") or ""
        match = re.search(
            r"\bcontribution\s+is\s+\$\s*([\d,]+(?:\.\d+)?)\s+per\s+qualifying\s+(?:order|unit|outcome)\b",
            reason,
            re.I,
        )
        if not match:
            return None
        gross = float(match.group(1).replace(",", ""))
        incentive = _as_float(request.get("incentive_cost_usd"), 0.0) or 0.0
        if re.search(r"\bbefore\s+(?:the\s+)?(?:per[- ]order\s+)?incentives?\b", reason, re.I):
            gross -= incentive
        return gross

    def _is_full_budget_alternative(self, request: dict[str, str]) -> bool:
        question = request["question"]
        return bool(
            re.search(r"\bfull[- ]budget alternatives\b", question, re.I)
            and re.search(r"\bproject whole qualifying outcomes\b", question, re.I)
        )

    def _minimum_outcomes(self, question: str) -> int | None:
        match = re.search(
            r"\b(?:at least|minimum of|require(?:s|d)?|threshold of)\s+(\d+)\s+(?:confirmed\s+)?outcomes?\b",
            question,
            re.I,
        )
        return int(match.group(1)) if match else None

    def _effective_cap(
        self, request: dict[str, str], scope: dict[str, Any], ad_id: str, budget: float
    ) -> tuple[float, list[dict[str, Any]]]:
        cutoff = request["as_of"]
        scope_cap = _as_float(scope.get("max_spend_usd"), budget)
        cap = min(budget, scope_cap if scope_cap is not None else budget)
        relevant = [
            row
            for row in self.store.limits_by_scope.get(scope["scope_id"], [])
            if row.get("ad_id") == ad_id
            and row.get("effective_on", "") <= cutoff
            and row.get("reported_on", "") <= cutoff
        ]
        latest = _latest(relevant, "effective_on")
        if latest and latest.get("max_spend_usd") is not None:
            cap = min(cap, float(latest["max_spend_usd"]))
        return max(0.0, cap), [latest] if latest else []

    def _creative_approval_passes(
        self, request: dict[str, str], scope: dict[str, Any], ad: dict[str, Any]
    ) -> bool:
        _, limits = self._effective_cap(
            request, scope, ad["ad_id"], float(request["budget_usd"])
        )
        if not limits:
            return True
        reason = limits[0].get("reason") or ""
        required_cta = re.search(r"\bdestination requires\s+([^.;]+)", reason, re.I)
        if required_cta:
            if (ad.get("cta") or "").strip().casefold() != required_cta.group(1).strip().casefold():
                return False

        required_tone = _required_image_tone(reason)
        if required_tone:
            media = self.store.inspect_media(ad.get("media_path"))
            image_assets = [
                asset for asset in (media or {}).get("assets", [])
                if asset.get("format") in {"jpg", "jpeg", "png"}
            ]
            if not image_assets or any(
                (asset.get("appearance") or {}).get("tone") != required_tone
                for asset in image_assets
            ):
                return False
            if re.search(r"\bcontrasting\b", reason, re.I) and any(
                float((asset.get("appearance") or {}).get("dark_share") or 0) < 0.05
                or float((asset.get("appearance") or {}).get("light_share") or 0) < 0.6
                for asset in image_assets
            ):
                return False

        required_language = _required_copy_language(reason)
        if required_language and not _copy_matches_language(ad.get("ad_copy"), required_language):
            return False

        if re.search(r"\bapply the limit to the footage that actually played\b", reason, re.I):
            return False
        return True

    def _build_candidates(
        self,
        request: dict[str, str],
        scopes: list[dict[str, Any]],
        deliveries: list[dict[str, Any]],
    ) -> list[Candidate]:
        campaign_id = request["campaign_id"]
        budget = float(request["budget_usd"])
        scope_by_id = {row["scope_id"]: row for row in scopes}
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for delivery in deliveries:
            scope = scope_by_id.get(delivery["scope_id"])
            ad = self.store.ads_by_id.get(delivery["ad_id"])
            if scope and scope.get("eligible") == 1 and ad and ad.get("campaign_id") == campaign_id:
                grouped[(delivery["ad_id"], delivery["scope_id"])].append(delivery)

        unit_values = self._unit_values(request)
        candidates: list[Candidate] = []
        objective = request["objective"]
        full_budget_alternative = self._is_full_budget_alternative(request)
        for (ad_id, scope_id), rows in grouped.items():
            ad = self.store.ads_by_id[ad_id]
            scope = scope_by_id[scope_id]
            spend = sum(float(row.get("spend_usd") or 0) for row in rows)
            (
                outcomes,
                outcome_status,
                secondary_value,
                secondary_numerator,
                secondary_denominator,
                secondary_status,
                secondary_pass,
            ) = self._metric_reports(rows, request)
            contribution = unit_values.get(ad_id, unit_values.get("*"))
            if contribution is None and objective == "net_value":
                contribution = self._limit_unit_value(request, scope, ad_id)
            cap, _ = self._effective_cap(request, scope, ad_id, budget)
            projected_outcomes = None
            projected_value = None
            reservation_price = cap if full_budget_alternative else None
            if (
                full_budget_alternative
                and objective == "net_value"
                and contribution is not None
                and outcomes is not None
                and spend > 0
                and reservation_price is not None
            ):
                projected_outcomes = math.floor(reservation_price * outcomes / spend + 1e-9)
                projected_value = projected_outcomes * contribution - reservation_price
            if objective == "cost_per_outcome":
                primary_value = spend / outcomes if outcomes else None
                primary_status = outcome_status if outcomes is not None else outcome_status
                score = outcomes / spend if outcomes and spend > 0 else 0.0
            elif objective == "net_value":
                primary_value = (
                    (contribution * outcomes) - spend
                    if contribution is not None and outcomes is not None
                    else None
                )
                primary_status = (
                    outcome_status
                    if primary_value is not None
                    else "unavailable"
                )
                score = (
                    (contribution * outcomes / spend) - 1
                    if contribution is not None and outcomes and spend > 0
                    else 0.0
                )
                if full_budget_alternative:
                    primary_status = "projected" if projected_value is not None else "unavailable"
                    score = projected_value if projected_value is not None else 0.0
            else:
                primary_value = outcomes
                primary_status = outcome_status
                score = outcomes / spend if outcomes and spend > 0 else 0.0

            evidence_sample, uncertainty, secondary_confidence_pass = (
                self._candidate_uncertainty(
                    request,
                    rows,
                    spend,
                    outcomes,
                    outcome_status,
                    secondary_numerator,
                    secondary_denominator,
                    secondary_status,
                )
            )
            candidates.append(
                Candidate(
                    ad=ad,
                    scope=scope,
                    deliveries=rows,
                    spend=spend,
                    outcomes=outcomes,
                    outcome_status=outcome_status,
                    secondary_value=secondary_value,
                    secondary_numerator=secondary_numerator,
                    secondary_denominator=secondary_denominator,
                    secondary_status=secondary_status,
                    secondary_pass=secondary_pass,
                    primary_value=primary_value,
                    primary_status=primary_status,
                    unit_value=contribution,
                    projected_outcomes=projected_outcomes,
                    projected_value=projected_value,
                    reservation_price=reservation_price,
                    full_budget_alternative=full_budget_alternative,
                    cap=cap,
                    score=score,
                    evidence_sample=evidence_sample,
                    uncertainty=uncertainty,
                    secondary_confidence_pass=secondary_confidence_pass,
                )
            )
        return candidates

    def _metric_object(self, request: dict[str, str], candidate: Candidate) -> dict[str, Any]:
        objective = request["objective"]
        if objective == "cost_per_outcome":
            primary_name, unit = "cost_per_outcome", "USD"
        elif objective == "net_value":
            primary_name, unit = "net_value", "USD"
        else:
            primary_name, unit = "max_confirmed_outcomes", "count"
        primary_value = (
            candidate.projected_value
            if candidate.full_budget_alternative
            else candidate.primary_value
        )
        if primary_value is not None:
            primary_value = _number(primary_value)
        secondary = {
            "name": request["secondary_metric"],
            "value": _number(candidate.secondary_value) if candidate.secondary_value is not None else None,
            "unit": "percent",
            "status": candidate.secondary_status,
            "operator": request["secondary_operator"],
            "limit": float(request["secondary_limit_pct"]),
            "meets_limit": candidate.secondary_pass,
            "confidence_interval": candidate.uncertainty["secondary_rate_interval"],
            "bayesian_posterior": candidate.uncertainty[
                "secondary_rate_bayesian_posterior"
            ],
            "confidence_interval_passes_limit": candidate.secondary_confidence_pass,
        }
        if candidate.secondary_numerator is not None:
            secondary["numerator"] = candidate.secondary_numerator
            secondary["denominator"] = candidate.secondary_denominator
        primary = {
            "name": primary_name,
            "value": primary_value,
            "unit": unit,
            "status": candidate.primary_status,
        }
        if candidate.full_budget_alternative:
            primary["reservation_usd"] = _number(candidate.reservation_price or 0)
            primary["projected_qualifying_outcomes"] = candidate.projected_outcomes
            primary["unit_contribution_after_incentive"] = (
                _number(candidate.unit_value) if candidate.unit_value is not None else None
            )
            primary["historical_net_value"] = (
                _number(candidate.primary_value) if candidate.primary_value is not None else None
            )
            primary["historical_spend_usd"] = _number(candidate.spend)
            primary["historical_qualifying_outcomes"] = candidate.outcomes
        return {
            "ad_variant_id": candidate.ad["ad_id"],
            "scope": {"scope_id": candidate.scope["scope_id"]},
            "spend_usd": _number(candidate.spend),
            "qualifying_outcomes": candidate.outcomes,
            "primary": primary,
            "secondary": secondary,
            "evidence_sample": candidate.evidence_sample,
            "confidence": candidate.uncertainty,
        }

    def _source_refs(
        self, request: dict[str, str], brief: dict[str, str], scopes: list[dict[str, Any]],
        candidates: list[Candidate], selected: list[Candidate]
    ) -> list[dict[str, str]]:
        refs: list[dict[str, str]] = []
        seen: set[str] = set()

        def add(source_id: str, detail: str) -> None:
            if source_id and source_id not in seen:
                seen.add(source_id)
                refs.append({"source_id": source_id, "detail": detail})

        add(request["case_id"], f"Request goal: {request['objective']} for {request['success_event']}; evidence cutoff {request['as_of']}; budget ${float(request['budget_usd']):.2f}.")
        add(request["campaign_id"], "Campaign brief: " + brief["text"].splitlines()[0].lstrip("# ").strip())
        scope_map = {s["scope_id"]: s for s in scopes}
        for scope in scopes:
            add(scope["scope_id"], f"{scope['region']} scope: eligible={bool(scope['eligible'])}, spend cap={scope.get('max_spend_usd')}.")
        selected_keys = {candidate.key for candidate in selected}
        candidates_by_ad: dict[str, list[Candidate]] = defaultdict(list)
        for candidate in candidates:
            candidates_by_ad[candidate.ad["ad_id"]].append(candidate)
        for ad_id in sorted(candidates_by_ad):
            ad_candidates = sorted(
                candidates_by_ad[ad_id],
                key=lambda candidate: candidate.scope["scope_id"],
            )
            ad = ad_candidates[0].ad
            placement_actions = []
            for candidate in ad_candidates:
                used = candidate.key in selected_keys
                action = "Selected for rollout" if used else (
                    "Not eligible: secondary limit not confirmed or not met"
                    if candidate.secondary_pass is not True
                    else "Withheld: protected-metric confidence interval overlaps the limit"
                    if self.confidence_policy.require_secondary_interval_pass
                    and candidate.secondary_confidence_pass is not True
                    else "Withheld: current signed creative handoff is not verified"
                    if not self._creative_approval_passes(request, candidate.scope, candidate.ad)
                    else "Not selected after comparing primary metric and available capacity"
                )
                placement_actions.append(f"{candidate.scope['region']}: {action}")
            add(
                ad_id,
                f"Creative catalog record; {'; '.join(placement_actions)}. "
                f"Copy={ad.get('ad_copy')!r}; CTA={ad.get('cta')!r}.",
            )
            for candidate in ad_candidates:
                media = self.store.inspect_media(candidate.ad.get("media_path"))
                if media:
                    appearance = [
                        f"{asset['path']}: {asset['appearance']['tone']} foreground "
                        f"(dark {asset['appearance']['dark_share']:.1%}, "
                        f"light {asset['appearance']['light_share']:.1%})"
                        for asset in media.get("assets", [])
                        if asset.get("appearance")
                    ]
                    add(
                        candidate.ad["ad_id"] + ":media",
                        f"Read local asset {media['path']} ({media['format']}, {media['bytes_read']} bytes"
                        + (f", {media['width_px']}x{media['height_px']}" if "width_px" in media else "")
                        + (f", {media['duration_seconds']} seconds" if "duration_seconds" in media else "")
                        + ")."
                        + (
                            " Sampled image-pixel appearance: " + "; ".join(appearance)
                            + ". Tone is a coarse pixel statistic, not product or logo recognition."
                            if appearance
                            else " No frame-level video-scene interpretation is available."
                        ),
                    )
                _, applicable_limits = self._effective_cap(
                    request,
                    candidate.scope,
                    candidate.ad["ad_id"],
                    float(request["budget_usd"]),
                )
                for limit in applicable_limits:
                    add(
                        limit["limit_id"],
                        f"Effective ad/placement spend limit through {request['as_of']}: "
                        f"max spend ${limit.get('max_spend_usd')}; {limit.get('reason') or 'approval record'}.",
                    )
                for delivery in candidate.deliveries:
                    add(
                        delivery["delivery_id"],
                        f"Historical delivery for {candidate.ad['ad_id']} in {scope_map[candidate.scope['scope_id']]['region']}: "
                        f"{delivery['delivery_date']}, spend ${float(delivery.get('spend_usd') or 0):.2f}, "
                        f"{delivery.get('impressions') or 0} impressions and {delivery.get('clicks') or 0} clicks.",
                    )
                    for table, metric_key in (
                        ("outcomes_by_delivery", "event"),
                        ("secondaries_by_delivery", "metric"),
                    ):
                        reports = getattr(self.store, table).get(delivery["delivery_id"], [])
                        target = request["success_event"] if table == "outcomes_by_delivery" else request["secondary_metric"]
                        matching = [
                            row for row in reports
                            if row.get(metric_key) == target and row.get("reported_on", "") <= request["as_of"]
                        ]
                        report = _latest(matching, "reported_on")
                        if report:
                            detail = (
                                f"Outcome count={report.get('count')} for {target}, reported {report.get('reported_on')}."
                                if table == "outcomes_by_delivery"
                                else f"{target}: {report.get('numerator')} / {report.get('denominator')} reviewed; reported {report.get('reported_on')}."
                            )
                            add(report["report_id"], detail)
                for test in self.store.tests_by_delivery.get(delivery["delivery_id"], []):
                    if test.get("reported_on", "") <= request["as_of"]:
                        add(
                            test["comparison_id"],
                            f"Completed comparison assignment, arm {test['arm_id']}: "
                            f"changed={test.get('changed_element') or 'not recorded'}; "
                            f"held fixed={test.get('held_fixed') or 'not recorded'}; "
                            f"reported {test.get('reported_on')}.",
                        )
                for segment in self.store.segments_by_delivery.get(delivery["delivery_id"], []):
                    if segment.get("reported_on", "") <= request["as_of"]:
                        add(
                            segment["segment_report_id"],
                            f"Video segment {segment['segment_start_ms']}–{segment['segment_end_ms']} ms: "
                            f"{segment.get('playbacks_at_start')} playbacks at start, "
                            f"{segment.get('cta_clicks')} CTA clicks.",
                        )
        return refs

    def _completed_comparisons(
        self, request: dict[str, str], candidates: list[Candidate]
    ) -> list[dict[str, Any]]:
        cutoff = request["as_of"]
        delivery_candidate: dict[str, tuple[dict[str, Any], Candidate]] = {}
        for candidate in candidates:
            for delivery in candidate.deliveries:
                delivery_candidate[delivery["delivery_id"]] = (delivery, candidate)
        grouped: dict[str, list[tuple[dict[str, Any], dict[str, Any], Candidate]]] = defaultdict(list)
        for delivery_id, (delivery, candidate) in delivery_candidate.items():
            for test in self.store.tests_by_delivery.get(delivery_id, []):
                if test.get("reported_on", "") <= cutoff:
                    grouped[test["comparison_id"]].append((test, delivery, candidate))

        comparisons = []
        for comparison_id, rows in sorted(grouped.items()):
            arm_records: dict[str, list[tuple[dict[str, Any], dict[str, Any], Candidate]]] = defaultdict(list)
            for test, delivery, candidate in rows:
                arm_records[test["arm_id"]].append((test, delivery, candidate))
            if len(arm_records) < 2:
                continue
            first_test = rows[0][0]
            finding_parts = []
            arm_names = []
            arm_summaries: list[dict[str, Any]] = []
            for arm_id, arm_rows in sorted(arm_records.items()):
                arm_names.append(arm_id)
                spends = sum(float(delivery.get("spend_usd") or 0) for _, delivery, _ in arm_rows)
                clicks_total = sum(int(delivery.get("clicks") or 0) for _, delivery, _ in arm_rows)
                impressions_total = sum(int(delivery.get("impressions") or 0) for _, delivery, _ in arm_rows)
                trials = clicks_total if clicks_total > 0 else impressions_total
                arm_metrics = [
                    (delivery, candidate, self._metric_reports([delivery], request))
                    for _, delivery, candidate in arm_rows
                ]
                outcome_values = [
                    values[0] for _, _, values in arm_metrics
                ]
                if all(
                    values[0] is not None and values[1] == "confirmed"
                    for _, _, values in arm_metrics
                ):
                    outcomes = sum(int(value or 0) for value in outcome_values)
                    outcome_status = "confirmed"
                else:
                    outcomes = None
                    outcome_status = "pending_or_unavailable"
                secondary_numerators = [
                    values[3] for _, _, values in arm_metrics
                ]
                secondary_denominators = [
                    values[4] for _, _, values in arm_metrics
                ]
                if (
                    all(values[5] == "confirmed" for _, _, values in arm_metrics)
                    and all(value is not None for value in secondary_numerators + secondary_denominators)
                    and sum(int(value or 0) for value in secondary_denominators) > 0
                ):
                    rate = sum(secondary_numerators) / sum(secondary_denominators) * 100
                    meets = rate <= float(request["secondary_limit_pct"]) if request["secondary_operator"] == "<=" else rate >= float(request["secondary_limit_pct"])
                    secondary_counts = (
                        f"{sum(secondary_numerators)} / {sum(secondary_denominators)}"
                    )
                else:
                    rate, meets, secondary_counts = None, None, None
                arm_net_value = None
                if request["objective"] == "net_value" and outcomes is not None:
                    contributions = [candidate.unit_value for _, candidate, _ in arm_metrics]
                    if all(value is not None for value in contributions):
                        arm_net_value = _number(
                            sum(
                                int(values[0] or 0) * float(candidate.unit_value or 0)
                                for _, candidate, values in arm_metrics
                            )
                            - spends
                        )
                arm_summaries.append(
                    {
                        "arm_id": arm_id,
                        "spend_usd": _number(spends),
                        "impressions": impressions_total,
                        "clicks": clicks_total,
                        "trials": max(trials, outcomes or 0),
                        "outcomes": outcomes,
                        "outcome_status": outcome_status,
                        "cost_per_outcome": _number(spends / outcomes) if outcomes else None,
                        "net_value_usd": arm_net_value,
                        "secondary_rate_pct": _number(rate) if rate is not None else None,
                        "secondary_pass": meets,
                    }
                )
                if outcomes is None:
                    finding_parts.append(
                        f"{arm_id}: spend ${spends:.2f}; qualifying outcome result unavailable by cutoff"
                    )
                else:
                    if request["objective"] == "net_value":
                        contributions = [
                            candidate.unit_value
                            for _, candidate, _ in arm_metrics
                        ]
                        if all(value is not None for value in contributions):
                            contribution_total = sum(
                                int(values[0] or 0) * float(candidate.unit_value or 0)
                                for _, candidate, values in arm_metrics
                            )
                            primary_value = (
                                f"net value ${contribution_total - spends:.2f} "
                                f"from {outcomes} qualifying outcomes"
                            )
                        else:
                            primary_value = f"{outcomes} qualifying outcomes; contribution value unavailable"
                    elif request["objective"] == "max_confirmed_outcomes":
                        primary_value = f"{outcomes} confirmed qualifying outcomes"
                    else:
                        cpa = spends / outcomes if outcomes else None
                        primary_value = f"{outcomes} qualifying outcomes"
                        if cpa is not None:
                            primary_value += f" at ${cpa:.2f} per outcome"
                    secondary_value = (
                        f"; {request['secondary_metric']}={rate:.2f}% "
                        f"({secondary_counts}; {'passes' if meets else 'fails'} "
                        f"{request['secondary_operator']} {request['secondary_limit_pct']}%)"
                        if rate is not None
                        else f"; {request['secondary_metric']} unavailable"
                    )
                    finding_parts.append(f"{arm_id}: spend ${spends:.2f}; {primary_value}{secondary_value}")
            held_fixed_raw = first_test.get("held_fixed") or ""
            changed_raw = first_test.get("changed_element") or ""
            analysis = analyze_completed_experiment(
                comparison_id, arm_records, arm_summaries, policy=self.experiment_policy
            )
            comparisons.append(
                {
                    "status": "analyzed",
                    "comparison_id": comparison_id,
                    "cutoff_as_of": cutoff,
                    "arms": arm_names,
                    "varied": [changed_raw[:500]] if changed_raw else [],
                    "held_fixed": [held_fixed_raw[:500]] if held_fixed_raw else [],
                    "finding": " ".join(finding_parts),
                    "arm_results": arm_summaries,
                    "design_validation": analysis["design_validation"],
                    "statistical_test": analysis["statistical_test"],
                    "bayesian_comparison": analysis["bayesian_comparison"],
                    "experiment_decision": analysis["decision"],
                }
            )
        valid_indices = [
            idx
            for idx, comp in enumerate(comparisons)
            if (comp.get("statistical_test") or {}).get("p_value") is not None
        ]
        if valid_indices:
            raw_ps = [float(comparisons[idx]["statistical_test"]["p_value"]) for idx in valid_indices]
            adjusted_ps = holm_bonferroni_adjust(raw_ps)
            for idx, adj_p in zip(valid_indices, adjusted_ps):
                comparisons[idx]["statistical_test"]["holm_adjusted_p_value"] = round(adj_p, 6)
        return comparisons

    def _test_slot_options(
        self, request: dict[str, str], basis: Candidate, available_budget: float
    ) -> list[dict[str, Any]]:
        _, active_limits = self._effective_cap(
            request, basis.scope, basis.ad["ad_id"], float(request["budget_usd"])
        )
        if not active_limits:
            return []
        reason = active_limits[0].get("reason") or ""

        review_match = re.search(
            r"\ballow\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
            r"\s+(?:more\s+)?days?\s+after delivery\b",
            reason,
            re.I,
        )
        number_words = {
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "six": 6,
            "seven": 7,
            "eight": 8,
            "nine": 9,
            "ten": 10,
        }
        review_days = None
        if review_match:
            token = review_match.group(1).casefold()
            review_days = int(token) if token.isdigit() else number_words[token]

        year = int(request["as_of"][:4])
        start_match = re.search(
            r"\b(?:test slot\s+(?:is\s+)?|start(?:s)?(?: date)?(?: is| on)?\s+)"
            r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})\b",
            reason,
            re.I,
        )
        start_date = None
        if start_match:
            try:
                start_date = datetime.strptime(
                    f"{start_match.group(1)} {start_match.group(2)} {year}",
                    "%B %d %Y",
                ).date()
            except ValueError:
                start_date = None

        deadlines = []
        structured_deadline = _date(request.get("decision_deadline"))
        if structured_deadline:
            deadlines.append(structured_deadline)
        month_pattern = (
            r"\b(?:by|deadline|readout)\s+"
            r"(January|February|March|April|May|June|July|August|September|October|November|December)"
            r"\s+(\d{1,2})\b"
        )
        for month, day in re.findall(month_pattern, request.get("question", ""), re.I):
            try:
                deadlines.append(datetime.strptime(f"{month} {day} {year}", "%B %d %Y").date())
            except ValueError:
                continue
        deadline = min(deadlines) if deadlines else None

        quote_matches = list(
            re.finditer(
                r"\b([A-Z][A-Za-z0-9_-]*)\s+costs?\s+\$\s*([\d,]+(?:\.\d+)?)\s+total\b",
                reason,
                re.I,
            )
        )
        quote_specs: list[tuple[str, float, str]] = []
        for index, match in enumerate(quote_matches):
            end = quote_matches[index + 1].start() if index + 1 < len(quote_matches) else len(reason)
            quote_specs.append(
                (match.group(1), float(match.group(2).replace(",", "")), reason[match.end():end])
            )

        if not quote_specs:
            per_arm = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s+for each arm\b", reason, re.I)
            if per_arm:
                setup = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s+(?:once|one[- ]time)\b", reason, re.I)
                total = (
                    2 * float(per_arm.group(1).replace(",", ""))
                    + (float(setup.group(1).replace(",", "")) if setup else 0.0)
                )
                quote_specs.append(("Quoted test", total, reason))

        options = []
        for name, cost, details in quote_specs:
            minimum_match = re.search(
                r"\bneeds?\s+(\d+)(?:\s+assigned users)?\s+per arm\b"
                r"|\beach arm must book\s+(\d+)\s+distinct eligible recipients\b",
                details,
                re.I,
            )
            minimum = (
                int(next(value for value in minimum_match.groups() if value))
                if minimum_match
                else None
            )
            available_match = re.search(
                r"\b(?:has|with)\s+(\d+)\s+"
                r"(?:approved unique users|available|distinct eligible recipients)\s+per arm\b",
                details,
                re.I,
            )
            available_per_arm = int(available_match.group(1)) if available_match else None
            rate_match = re.search(
                r"\b(?:delivers|can deliver)\s+(\d+)\s+per arm per day\b"
                r"|\b(\d+)\s+assigned per arm per day\b",
                details,
                re.I,
            )
            daily_rate = (
                int(next(value for value in rate_match.groups() if value))
                if rate_match
                else None
            )

            population_ok = (
                minimum is not None
                and available_per_arm is not None
                and available_per_arm >= minimum
            )
            delivery_days = (
                math.ceil(minimum / daily_rate)
                if population_ok and minimum is not None and daily_rate
                else None
            )
            result_date = (
                start_date + timedelta(days=delivery_days + review_days)
                if start_date and delivery_days is not None and review_days is not None
                else None
            )
            fits_deadline = result_date <= deadline if result_date and deadline else None
            fits_budget = cost <= available_budget + 0.001
            feasible = bool(population_ok and fits_budget and fits_deadline is True)
            reasons = []
            if not population_ok:
                reasons.append(
                    f"requires {minimum if minimum is not None else 'an unknown number of'} "
                    f"users per arm; {available_per_arm if available_per_arm is not None else 'available'} available"
                )
            if not fits_budget:
                reasons.append(
                    f"cost ${cost:.2f} exceeds ${available_budget:.2f} left after rollout"
                )
            if fits_deadline is False:
                reasons.append(
                    f"readout {result_date.isoformat()} is after {deadline.isoformat()}"
                )
            elif fits_deadline is None:
                reasons.append("start, delivery, review, or deadline timing is not fully evidenced")
            options.append(
                {
                    "name": name,
                    "minimum_users_per_arm": minimum,
                    "available_users_per_arm": available_per_arm,
                    "daily_delivery_per_arm": daily_rate,
                    "delivery_days": delivery_days,
                    "review_days": review_days,
                    "estimated_cost_usd": _number(cost),
                    "available_for_test_usd": _number(available_budget),
                    "fits_budget": fits_budget,
                    "start_date": start_date.isoformat() if start_date else None,
                    "estimated_result_date": result_date.isoformat() if result_date else None,
                    "deadline": deadline.isoformat() if deadline else None,
                    "fits_deadline": fits_deadline,
                    "feasible": feasible,
                    "reasons_not_feasible": reasons,
                }
            )

        if len(options) > 1:
            choose_largest = bool(
                re.search(r"\b(?:largest|larger sample|larger slot)\b", request["question"], re.I)
            )
            feasible_options = [option for option in options if option["feasible"]]
            if feasible_options:
                chosen = max(
                    feasible_options,
                    key=lambda option: (
                        option["minimum_users_per_arm"] or 0
                        if choose_largest
                        else -option["estimated_cost_usd"],
                        option["name"],
                    ),
                )
                chosen["selected"] = True
        elif options:
            options[0]["selected"] = options[0]["feasible"]
        return options

    def _proposed_comparison(
        self, request: dict[str, str], candidates: list[Candidate], allocations: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        question = request["question"]
        asks_test = bool(
            re.search(r"\b(test|a/b|compare|comparison|creative edit|opening-shot|opening shot|variant)\b", question, re.I)
        )
        if not asks_test or not candidates:
            return None
        selected_ids = {row["ad_variant_id"] for row in allocations}
        viable = [c for c in candidates if c.secondary_pass is True and c.outcomes is not None]
        viable.sort(key=lambda c: (c.score, c.ad["ad_id"], c.scope["scope_id"]), reverse=True)
        selected = [c for c in viable if c.ad["ad_id"] in selected_ids]
        basis = selected[0] if selected else (viable[0] if viable else candidates[0])

        arm_control = "current creative"
        arm_treatment = "revised creative"
        varied = ["one creative element requested by the client"]
        held_fixed = ["eligible audience", "market", "platform and placement", "offer", "measurement window"]
        element = "creative element"
        if re.search(r"\b(opening|first scene|opening-shot|opening shot)\b", question, re.I):
            element = "video opening"
            varied = ["opening scene only"]
        elif re.search(r"\b(copy|headline|message|line of text)\b", question, re.I):
            element = "copy or headline"
            varied = ["the requested copy change only"]

        selected_creative = self.store.ads_by_id[basis.ad["ad_id"]]
        media = self.store.inspect_media(selected_creative.get("media_path"))
        segment_records = []
        for delivery in basis.deliveries:
            segment_records.extend(
                row for row in self.store.segments_by_delivery.get(delivery["delivery_id"], [])
                if row.get("reported_on", "") <= request["as_of"]
            )
        if segment_records:
            segment = max(
                segment_records,
                key=lambda row: (
                    float(row.get("cta_clicks") or 0) / max(float(row.get("playbacks_at_start") or 0), 1),
                    row.get("cta_clicks") or 0,
                ),
            )
            start = int(segment["segment_start_ms"])
            end = int(segment["segment_end_ms"])
            reference = f"{start // 60000:02d}:{(start // 1000) % 60:02d}–{end // 60000:02d}:{(end // 1000) % 60:02d}"
            arm_treatment = f"current ad with the {reference} segment moved to the opening"
        else:
            reference = selected_creative.get("ad_copy") or media.get("path") if media else selected_creative.get("ad_copy")
            if not reference:
                reference = "Current creative catalog entry"
            arm_treatment = "current creative with the requested single-element edit"

        comparison: dict[str, Any] = {
            "status": "proposed",
            "comparison_id": None,
            "arms": [arm_control, arm_treatment],
            "varied": varied,
            "held_fixed": held_fixed,
            "decision_rule": (
                f"Adopt the revised creative only if it improves {request['objective']} on "
                f"{request['success_event']} and its {request['secondary_metric']} satisfies "
                f"{request['secondary_operator']} {request['secondary_limit_pct']}% after both arms settle."
            ),
        }
        rollout = sum(item["allocation_usd"] for item in allocations)
        available = max(0.0, float(request["budget_usd"]) - rollout)
        comparison["available_for_test_usd"] = _number(available)

        slot_basis = basis
        quoted_candidates = []
        for candidate in candidates:
            _, limits = self._effective_cap(
                request, candidate.scope, candidate.ad["ad_id"], float(request["budget_usd"])
            )
            reason = (limits[0].get("reason") or "") if limits else ""
            if re.search(
                r"\b(?:costs?\s+\$\s*[\d,]+(?:\.\d+)?\s+total|\$\s*[\d,]+(?:\.\d+)?\s+for each arm)\b",
                reason,
                re.I,
            ):
                quoted_candidates.append((candidate, reason))
        region_matches = [
            item for item in quoted_candidates
            if item[0].scope.get("region", "").casefold() in question.casefold()
        ]
        if region_matches:
            slot_basis = region_matches[0][0]
        elif quoted_candidates:
            slot_basis = quoted_candidates[0][0]

        test_options = self._test_slot_options(request, slot_basis, available)
        if test_options:
            comparison["test_options"] = test_options
            selected_slot = next(
                (option for option in test_options if option.get("selected")),
                None,
            )
            comparison["selected_test_slot"] = (
                selected_slot["name"] if selected_slot else None
            )
            summary_option = selected_slot or min(
                test_options, key=lambda option: option["estimated_cost_usd"]
            )
            comparison["estimated_cost_usd"] = summary_option["estimated_cost_usd"]
            comparison["fits_budget"] = any(option["fits_budget"] for option in test_options)
            comparison["fits_deadline"] = any(
                option["fits_deadline"] is True for option in test_options
            )
            comparison["estimated_result_date"] = summary_option["estimated_result_date"]
            year = int(request["as_of"][:4])
            structured_deadline = _date(request.get("decision_deadline"))
            question_deadlines = []
            for month_name, day in re.findall(
                r"\b(?:by|deadline|readout)\s+"
                r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                r"\s+(\d{1,2})\b",
                request.get("question", ""),
                re.I,
            ):
                try:
                    question_deadlines.append(
                        datetime.strptime(f"{month_name} {day} {year}", "%B %d %Y").date()
                    )
                except ValueError:
                    continue
            if structured_deadline and any(
                value != structured_deadline for value in question_deadlines
            ):
                if question_deadlines:
                    comparison["deadline_conflict"] = {
                        "structured_deadline": structured_deadline.isoformat(),
                        "question_deadline": min(question_deadlines).isoformat(),
                        "decision_basis": "the earlier deadline is used",
                    }
            if selected_slot:
                comparison["slot_selection_explanation"] = (
                    f"Selected {selected_slot['name']} as the largest feasible sample "
                    "that fits the remaining budget and readout deadline."
                )
            else:
                comparison["slot_selection_explanation"] = (
                    "No quoted slot meets the audience, remaining-budget, and readout-deadline requirements."
                )
        total_clicks = sum(int(d.get("clicks") or 0) for d in basis.deliveries)
        if basis.outcomes is not None and total_clicks > 0 and 0 < basis.outcomes < total_clicks:
            baseline_rate = basis.outcomes / total_clicks
            mde = min(0.05, max(0.01, (1.0 - baseline_rate) * 0.25))
            if baseline_rate + mde < 1.0:
                sample_est = required_sample_size_per_arm(baseline_rate, mde)
                comparison["sample_size_estimate"] = sample_est
                daily_clicks = max(1.0, total_clicks / max(len(basis.deliveries), 1))
                comparison["duration_estimate"] = estimate_experiment_duration(
                    sample_est["required_per_arm"],
                    daily_traffic_per_arm=daily_clicks,
                )
        return comparison

    def _creative_recommendations(
        self, request: dict[str, str], candidates: list[Candidate], allocations: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not re.search(
            r"\b(creative edit|test|opening|first scene|new creative|what to change|what to keep|"
            r"artwork|CTA|sign[- ]off|approval)\b",
            request["question"],
            re.I,
        ):
            return []
        allocated_ids = {row["ad_variant_id"] for row in allocations}
        viable = [candidate for candidate in candidates if candidate.ad["ad_id"] in allocated_ids]
        if not viable:
            viable = [candidate for candidate in candidates if candidate.secondary_pass is True]
        if not viable:
            return []
        viable.sort(key=lambda c: (c.score, c.ad["ad_id"]), reverse=True)
        candidate = viable[0]
        ad = candidate.ad
        _, active_limits = self._effective_cap(
            request, candidate.scope, ad["ad_id"], float(request["budget_usd"])
        )
        if active_limits:
            reason = active_limits[0].get("reason") or ""
            required_tone = _required_image_tone(reason)
            if required_tone:
                media = self.store.inspect_media(ad.get("media_path"))
                assets = (media or {}).get("assets", [])
                descriptions = [
                    f"{asset['path']} ({(asset.get('appearance') or {}).get('tone', 'unclear')} foreground)"
                    for asset in assets
                    if asset.get("format") in {"jpg", "jpeg", "png"}
                ]
                return [
                    {
                        "ad_variant_id": ad["ad_id"],
                        "element": "approved delivered image",
                        "reference": (
                            f"Signed clearance {active_limits[0]['limit_id']}: {reason} "
                            f"Local pixel-tone check: {'; '.join(descriptions) or 'no decodable still'}."
                        ),
                        "proposed_change": (
                            f"Keep the delivered image asset with a {required_tone} foreground and its signed "
                            "product treatment; do not substitute the mismatched SKU. Keep the actual product/logo "
                            "sign-off as a publication QA gate."
                        ),
                        "reason": (
                            "The delivered image's coarse pixel tone matches the active signed handoff; "
                            "the pixel check does not identify product shape or logo."
                        ),
                        "source_id": active_limits[0]["limit_id"],
                    }
                ]
            required_language = _required_copy_language(reason)
            if required_language:
                return [
                    {
                        "ad_variant_id": ad["ad_id"],
                        "element": f"{required_language} body copy",
                        "reference": f"Signed clearance {active_limits[0]['limit_id']}: {reason}",
                        "proposed_change": (
                            f"Keep the offer explanation in {required_language} body copy and the button as served; "
                            "test one benefit line in that same language without changing the offer or CTA."
                        ),
                        "reason": "The current signed placement handoff limits the approved body-copy language.",
                        "source_id": active_limits[0]["limit_id"],
                    }
                ]
            if re.search(r"\bapply the limit to the footage that actually played\b", reason, re.I):
                played_segments = [
                    segment
                    for delivery in candidate.deliveries
                    for segment in self.store.segments_by_delivery.get(delivery["delivery_id"], [])
                    if segment.get("reported_on", "") <= request["as_of"]
                ]
                segment_detail = "; ".join(
                    f"{int(segment['segment_start_ms'])}–{int(segment['segment_end_ms'])} ms "
                    f"({segment.get('playbacks_at_start')} starts)"
                    for segment in played_segments
                ) or "no cutoff-valid segment reports"
                return [
                    {
                        "ad_variant_id": ad["ad_id"],
                        "element": "verified video playback",
                        "reference": (
                            f"Signed clearance {active_limits[0]['limit_id']}: {reason} "
                            f"Observed playback windows: {segment_detail}."
                        ),
                        "proposed_change": (
                            "Do not release budget until a frame-level review links the served playback window "
                            "to the required scene. Then test one edit while retaining the approved scene, "
                            "audience, placement, offer, and CTA."
                        ),
                        "reason": (
                            "Segment playback counts identify timestamps but do not establish which required "
                            "scene is visible; the current evidence is insufficient to clear this footage."
                        ),
                        "source_id": active_limits[0]["limit_id"],
                    }
                ]
            crop_match = re.search(
                r"\btop\s+(\d+(?:\.\d+)?)%\s+of\s+its\s+height\b", reason, re.I
            )
            if crop_match:
                percentage = crop_match.group(1)
                return [
                    {
                        "ad_variant_id": ad["ad_id"],
                        "element": "image crop and storefront address",
                        "reference": f"Signed clearance {active_limits[0]['limit_id']}: {reason}",
                        "proposed_change": (
                            f"Use only the cleared top {percentage}% of the source image; "
                            "keep the supplied local-market caption and CTA unchanged, and exclude artwork "
                            "showing another store's address."
                        ),
                        "reason": "The current signed placement clearance explicitly limits the approved image render.",
                        "source_id": active_limits[0]["limit_id"],
                    }
                ]
            dimensions = re.search(
                r"\bartwork must explicitly use\s+(.+?)\s+as the dimensions\b", reason, re.I
            )
            destination = re.search(r"\bdestination requires\s+([^.;]+)", reason, re.I)
            if dimensions or destination:
                required_dimensions = dimensions.group(1).strip() if dimensions else "the signed dimensions"
                required_destination = destination.group(1).strip() if destination else ad.get("cta") or "the approved CTA"
                cta_matches = (ad.get("cta") or "").strip().casefold() == required_destination.casefold()
                return [
                    {
                        "ad_variant_id": ad["ad_id"],
                        "element": "approved artwork and destination",
                        "reference": (
                            f"{active_limits[0]['limit_id']}: artwork must use {required_dimensions}; "
                            f"required destination is {required_destination}. "
                            f"Current catalog CTA: {ad.get('cta') or 'not recorded'}."
                        ),
                        "proposed_change": (
                            f"Keep artwork that explicitly shows {required_dimensions} and route to "
                            f"{required_destination}; do not substitute the ownership-awareness artwork or a different CTA."
                            if cta_matches
                            else f"Do not book this version until its destination uses the approved {required_destination} CTA."
                        ),
                        "reason": (
                            "The current sign-off is limited to this artwork concept and destination."
                        ),
                        "source_id": active_limits[0]["limit_id"],
                    }
                ]
        segments = []
        for delivery in candidate.deliveries:
            segments.extend(
                row for row in self.store.segments_by_delivery.get(delivery["delivery_id"], [])
                if row.get("reported_on", "") <= request["as_of"]
            )
        if segments and re.search(r"\b(video|opening|scene|shot)\b", request["question"], re.I):
            segment = max(
                segments,
                key=lambda row: (
                    float(row.get("cta_clicks") or 0) / max(float(row.get("playbacks_at_start") or 0), 1),
                    row.get("cta_clicks") or 0,
                ),
            )
            start = int(segment["segment_start_ms"])
            end = int(segment["segment_end_ms"])
            reference = f"{start // 60000:02d}:{(start // 1000) % 60:02d}–{end // 60000:02d}:{(end // 1000) % 60:02d}"
            return [
                {
                    "ad_variant_id": ad["ad_id"],
                    "element": "video opening",
                    "reference": reference,
                    "proposed_change": "Test moving this observed segment into the opening; verify the exact scene in the local asset before publishing.",
                    "reason": f"The segment has the strongest observed CTA clicks per playback-start among the reported segments; validate the edit on the qualifying outcome and protected metric.",
                    "source_id": next(
                        (row["segment_report_id"] for row in segments if row is segment),
                        segments[0]["segment_report_id"],
                    ),
                }
            ]
        copy = ad.get("ad_copy") or ""
        detail = f'Current copy: "{copy[:220]}"' if copy else f"Current CTA: {ad.get('cta') or 'not recorded'}"
        return [
            {
                "ad_variant_id": ad["ad_id"],
                "element": "copy and offer framing",
                "reference": detail,
                "proposed_change": (
                    "Test one explicit qualifying-criteria cue before the CTA, while retaining the current offer and CTA; "
                    "do not claim a lift until a controlled test settles."
                ),
                "reason": f"The requested change should help screen for {request['success_event']}; confirm any impact on {request['secondary_metric']} before scaling.",
                "source_id": ad["ad_id"],
            }
        ]

    def _ranked_allocate(
        self,
        request: dict[str, str],
        scopes: list[dict[str, Any]],
        safe: list[Candidate],
    ) -> tuple[list[dict[str, Any]], list[Candidate], float]:
        remaining = round(float(request["budget_usd"]), 2)
        scope_remaining: dict[str, float] = {}
        for scope in scopes:
            cap = _as_float(scope.get("max_spend_usd"), remaining)
            scope_remaining[scope["scope_id"]] = max(
                0.0, cap if cap is not None else remaining
            )
        allocations = []
        selected: list[Candidate] = []
        for candidate in safe:
            available = min(
                remaining,
                candidate.cap,
                scope_remaining.get(candidate.scope["scope_id"], remaining),
            )
            amount = math.floor((available + 1e-9) * 100) / 100
            if amount <= 0:
                continue
            allocations.append(
                {
                    "ad_variant_id": candidate.ad["ad_id"],
                    "scope": {"scope_id": candidate.scope["scope_id"]},
                    "allocation_usd": _number(amount),
                }
            )
            selected.append(candidate)
            remaining = round(remaining - amount, 2)
            scope_remaining[candidate.scope["scope_id"]] = round(
                scope_remaining[candidate.scope["scope_id"]] - amount, 2
            )
            if candidate.full_budget_alternative:
                break
            if remaining <= 0:
                break
        return allocations, selected, remaining

    def _optimization_segments(
        self, request: dict[str, str], safe: list[Candidate]
    ) -> tuple[list[SpendSegment], str | None]:
        segments: list[SpendSegment] = []
        for candidate in safe:
            deliveries = sorted(
                candidate.deliveries,
                key=lambda delivery: (
                    delivery.get("delivery_date", ""),
                    delivery.get("delivery_id", ""),
                ),
            )
            if not deliveries:
                return [], f"{candidate.key} has no delivery-level response evidence."
            for delivery in deliveries:
                (
                    outcomes,
                    outcome_status,
                    _,
                    secondary_numerator,
                    secondary_denominator,
                    secondary_status,
                    secondary_pass,
                ) = self._metric_reports([delivery], request)
                spend = float(delivery.get("spend_usd") or 0)
                _, _, secondary_confidence_pass = self._candidate_uncertainty(
                    request,
                    [delivery],
                    spend,
                    outcomes,
                    outcome_status,
                    secondary_numerator,
                    secondary_denominator,
                    secondary_status,
                )
                if (
                    outcomes is None
                    or outcome_status != "confirmed"
                    or secondary_status != "confirmed"
                    or secondary_pass is not True
                    or (
                        self.confidence_policy.require_secondary_interval_pass
                        and secondary_confidence_pass is not True
                    )
                    or spend <= 0
                ):
                    return (
                        [],
                        f"{delivery['delivery_id']} lacks confirmed per-delivery primary "
                        "and confidence-bounded protected-metric support.",
                    )
                segments.append(
                    SpendSegment(
                        candidate_key=candidate.key,
                        scope_id=candidate.scope["scope_id"],
                        max_spend_usd=min(spend, candidate.cap),
                        outcomes_per_dollar=outcomes / spend,
                        unit_value_usd=candidate.unit_value,
                        source_id=delivery["delivery_id"],
                    )
                )
        return segments, None

    @staticmethod
    def _allocation_estimates(
        allocations: list[dict[str, Any]],
        candidates: list[Candidate],
        segments: list[SpendSegment] | None = None,
    ) -> dict[str, float | bool | None]:
        allocation_by_key: dict[tuple[str, str], float] = defaultdict(float)
        for allocation in allocations:
            allocation_by_key[
                (allocation["ad_variant_id"], allocation["scope"]["scope_id"])
            ] += float(allocation["allocation_usd"])
        if segments is not None:
            return estimate_segment_allocations(segments, allocation_by_key)

        candidate_by_key = {candidate.key: candidate for candidate in candidates}
        estimated_outcomes = 0.0
        estimated_net_value = 0.0
        net_value_available = True
        allocated = 0.0
        within_historical_spend_support = True
        for key, amount in allocation_by_key.items():
            candidate = candidate_by_key[key]
            rate = candidate.outcomes / candidate.spend if candidate.outcomes is not None and candidate.spend > 0 else 0.0
            estimated_outcomes += amount * rate
            allocated += amount
            within_historical_spend_support = (
                within_historical_spend_support and amount <= candidate.spend + 0.01
            )
            if candidate.unit_value is None:
                net_value_available = False
            else:
                estimated_net_value += amount * (rate * candidate.unit_value - 1.0)
        return {
            "allocated_usd": round(allocated, 2),
            "estimated_outcomes": round(estimated_outcomes, 4),
            "estimated_net_value_usd": (
                round(estimated_net_value, 2) if net_value_available else None
            ),
            "within_historical_spend_support": within_historical_spend_support,
        }

    def plan(self, request: dict[str, str]) -> tuple[dict[str, str], dict[str, Any]]:
        brief = self.store.get_brief(request["campaign_id"])
        scopes = self.store.get_scopes(request["case_id"])
        config = parse_campaign_config(request, scopes, brief)
        if config.review_required:
            return self._review_required_plan(request, config)
        scope_ids = {row["scope_id"] for row in scopes}
        deliveries = self.store.get_performance(scope_ids, request["campaign_id"], request["as_of"])
        candidates = self._build_candidates(request, scopes, deliveries)
        minimum = self._minimum_outcomes(request["question"])
        safe = [
            candidate
            for candidate in candidates
            if candidate.secondary_pass is True
            and (
                not self.confidence_policy.require_secondary_interval_pass
                or candidate.secondary_confidence_pass is True
            )
            and candidate.outcomes is not None
            and candidate.outcome_status == "confirmed"
            and candidate.cap > 0
            and self._creative_approval_passes(request, candidate.scope, candidate.ad)
            and (minimum is None or candidate.outcomes >= minimum)
            and (request["objective"] != "net_value" or candidate.unit_value is not None)
            and (request["objective"] != "net_value" or candidate.score > 0)
        ]

        if self.advisor:
            model_order, model_usage = self.advisor.rerank(request, safe, self.store)
        else:
            model_order, model_usage = [], {
                "provider": "none",
                "name": "local evidence-based planner",
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "estimated_cost_usd": 0.0,
            }
        if request["objective"] == "cost_per_outcome":
            safe.sort(
                key=lambda c: (
                    -(c.outcomes / c.spend) if c.spend > 0 and c.outcomes else math.inf,
                    model_order.index(c.key) if c.key in model_order else len(model_order),
                    c.ad["ad_id"],
                    c.scope["scope_id"],
                )
            )
        else:
            safe.sort(
                key=lambda c: (
                    -c.score,
                    model_order.index(c.key) if c.key in model_order else len(model_order),
                    c.ad["ad_id"],
                    c.scope["scope_id"],
                )
            )

        ranked_allocations, _, ranked_remaining = self._ranked_allocate(
            request, scopes, safe
        )
        ranked_metrics = self._allocation_estimates(ranked_allocations, safe)
        allocations = ranked_allocations
        selected = [
            candidate
            for candidate in safe
            if any(
                allocation["ad_variant_id"] == candidate.ad["ad_id"]
                and allocation["scope"]["scope_id"] == candidate.scope["scope_id"]
                for allocation in allocations
            )
        ]
        remaining = ranked_remaining
        optimization = {
            "status": "not_applicable",
            "method": "ranked_fallback",
            "objective": request["objective"],
            "message": "The ranked allocation remains in use for this request.",
            "runtime_ms": 0.0,
            "segment_count": 0,
            "ranked_baseline": ranked_metrics,
        }
        if self._is_full_budget_alternative(request):
            optimization["status"] = "special_request_fallback"
            optimization["message"] = (
                "Full-budget alternatives require discrete reservation and whole-outcome "
                "comparisons, so the existing safe allocator is retained."
            )
        elif safe:
            segments, segment_error = self._optimization_segments(request, safe)
            if segment_error:
                optimization["status"] = "ranked_fallback"
                optimization["message"] = segment_error
            else:
                ranked_metrics = self._allocation_estimates(
                    ranked_allocations, safe, segments
                )
                optimization["ranked_baseline"] = ranked_metrics
                candidate_caps = {candidate.key: candidate.cap for candidate in safe}
                scope_caps = {
                    scope["scope_id"]: (
                        _as_float(scope.get("max_spend_usd"), float(request["budget_usd"]))
                        or 0.0
                    )
                    for scope in scopes
                }
                result = optimize_budget(
                    segments,
                    float(request["budget_usd"]),
                    candidate_caps,
                    scope_caps,
                    request["objective"],
                )
                optimization.update(
                    {
                        "status": result.status,
                        "method": "scipy.optimize.linprog",
                        "message": result.message,
                        "runtime_ms": round(result.runtime_ms, 4),
                        "segment_count": result.segment_count,
                    }
                )
                if result.status == "optimized":
                    allocations = [
                        {
                            "ad_variant_id": candidate.ad["ad_id"],
                            "scope": {"scope_id": candidate.scope["scope_id"]},
                            "allocation_usd": result.allocations[candidate.key],
                        }
                        for candidate in safe
                        if result.allocations.get(candidate.key, 0.0) > 0
                    ]
                    selected = [
                        candidate
                        for candidate in safe
                        if result.allocations.get(candidate.key, 0.0) > 0
                    ]
                    remaining = round(
                        float(request["budget_usd"])
                        - sum(item["allocation_usd"] for item in allocations),
                        2,
                    )
                    optimization["optimized_result"] = {
                        "allocated_usd": round(
                            sum(item["allocation_usd"] for item in allocations), 2
                        ),
                        "unallocated_usd": remaining,
                        "estimated_outcomes": round(result.expected_outcomes, 4),
                        "estimated_net_value_usd": result.expected_net_value_usd,
                        "within_historical_spend_support": True,
                    }
                else:
                    optimization["status"] = "ranked_fallback"
                    optimization["message"] = (
                        result.message + " The ranked allocator was used instead."
                    )
                    allocations = ranked_allocations
                    selected = [
                        candidate
                        for candidate in safe
                        if any(
                            item["ad_variant_id"] == candidate.ad["ad_id"]
                            and item["scope"]["scope_id"] == candidate.scope["scope_id"]
                            for item in ranked_allocations
                        )
                    ]
                    remaining = ranked_remaining
        else:
            optimization["status"] = "no_eligible_candidates"
            optimization["message"] = "No candidate passed the existing hard safety gates."
        optimization["ranked_baseline"]["unallocated_usd"] = ranked_remaining
        if "optimized_result" not in optimization:
            optimization["optimized_result"] = {
                **self._allocation_estimates(allocations, safe),
                "unallocated_usd": remaining,
            }

        metrics = [self._metric_object(request, candidate) for candidate in candidates]
        completed = self._completed_comparisons(request, candidates)
        proposed = self._proposed_comparison(request, candidates, allocations)
        comparisons = completed + ([proposed] if proposed else [])
        creatives = self._creative_recommendations(request, candidates, allocations)
        creative_intel = []
        seen_creative_ads: set[str] = set()
        for candidate in candidates:
            ad_id = candidate.ad["ad_id"]
            if ad_id in seen_creative_ads:
                continue
            seen_creative_ads.add(ad_id)
            _, limits = self._effective_cap(
                request, candidate.scope, ad_id, float(request["budget_usd"])
            )
            seg_rows = [
                row
                for delivery in candidate.deliveries
                for row in self.store.segments_by_delivery.get(delivery["delivery_id"], [])
                if row.get("reported_on", "") <= request["as_of"]
            ]
            creative_intel.append(
                self.analyze_creative_for_ad(
                    candidate.ad,
                    active_limits=limits,
                    segment_metrics=seg_rows,
                    ab_test_evidence=completed,
                    campaign_context={
                        "campaign_id": request["campaign_id"],
                        "objective": request["objective"],
                    },
                    extract_video_frames=False,
                )
            )
        refs = self._source_refs(request, brief, scopes, candidates, selected)

        reasons = []
        if selected:
            best = selected[0]
            market = best.scope["region"]
            if request["objective"] == "cost_per_outcome" and best.primary_value is not None:
                reasons.append(
                    f"Selected evidence-backed {best.ad['ad_id']} in {market} at historical ${best.primary_value:.2f} per qualifying outcome."
                )
            elif request["objective"] == "net_value":
                if best.full_budget_alternative:
                    incentive = _as_float(request.get("incentive_cost_usd"), 0.0) or 0.0
                    projected = best.projected_outcomes or 0
                    reservation = best.reservation_price or 0.0
                    projected_detail = (
                        f"reserved ${reservation:.2f}; projected {projected} whole outcomes "
                        f"at ${best.unit_value:.2f} contribution after ${incentive:.2f} per-order incentive, "
                        f"less the reservation = ${best.projected_value:.2f} projected net value"
                    )
                    alternative = next(
                        (
                            candidate
                            for candidate in safe
                            if candidate.key != best.key
                        ),
                        None,
                    )
                    comparison_detail = (
                        f" The next alternative, {alternative.ad['ad_id']}, projects "
                        f"${alternative.projected_value:.2f} net value."
                        if alternative and alternative.projected_value is not None
                        else ""
                    )
                    reasons.append(
                        f"Selected the strongest positive full-budget alternative, {best.ad['ad_id']} "
                        f"in {market}: {projected_detail}.{comparison_detail}"
                    )
                    comparison = []
                else:
                    comparison = sorted(
                        (
                            candidate
                            for candidate in candidates
                            if candidate.primary_value is not None and candidate.unit_value is not None
                        ),
                        key=lambda candidate: (-candidate.score, candidate.ad["ad_id"]),
                    )
                    selected_detail = (
                        f"{best.outcomes} confirmed units at ${best.unit_value:.2f} signed contribution each "
                        f"less ${best.spend:.2f} historical spend = ${best.primary_value:.2f} historical net value"
                    )
                    comparison_detail = ""
                    alternative = next((candidate for candidate in comparison if candidate.key != best.key), None)
                    if alternative and alternative.primary_value is not None:
                        comparison_detail = (
                            f" Compared with {alternative.ad['ad_id']} at "
                            f"${alternative.primary_value:.2f} historical net value."
                        )
                    reasons.append(
                        f"Selected {best.ad['ad_id']} in {market}: {selected_detail}.{comparison_detail}"
                    )
            else:
                reasons.append(
                    f"Selected {best.ad['ad_id']} in {market} for the strongest confirmed outcome rate among limit-passing candidates."
                )
        else:
            if self._is_full_budget_alternative(request):
                reasons.append(
                    "No full-budget alternative had positive projected net value after its incentive and reservation cost, "
                    "or passed the protected-metric check; no spend is committed."
                )
            else:
                reasons.append(
                    "No placement had cutoff-valid evidence, a passing protected metric, and verified current creative clearance sufficient to support spend."
                )
        creative_blocked = [
            candidate
            for candidate in candidates
            if candidate.secondary_pass is True
            and candidate.outcomes is not None
            and candidate.cap > 0
            and not self._creative_approval_passes(
                request, candidate.scope, candidate.ad
            )
        ]
        if creative_blocked:
            reasons.append(
                f"{len(creative_blocked)} placement(s) were withheld because the signed creative handoff "
                "could not be verified against the delivered asset or playback evidence."
            )
        rejected = sum(candidate.secondary_pass is not True for candidate in candidates)
        if rejected:
            reasons.append(f"{rejected} candidate placement(s) were withheld because the secondary limit was unproven or failed.")
        uncertainty_flagged = sum(
            candidate.secondary_pass is True
            and candidate.secondary_confidence_pass is not True
            for candidate in candidates
        )
        if uncertainty_flagged:
            if self.confidence_policy.require_secondary_interval_pass:
                reasons.append(
                    f"{uncertainty_flagged} candidate placement(s) were withheld because the "
                    "protected-metric confidence interval did not clear the requested limit."
                )
            else:
                reasons.append(
                    f"{uncertainty_flagged} candidate placement(s) passed the observed secondary limit "
                    "but have confidence intervals overlapping the limit; treat as provisional and "
                    "gather more evidence or run an experiment."
                )
        spent = round(float(request["budget_usd"]) - remaining, 2)
        reasons.append(f"Allocated ${spent:.2f} of ${float(request['budget_usd']):.2f}; ${remaining:.2f} remains unallocated.")
        if proposed and proposed.get("test_options"):
            selected_slot = next(
                (option for option in proposed["test_options"] if option.get("selected")),
                None,
            )
            if selected_slot:
                reasons.append(
                    f"Selected the {selected_slot['name']} test slot at "
                    f"${selected_slot['estimated_cost_usd']:.2f}, with an estimated "
                    f"{selected_slot['estimated_result_date']} readout; test cost is not deducted from rollout."
                )
            else:
                blockers = [
                    f"{option['name']}: {', '.join(option['reasons_not_feasible'])}"
                    for option in proposed["test_options"]
                ]
                reasons.append(
                    "No quoted test slot is feasible after rollout: " + "; ".join(blockers) + "."
                )
                if proposed.get("deadline_conflict"):
                    conflict = proposed["deadline_conflict"]
                    reasons.append(
                        f"The question says {conflict['question_deadline']}, but the structured deadline is "
                        f"{conflict['structured_deadline']}; the earlier date governs."
                    )
        elif proposed and "estimated_cost_usd" in proposed:
            reasons.append(
                f"The proposed experiment is estimated at ${proposed['estimated_cost_usd']:.2f}; "
                "this is not deducted from rollout allocation."
            )

        row = {
            "case_id": request["case_id"],
            "allocations_json": _json(allocations),
            "unallocated_budget_usd": f"{remaining:.2f}",
            "decision_metrics_json": _json(metrics),
            "creative_recommendations_json": _json(creatives),
            "comparisons_json": _json(comparisons),
            "evidence_refs_json": _json(refs),
            "rationale": " ".join(reasons),
        }
        trace = {
            "case_id": request["case_id"],
            "configuration": {
                "validation": "passed",
                "review_flags": list(config.review_flags),
                "objective": config.primary_objective,
                "budget_usd": config.budget_usd,
                "as_of": config.as_of.isoformat(),
            },
            "retrieved": {
                "brief_campaign_id": request["campaign_id"],
                "scope_ids": [scope["scope_id"] for scope in scopes],
                "delivery_ids": [delivery["delivery_id"] for delivery in deliveries],
                "candidate_count": len(candidates),
                "eligible_candidate_count": len(safe),
                "creative_files_read": sorted(
                    {
                        candidate.ad.get("media_path")
                        for candidate in candidates
                        if candidate.ad.get("media_path")
                    }
                ),
            },
            "decision": {
                "allocation_count": len(allocations),
                "allocated_usd": spent,
                "unallocated_usd": remaining,
                "comparison_count": len(comparisons),
                "evidence_reference_count": len(refs),
                "optimization": optimization,
                "creative_intelligence": {
                    "analyzed_ads": len(creative_intel),
                    "review_required_ads": sum(
                        1
                        for item in creative_intel
                        if item["validation"].get("review_required")
                    ),
                    "cache_hits": self.asset_cache.hits,
                    "cache_misses": self.asset_cache.misses,
                },
                "uncertainty_policy": {
                    "confidence_level": self.confidence_policy.confidence_level,
                    "require_secondary_interval_pass": (
                        self.confidence_policy.require_secondary_interval_pass
                    ),
                    "policy_consequence": (
                        "Withholds spend whenever the secondary-metric confidence interval overlaps the limit."
                        if self.confidence_policy.require_secondary_interval_pass
                        else "Flags overlapping secondary-metric confidence intervals as provisional without blocking challenge-compatible allocations."
                    ),
                    "candidate_confidence_categories": {
                        category: sum(
                            candidate.uncertainty["confidence_category"] == category
                            for candidate in candidates
                        )
                        for category in (
                            "high evidence confidence",
                            "moderate evidence confidence",
                            "low evidence confidence",
                            "insufficient evidence",
                            "pending outcome data",
                        )
                    },
                },
            },
            "model": model_usage,
        }
        return row, trace

    def run(self, output_path: Path, trace_path: Path | None = None) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        traces: list[dict[str, Any]] = []
        for request in self.store.requests:
            row, trace = self.plan(request)
            rows.append(row)
            traces.append(trace)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        if trace_path:
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            with trace_path.open("w", encoding="utf-8", newline="\n") as stream:
                for trace in traces:
                    stream.write(_json(trace) + "\n")
        return rows

