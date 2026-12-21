# Hackathon Plan — Are the Campaigns Working?

**Window:** 12 Dec 2026, 18:00 to 13 Dec 2026, 18:00 IST  
**Checkout:** `C:\Users\pc\Desktop\hackerrank-orchestrate-december26`

## Challenge contract

Generate one `output.csv` row for each of the 500 requests, using the exact eight-column schema. Plans must use only eligible placements and evidence available by each request's `as_of`, honor per-scope/ad spend and secondary-metric limits, leave unsupported budget unallocated, and provide evidence-backed comparisons and creative guidance. Deliver an evaluator and per-case evaluation and token/cost reports inside `code/`.

## Execution plan

1. **Inspect the starter and evidence sources** — Confirm output JSON shapes, input columns, database schemas, brief formats, media references, and the sample worked plans. Keep the provided dataset unchanged.
2. **Build the evidence layer and campaign agent** — Load briefs, request rows, SQLite reports, delivery scopes, ad limits, comparisons, video segments, and referenced local creative files. Filter all evidence by case, campaign, eligibility, and cutoff. Build plans from primary/secondary metric evidence, capacities, and budget; cite the records used and distinguish pending from confirmed results.
3. **Implement and run evaluation** — Compare against worked examples where available and apply whole-run checks for case coverage, valid JSON, eligible scopes, supported recommendations, spend reconciliation, evidence dates, and secondary-limit safety. Write one explainable verdict per scored case.
4. **Generate and validate deliverables** — Produce the CSV from the agent (never hand-edit rows), run targeted and full checks, write the run-specific usage report, and prepare/review the code and transcript archives without including the dataset or credentials.

## Time checkpoints (IST)

- **20:30, 12 Dec:** Source inventory and baseline design complete; implementation underway.
- **00:00, 13 Dec:** First end-to-end output and evaluator run.
- **10:00, 13 Dec:** Iterate using sample-plan disagreements and full-run failure categories.
- **15:30, 13 Dec:** Freeze logic; regenerate, independently validate CSV and reports.
- **17:00, 13 Dec:** Package and inspect submission files; leave time for final review before the 18:00 deadline.

## Current status

- Repository cloned to the requested Desktop path (shallow clone).
- Contract, sample output, table schemas, briefs, and local media inventory inspected.
- Implemented the evidence tools and campaign planner in `code/agent.py`, the CLI in `code/main.py`, and a full-run evaluator in `code/evaluation/main.py`.
- Generated the required 500-row root `output.csv`, scored-run JSONL traces, and the two evaluation reports.
- Verified all 37 worked-sample allocations match exactly. Five focused tests pass; the full evaluator passes 500/500 cases, including spend/outcome math, protected-metric limits, signed CTA approvals, and full-budget net-value forecasts.
- Optional OpenAI-compatible semantic reranking is implemented but not enabled: no endpoint, model, or API credential is configured in this environment. The submitted run therefore records zero model calls/tokens and uses the offline evidence planner.
- Remaining before submission: continue reviewing tricky cases, reproduce and rerun final outputs after any change, inspect repository artifacts, and prepare the code/transcript ZIPs only after the final development trace can be exported.
