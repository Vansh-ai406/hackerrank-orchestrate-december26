"""Data-quality checks across marketing requests, briefs, SQLite tables, and creative media."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from agent import EvidenceStore


def run_data_quality_audit(store: EvidenceStore) -> dict[str, Any]:
    """Inspect source tables for duplicates, broken foreign keys, bad denominators, and missing assets."""
    findings: list[str] = []

    req_ids = [r.get("case_id", "") for r in store.requests]
    dup_req_ids = [k for k, v in Counter(req_ids).items() if v > 1]
    if dup_req_ids:
        findings.append(f"Duplicate request case_id values: {dup_req_ids[:5]}")

    missing_briefs = sorted(
        {
            r["campaign_id"]
            for r in store.requests
            if r.get("campaign_id") not in store.briefs
        }
    )
    if missing_briefs:
        findings.append(f"Requests referencing missing campaign briefs: {missing_briefs}")

    scope_ids = {row["scope_id"] for row in store.tables["case_scopes"]}
    ad_ids = set(store.ads_by_id)
    delivery_ids = set(store.deliveries_by_id)

    orphan_deliveries = [
        d["delivery_id"]
        for d in store.tables["delivery_report"]
        if d.get("scope_id") not in scope_ids or d.get("ad_id") not in ad_ids
    ]
    if orphan_deliveries:
        findings.append(f"Deliveries with invalid scope_id or ad_id: {len(orphan_deliveries)}")

    orphan_outcomes = [
        o["report_id"]
        for o in store.tables["outcome_reports"]
        if o.get("delivery_id") not in delivery_ids
    ]
    if orphan_outcomes:
        findings.append(f"Outcome reports referencing unknown delivery_id: {len(orphan_outcomes)}")

    invalid_denominators = [
        s["report_id"]
        for s in store.tables["secondary_reports"]
        if int(s.get("denominator") or 0) <= 0
        or int(s.get("numerator") or 0) < 0
    ]

    inconsistent_dates = [
        o["report_id"]
        for o in store.tables["outcome_reports"]
        if o.get("settles_on") and o.get("reported_on") and o["settles_on"] < o["reported_on"]
    ]

    missing_media = []
    for ad in store.tables["ads"]:
        media_path = ad.get("media_path")
        if not media_path:
            continue
        for rel in (p.strip() for p in media_path.splitlines() if p.strip()):
            if not (store.dataset_dir / rel).is_file():
                missing_media.append(rel)

    return {
        "requests_checked": len(store.requests),
        "briefs_checked": len(store.briefs),
        "deliveries_checked": len(store.tables["delivery_report"]),
        "duplicate_request_ids": len(dup_req_ids),
        "missing_briefs": len(missing_briefs),
        "orphan_deliveries": len(orphan_deliveries),
        "orphan_outcomes": len(orphan_outcomes),
        "invalid_secondary_denominators": len(invalid_denominators),
        "inconsistent_settlement_dates": len(inconsistent_dates),
        "missing_media_files": len(missing_media),
        "findings": findings,
        "passed": len(findings) == 0 and len(missing_media) == 0,
    }
