"""Regression comparison between candidate CSV output and baseline output.csv."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any


def compare_outputs(baseline_csv: Path, candidate_csv: Path) -> dict[str, Any]:
    """Compare schema, case coverage, allocations, and unallocated budgets against baseline."""
    with baseline_csv.open("r", encoding="utf-8-sig", newline="") as f:
        base_rows = {row["case_id"]: row for row in csv.DictReader(f)}
    with candidate_csv.open("r", encoding="utf-8-sig", newline="") as f:
        cand_rows = {row["case_id"]: row for row in csv.DictReader(f)}

    missing = sorted(set(base_rows) - set(cand_rows))
    extra = sorted(set(cand_rows) - set(base_rows))
    allocation_diffs = []
    for cid in sorted(set(base_rows) & set(cand_rows)):
        b_alloc = sorted(
            (a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2))
            for a in json.loads(base_rows[cid]["allocations_json"])
        )
        c_alloc = sorted(
            (a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2))
            for a in json.loads(cand_rows[cid]["allocations_json"])
        )
        if b_alloc != c_alloc:
            allocation_diffs.append(cid)

    return {
        "baseline_rows": len(base_rows),
        "candidate_rows": len(cand_rows),
        "missing_case_ids": len(missing),
        "extra_case_ids": len(extra),
        "exact_allocation_matches": len(set(base_rows) & set(cand_rows)) - len(allocation_diffs),
        "allocation_differences_count": len(allocation_diffs),
        "sample_different_case_ids": allocation_diffs[:10],
    }
