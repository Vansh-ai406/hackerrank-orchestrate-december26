# Comprehensive Evaluation & Benchmark Report

## 1. Data-Quality Audit
- Requests / Briefs / Deliveries checked: **500 / 30 / 2155**
- Duplicate request IDs: **0**
- Missing briefs / Orphan deliveries / Missing media: **0 / 0 / 0**
- Audit status: **PASS**

## 2. Adversarial Robustness Tests
- Adversarial cases passed: **8 / 8**
  - `contradictory_constraint_text`: **PASS**
  - `unknown_campaign_id`: **PASS**
  - `missing_secondary_constraint`: **PASS**
  - `tiny_budget`: **PASS**
  - `pre_evidence_cutoff_no_future_leak`: **PASS**
  - `ambiguous_unitless_text`: **PASS**
  - `negative_budget_rejected`: **PASS**
  - `missing_asset_file_safe`: **PASS**

## 3. Optimization Benchmark (Historical-Segment Projections)
- Requests optimized via `scipy.optimize.linprog`: **469 / 500**
- Mean utilization (ranked baseline vs selected): **88.1% vs 86.9%**
- Outcome-objective comparisons: **397** (mean delta **+0.00%**)
- Net-value comparisons: **40** (mean delta **$-0.00**)
- Hard constraint violations: **0**
- Note: Outcome and net-value comparisons are historical-segment projections, not causal guarantees.

## 4. Independent Statistical Validation (Synthetic Ground Truth)
- False-positive rate at alpha=0.05 (null simulation): **4.67%**
- Empirical power at computed sample size (n=686/arm): **83.50%**
- Bayesian shrinkage check passed: **True**
- Overall statistical validation: **PASS**

## 5. Measured Performance Benchmarks
- Dataset load time: **409.07 ms**
- Total 500-case runtime: **62930.61 ms**
- Mean / P95 ms per request: **125.859 ms / 333.193 ms**
- Peak Python heap memory (`tracemalloc`): **13.06 MB**
- Measured external model API cost: **$0.00**

## 6. Regression Comparison vs Baseline `output.csv`
- Baseline / Candidate rows: **500 / 500**
- Missing / Extra case IDs: **0 / 0**
- Exact allocation matches: **500 / 500**

## 7. Known Limitations
- Internal validation checks historical-evidence integrity, statistical calibration, and hard constraints; it does not establish real-world causal ad effectiveness.
- Local OCR (`paddleocr`/`pytesseract`) and video frame decoders (`cv2`/`ffmpeg`) are optional; when absent, deterministic fallbacks flag creative items for human review.
