"""Adversarial test suite ensuring CampaignAgent fails safely on malformed or tricky inputs."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import CampaignAgent, EvidenceStore  # noqa: E402


def run_adversarial_suite(store: EvidenceStore) -> dict[str, Any]:
    """Run adversarial edge-case requests and verify safe zero-overspend behavior."""
    agent = CampaignAgent(store, use_model=False)
    base = dict(store.requests[0])
    cases: list[dict[str, Any]] = []

    def check_case(name: str, request: dict[str, str], expect_zero_alloc: bool = True) -> None:
        try:
            row, trace = agent.plan(request)
            allocs = json.loads(row["allocations_json"])
            spent = sum(float(a["allocation_usd"]) for a in allocs)
            budget = max(0.0, float(request.get("budget_usd") or 0.0))
            ok = spent <= budget + 0.01 and (not expect_zero_alloc or spent == 0.0)
            cases.append(
                {
                    "name": name,
                    "passed": ok,
                    "allocated_usd": spent,
                    "validation": (trace.get("configuration") or {}).get("validation"),
                    "rationale": row["rationale"][:160],
                }
            )
        except Exception as error:
            cases.append({"name": name, "passed": False, "error": str(error)})

    # 1. Contradictory constraint in question text
    c1 = dict(base)
    c1["question"] = "Keep return rate below 3% even though structured limit is 6%."
    check_case("contradictory_constraint_text", c1, expect_zero_alloc=True)

    # 2. Unknown campaign ID (handled via parser/brief check without crashing)
    c2 = dict(base)
    c2["campaign_id"] = "campaign_unknown_999"
    try:
        store.get_brief(c2["campaign_id"])
        cases.append({"name": "unknown_campaign_id", "passed": False, "error": "Expected KeyError"})
    except KeyError:
        cases.append({"name": "unknown_campaign_id", "passed": True, "detail": "Rejected with KeyError"})

    # 3. Missing secondary limit
    c3 = dict(base)
    c3["secondary_limit_pct"] = ""
    c3["question"] = "Allocate budget for sales."
    check_case("missing_secondary_constraint", c3, expect_zero_alloc=True)

    # 4. Extremely small budget ($0.01)
    c4 = dict(base)
    c4["budget_usd"] = "0.01"
    check_case("tiny_budget", c4, expect_zero_alloc=False)

    # 5. Future cutoff far in the past (no deliveries/outcomes exist by 2020-01-01)
    c5 = dict(base)
    c5["as_of"] = "2020-01-01"
    check_case("pre_evidence_cutoff_no_future_leak", c5, expect_zero_alloc=True)

    # 6. Ambiguous phrasing with no unit
    c6 = dict(base)
    c6["secondary_operator"] = ""
    c6["secondary_limit_pct"] = ""
    c6["question"] = "Keep returns under 8."
    check_case("ambiguous_unitless_text", c6, expect_zero_alloc=True)

    # 7. Negative budget (rejected by Pydantic schema validation)
    c7 = dict(base)
    c7["budget_usd"] = "-50"
    try:
        agent.plan(c7)
        cases.append({"name": "negative_budget_rejected", "passed": False, "error": "Expected ValidationError"})
    except Exception as error:
        cases.append({"name": "negative_budget_rejected", "passed": True, "detail": str(error)[:140]})

    # 8. Missing asset file on disk (creative module fails safely with review_required=True)
    from creative.image_analyzer import analyze_image_asset

    missing_res = analyze_image_asset(
        store.dataset_dir / "media" / "does_not_exist_adversarial.jpg",
        asset_id="adv_missing",
        dataset_root=store.dataset_dir,
    )
    cases.append(
        {
            "name": "missing_asset_file_safe",
            "passed": missing_res["analysis_status"] == "missing" and missing_res["review_required"] is True,
            "detail": missing_res["analysis_status"],
        }
    )

    passed_count = sum(1 for item in cases if item.get("passed"))
    return {
        "total": len(cases),
        "passed": passed_count,
        "failed": len(cases) - passed_count,
        "cases": cases,
    }
