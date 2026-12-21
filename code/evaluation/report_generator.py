"""Comprehensive evaluation report generator combining all Stage 8 diagnostics."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import EvidenceStore  # noqa: E402
from evaluation.adversarial_tests import run_adversarial_suite  # noqa: E402
from evaluation.data_quality import run_data_quality_audit  # noqa: E402
from evaluation.optimization_benchmark import run_optimization_benchmark  # noqa: E402
from evaluation.performance import measure_performance  # noqa: E402
from evaluation.regression import compare_outputs  # noqa: E402
from evaluation.statistical_validation import run_statistical_validation  # noqa: E402


def generate_comprehensive_report(
    root: Path,
    candidate_csv: Path | None = None,
    output_md: Path | None = None,
) -> dict[str, Any]:
    """Run all Stage 8 audits and write a measured markdown evaluation report."""
    dataset_dir = root / "dataset"
    store = EvidenceStore(dataset_dir)
    dq = run_data_quality_audit(store)
    adv = run_adversarial_suite(store)
    opt = run_optimization_benchmark(store)
    stat = run_statistical_validation()
    perf = measure_performance(dataset_dir)
    baseline_csv = root / "output.csv"
    reg = (
        compare_outputs(baseline_csv, candidate_csv or baseline_csv)
        if baseline_csv.is_file()
        else None
    )

    lines = [
        "# Comprehensive Evaluation & Benchmark Report",
        "",
        "## 1. Data-Quality Audit",
        f"- Requests / Briefs / Deliveries checked: **{dq['requests_checked']} / {dq['briefs_checked']} / {dq['deliveries_checked']}**",
        f"- Duplicate request IDs: **{dq['duplicate_request_ids']}**",
        f"- Missing briefs / Orphan deliveries / Missing media: **{dq['missing_briefs']} / {dq['orphan_deliveries']} / {dq['missing_media_files']}**",
        f"- Audit status: **{'PASS' if dq['passed'] else 'FAIL'}**",
        "",
        "## 2. Adversarial Robustness Tests",
        f"- Adversarial cases passed: **{adv['passed']} / {adv['total']}**",
    ]
    for case in adv["cases"]:
        lines.append(f"  - `{case['name']}`: **{'PASS' if case['passed'] else 'FAIL'}**")

    lines.extend(
        [
            "",
            "## 3. Optimization Benchmark (Historical-Segment Projections)",
            f"- Requests optimized via `scipy.optimize.linprog`: **{opt['optimized_requests']} / {opt['total_requests']}**",
            f"- Mean utilization (ranked baseline vs selected): **{opt['mean_baseline_utilization']:.1%} vs {opt['mean_optimized_utilization']:.1%}**",
            f"- Outcome-objective comparisons: **{opt['outcome_comparison_count']}** (mean delta **{opt['mean_projected_outcome_delta']:+.2%}**)",
            f"- Net-value comparisons: **{opt['net_value_comparison_count']}** (mean delta **${opt['mean_projected_net_value_delta_usd']:.2f}**)",
            f"- Hard constraint violations: **{opt['constraint_violations']}**",
            f"- Note: {opt['note']}",
            "",
            "## 4. Independent Statistical Validation (Synthetic Ground Truth)",
            f"- False-positive rate at alpha=0.05 (null simulation): **{stat['false_positive_rate_alpha_0_05']:.2%}**",
            f"- Empirical power at computed sample size (n={stat['power_sample_per_arm']}/arm): **{stat['empirical_power_target_0_80']:.2%}**",
            f"- Bayesian shrinkage check passed: **{stat['bayesian_shrinkage_verified']}**",
            f"- Overall statistical validation: **{'PASS' if stat['passed'] else 'FAIL'}**",
            "",
            "## 5. Measured Performance Benchmarks",
            f"- Dataset load time: **{perf['dataset_load_ms']} ms**",
            f"- Total 500-case runtime: **{perf['total_500_case_runtime_ms']} ms**",
            f"- Mean / P95 ms per request: **{perf['mean_ms_per_request']} ms / {perf['p95_ms_per_request']} ms**",
            f"- Peak Python heap memory (`tracemalloc`): **{perf['peak_memory_mb']} MB**",
            f"- Measured external model API cost: **${perf['model_api_cost_usd']:.2f}**",
        ]
    )
    if reg is not None:
        lines.extend(
            [
                "",
                "## 6. Regression Comparison vs Baseline `output.csv`",
                f"- Baseline / Candidate rows: **{reg['baseline_rows']} / {reg['candidate_rows']}**",
                f"- Missing / Extra case IDs: **{reg['missing_case_ids']} / {reg['extra_case_ids']}**",
                f"- Exact allocation matches: **{reg['exact_allocation_matches']} / {reg['baseline_rows']}**",
            ]
        )

    lines.extend(
        [
            "",
            "## 7. Known Limitations",
            "- Internal validation checks historical-evidence integrity, statistical calibration, and hard constraints; it does not establish real-world causal ad effectiveness.",
            "- Local OCR (`paddleocr`/`pytesseract`) and video frame decoders (`cv2`/`ffmpeg`) are optional; when absent, deterministic fallbacks flag creative items for human review.",
            "",
        ]
    )
    target = output_md or (root / "code" / "evaluation" / "comprehensive_evaluation_report.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return {
        "data_quality": dq,
        "adversarial": adv,
        "optimization": opt,
        "statistical": stat,
        "performance": perf,
        "regression": reg,
        "report_path": str(target),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate comprehensive Stage 8 evaluation report.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--candidate-csv", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    args = parser.parse_args()
    summary = generate_comprehensive_report(args.root, args.candidate_csv, args.output_md)
    print(f"Comprehensive report written to {summary['report_path']}")


if __name__ == "__main__":
    main()
