"""Service layer bridging the FastAPI backend to the Python campaign decision engine."""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[3]
CODE_DIR = REPO_ROOT / "code"
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignAgent, EvidenceStore  # noqa: E402
from campaign_statistics.uncertainty import ConfidencePolicy  # noqa: E402
from backend.app.schemas.campaigns import AnalysisRunRequest  # noqa: E402
from backend.app.services.run_store import RunStore  # noqa: E402


class ServiceBusyError(RuntimeError):
    """Raised when concurrent analysis slots are exhausted."""


class DecisionService:
    """Executes campaign analysis through CampaignAgent without duplicating decision logic."""

    def __init__(
        self,
        dataset_dir: Path | None = None,
        run_db_path: Path | None = None,
        output_csv_path: Path | None = None,
        max_concurrent_analyses: int = 4,
    ) -> None:
        self.dataset_dir = dataset_dir or (REPO_ROOT / "dataset")
        self.output_csv_path = output_csv_path or (REPO_ROOT / "output.csv")
        self.store = EvidenceStore(self.dataset_dir)
        self.run_store = RunStore(
            run_db_path or (REPO_ROOT / "backend" / "data" / "app_state.sqlite")
        )
        self._dataset_checksum = self._compute_requests_checksum()
        self._overview_cache_key: tuple[int, int] | None = None
        self._overview_cache_value: tuple[float, float, int] = (0.0, 0.0, 0)
        self._cache_lock = threading.Lock()
        self._analysis_semaphore = threading.BoundedSemaphore(max(1, max_concurrent_analyses))

    def _compute_requests_checksum(self) -> str:
        req_file = self.dataset_dir / "marketing_requests.csv"
        if not req_file.is_file():
            return "unknown"
        return hashlib.sha256(req_file.read_bytes()).hexdigest()[:16]

    def list_campaigns(self) -> list[dict[str, Any]]:
        by_campaign: dict[str, list[dict[str, str]]] = defaultdict(list)
        for req in self.store.requests:
            by_campaign[req["campaign_id"]].append(req)

        campaigns = []
        for campaign_id, brief in sorted(self.store.briefs.items()):
            reqs = by_campaign.get(campaign_id, [])
            title = brief["text"].splitlines()[0].lstrip("# ").strip()
            ads = self.store.get_creatives(campaign_id)
            total_budget = sum(float(r.get("budget_usd") or 0) for r in reqs)
            latest_as_of = max((r.get("as_of", "") for r in reqs), default="")
            campaigns.append(
                {
                    "campaign_id": campaign_id,
                    "title": title,
                    "request_count": len(reqs),
                    "total_budget_usd": round(total_budget, 2),
                    "latest_as_of": latest_as_of,
                    "objectives": sorted({r.get("objective", "") for r in reqs if r.get("objective")}),
                    "secondary_metrics": sorted(
                        {r.get("secondary_metric", "") for r in reqs if r.get("secondary_metric")}
                    ),
                    "ad_count": len(ads),
                    "sample_case_id": reqs[0]["case_id"] if reqs else None,
                }
            )
        return campaigns

    def get_campaign_detail(self, campaign_id: str) -> dict[str, Any]:
        brief = self.store.get_brief(campaign_id)
        reqs = [r for r in self.store.requests if r["campaign_id"] == campaign_id]
        ads = self.store.get_creatives(campaign_id)
        scopes_by_case = {
            r["case_id"]: self.store.get_scopes(r["case_id"]) for r in reqs
        }
        eligible_markets = sorted(
            {
                s["region"]
                for scopes in scopes_by_case.values()
                for s in scopes
                if s.get("eligible") == 1 and s.get("region")
            }
        )
        return {
            "campaign_id": campaign_id,
            "title": brief["text"].splitlines()[0].lstrip("# ").strip(),
            "brief_markdown": brief["text"],
            "ads": ads,
            "requests": reqs,
            "eligible_markets": eligible_markets,
            "recent_runs": self.run_store.list_runs(limit=25, campaign_id=campaign_id),
        }

    def _read_baseline_summary(self) -> tuple[float, float, int]:
        if not self.output_csv_path.is_file():
            return 0.0, 0.0, 0
        stat = self.output_csv_path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        with self._cache_lock:
            if self._overview_cache_key == key:
                return self._overview_cache_value
            recommended_alloc = 0.0
            unallocated_total = 0.0
            scored_rows_count = 0
            with self.output_csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    scored_rows_count += 1
                    unallocated_total += float(row.get("unallocated_budget_usd") or 0)
                    allocs = json.loads(row.get("allocations_json") or "[]")
                    recommended_alloc += sum(float(a.get("allocation_usd") or 0) for a in allocs)
            self._overview_cache_key = key
            self._overview_cache_value = (recommended_alloc, unallocated_total, scored_rows_count)
            return self._overview_cache_value

    def get_overview(self) -> dict[str, Any]:
        campaigns = self.list_campaigns()
        recent_runs = self.run_store.list_runs(limit=20)
        total_budget = sum(float(r.get("budget_usd") or 0) for r in self.store.requests)
        recommended_alloc, unallocated_total, scored_rows_count = self._read_baseline_summary()
        review_count = sum(
            1 for r in recent_runs if r["review_required"] or r["approval_state"] in {"PENDING_REVIEW", "NEEDS_REVISION"}
        )
        return {
            "total_campaigns": len(campaigns),
            "total_scored_requests": len(self.store.requests),
            "baseline_output_rows": scored_rows_count,
            "total_available_budget_usd": round(total_budget, 2),
            "baseline_recommended_allocation_usd": round(recommended_alloc, 2),
            "baseline_unallocated_budget_usd": round(unallocated_total, 2),
            "runs_requiring_review": review_count,
            "recent_runs": recent_runs,
        }

    def _build_request_dict(self, payload: AnalysisRunRequest) -> dict[str, str]:
        if payload.case_id:
            base = self.store.requests_by_id.get(payload.case_id)
            if base is None:
                raise KeyError(f"Unknown case_id '{payload.case_id}'.")
            req = dict(base)
        elif payload.campaign_id:
            campaign_reqs = [
                r for r in self.store.requests if r["campaign_id"] == payload.campaign_id
            ]
            if not campaign_reqs:
                raise KeyError(f"No template request found for campaign '{payload.campaign_id}'.")
            req = dict(campaign_reqs[0])
            req["case_id"] = req["case_id"]
        else:
            raise ValueError("Either case_id or campaign_id must be provided.")

        if payload.budget_usd is not None:
            req["budget_usd"] = str(payload.budget_usd)
        if payload.as_of is not None:
            req["as_of"] = payload.as_of
        if payload.decision_deadline is not None:
            req["decision_deadline"] = payload.decision_deadline
        if payload.objective is not None:
            req["objective"] = payload.objective
        if payload.success_event is not None:
            req["success_event"] = payload.success_event
        if payload.secondary_metric is not None:
            req["secondary_metric"] = payload.secondary_metric
        if payload.secondary_operator is not None:
            req["secondary_operator"] = payload.secondary_operator
        if payload.secondary_limit_pct is not None:
            req["secondary_limit_pct"] = str(payload.secondary_limit_pct)
        if payload.outcome_value_usd is not None:
            req["outcome_value_usd"] = str(payload.outcome_value_usd)
        if payload.incentive_cost_usd is not None:
            req["incentive_cost_usd"] = str(payload.incentive_cost_usd)
        if payload.question:
            req["question"] = payload.question
        return req

    def run_analysis(self, payload: AnalysisRunRequest) -> dict[str, Any]:
        acquired = self._analysis_semaphore.acquire(timeout=2.0)
        if not acquired:
            raise ServiceBusyError(
                "Server is currently processing maximum concurrent analyses. Please retry shortly."
            )
        try:
            return self._execute_analysis(payload)
        finally:
            self._analysis_semaphore.release()

    def _execute_analysis(self, payload: AnalysisRunRequest) -> dict[str, Any]:
        started = time.perf_counter()
        request_dict = self._build_request_dict(payload)
        policy = ConfidencePolicy(
            require_secondary_interval_pass=payload.require_secondary_interval_pass
        )
        agent = CampaignAgent(self.store, use_model=False, confidence_policy=policy)
        row, trace = agent.plan(request_dict)

        allocations = json.loads(row["allocations_json"])
        metrics = json.loads(row["decision_metrics_json"])
        creative_recs = json.loads(row["creative_recommendations_json"])
        comparisons = json.loads(row["comparisons_json"])
        evidence_refs = json.loads(row["evidence_refs_json"])

        scopes = self.store.get_scopes(request_dict["case_id"])
        scope_map = {s["scope_id"]: s for s in scopes}
        deliveries = self.store.get_performance(
            set(scope_map), request_dict["campaign_id"], request_dict["as_of"]
        )
        candidates = agent._build_candidates(request_dict, scopes, deliveries)
        creative_analyses: list[dict[str, Any]] = []
        seen_ads: set[str] = set()
        for candidate in candidates:
            ad_id = candidate.ad["ad_id"]
            if ad_id in seen_ads:
                continue
            seen_ads.add(ad_id)
            _, limits = agent._effective_cap(
                request_dict,
                candidate.scope,
                ad_id,
                float(request_dict["budget_usd"]),
            )
            seg_rows = [
                seg
                for d in candidate.deliveries
                for seg in self.store.segments_by_delivery.get(d["delivery_id"], [])
                if seg.get("reported_on", "") <= request_dict["as_of"]
            ]
            analysis = agent.analyze_creative_for_ad(
                candidate.ad,
                active_limits=limits,
                segment_metrics=seg_rows,
                ab_test_evidence=[c for c in comparisons if c.get("status") == "analyzed"],
                campaign_context={
                    "campaign_id": request_dict["campaign_id"],
                    "objective": request_dict["objective"],
                },
            )
            analysis["asset_media_urls"] = [
                f"/api/media/{ad_id}?asset_index={idx}"
                for idx in range(len(analysis.get("assets") or []))
            ]
            analysis["media_url"] = (
                analysis["asset_media_urls"][0] if analysis["asset_media_urls"] else None
            )
            analysis["ad_copy"] = candidate.ad.get("ad_copy")
            analysis["cta"] = candidate.ad.get("cta")
            ad_metrics = [m for m in metrics if m["ad_variant_id"] == ad_id]
            ad_allocs = [a for a in allocations if a["ad_variant_id"] == ad_id]
            total_hist_spend = round(sum(float(m["spend_usd"]) for m in ad_metrics), 2)
            confirmed_outcomes = sum(
                int(m["qualifying_outcomes"])
                for m in ad_metrics
                if m["qualifying_outcomes"] is not None
            )
            has_outcomes = any(m["qualifying_outcomes"] is not None for m in ad_metrics)
            analysis["performance_summary"] = {
                "recommended_allocation_usd": round(
                    sum(float(a["allocation_usd"]) for a in ad_allocs), 2
                ),
                "historical_spend_usd": total_hist_spend,
                "qualifying_outcomes": confirmed_outcomes if has_outcomes else None,
                "cpo_usd": (
                    round(total_hist_spend / confirmed_outcomes, 2)
                    if has_outcomes and confirmed_outcomes > 0
                    else None
                ),
                "placements_evaluated": len(ad_metrics),
                "placements_passing_secondary": sum(
                    1 for m in ad_metrics if m["secondary"].get("meets_limit") is True
                ),
            }
            creative_analyses.append(analysis)

        selected_keys = {
            (a["ad_variant_id"], a["scope"]["scope_id"]) for a in allocations
        }
        selected_explanations = []
        rejected_explanations = []
        for m in metrics:
            key = (m["ad_variant_id"], m["scope"]["scope_id"])
            scope_info = scope_map.get(m["scope"]["scope_id"], {})
            entry = {
                "ad_variant_id": m["ad_variant_id"],
                "scope_id": m["scope"]["scope_id"],
                "region": scope_info.get("region"),
                "platform": scope_info.get("platform"),
                "placement": scope_info.get("placement"),
                "primary": m["primary"],
                "secondary": m["secondary"],
                "confidence": m.get("confidence"),
            }
            if key in selected_keys:
                alloc_item = next(
                    a
                    for a in allocations
                    if (a["ad_variant_id"], a["scope"]["scope_id"]) == key
                )
                entry["allocation_usd"] = alloc_item["allocation_usd"]
                entry["reason"] = "Selected: passed eligibility, secondary safety limit, creative clearance, and optimization."
                selected_explanations.append(entry)
            else:
                if m["secondary"].get("meets_limit") is not True:
                    reason = "Rejected: secondary protected metric was not confirmed or violated the client limit."
                elif (
                    policy.require_secondary_interval_pass
                    and m["secondary"].get("confidence_interval_passes_limit") is not True
                ):
                    reason = "Withheld: protected-metric confidence interval overlapped the limit."
                else:
                    reason = "Not funded: outranked on primary objective, capacity-capped, or creative handoff not cleared."
                entry["reason"] = reason
                rejected_explanations.append(entry)

        explanation = {
            "rationale": row["rationale"],
            "selected": selected_explanations,
            "rejected": rejected_explanations,
            "constraints_applied": [
                f"Evidence cutoff <= {request_dict['as_of']}",
                f"Campaign budget <= ${float(request_dict['budget_usd']):.2f}",
                f"Secondary metric {request_dict['secondary_metric']} {request_dict['secondary_operator']} {request_dict['secondary_limit_pct']}%",
                f"Strict interval gating: {policy.require_secondary_interval_pass}",
            ],
            "supporting_record_ids": [ref["source_id"] for ref in evidence_refs],
            "scope_directory": {
                sid: {
                    "region": s.get("region"),
                    "platform": s.get("platform"),
                    "placement": s.get("placement"),
                    "audience": s.get("audience"),
                    "eligible": bool(s.get("eligible")),
                    "max_spend_usd": s.get("max_spend_usd"),
                }
                for sid, s in scope_map.items()
            },
        }

        allocated_usd = round(
            sum(float(a["allocation_usd"]) for a in allocations), 2
        )
        unallocated_usd = float(row["unallocated_budget_usd"])
        review_required = bool(
            trace.get("configuration", {}).get("validation") == "review_required"
            or any(c["validation"].get("review_required") for c in creative_analyses)
        )
        approval_state = "PENDING_REVIEW"
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        now = datetime.now(timezone.utc).isoformat()

        record = {
            "run_id": run_id,
            "case_id": request_dict["case_id"],
            "campaign_id": request_dict["campaign_id"],
            "as_of": request_dict["as_of"],
            "budget_usd": float(request_dict["budget_usd"]),
            "allocated_usd": allocated_usd,
            "unallocated_budget_usd": unallocated_usd,
            "approval_state": approval_state,
            "review_required": review_required,
            "optimization_status": (trace.get("decision", {}).get("optimization") or {}).get(
                "status", "unknown"
            ),
            "request": request_dict,
            "row": {
                "case_id": row["case_id"],
                "allocations": allocations,
                "unallocated_budget_usd": unallocated_usd,
                "decision_metrics": metrics,
                "creative_recommendations": creative_recs,
                "comparisons": comparisons,
                "evidence_refs": evidence_refs,
                "rationale": row["rationale"],
            },
            "scope_directory": {
                sid: {
                    "region": s.get("region"),
                    "platform": s.get("platform"),
                    "placement": s.get("placement"),
                    "audience": s.get("audience"),
                    "eligible": bool(s.get("eligible")),
                    "max_spend_usd": s.get("max_spend_usd"),
                }
                for sid, s in scope_map.items()
            },
            "trace": trace,
            "creative": creative_analyses,
            "explanation": explanation,
            "audit": {
                "run_id": run_id,
                "case_id": request_dict["case_id"],
                "dataset_checksum": self._dataset_checksum,
                "engine_version": "2.0.0",
                "optimizer_method": (trace.get("decision", {}).get("optimization") or {}).get("method"),
                "model_usage": trace.get("model"),
                "evidence_record_ids": [ref["source_id"] for ref in evidence_refs],
                "runtime_ms": elapsed_ms,
                "created_at": now,
                "auto_spend_executed": False,
            },
            "approvals": [],
            "created_at": now,
        }
        self.run_store.save_run(record)
        return record
