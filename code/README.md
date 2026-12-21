# Campaign planning agent

## Structured request validation

`models/campaign.py` defines Pydantic v2 models for request-level campaign
configuration, campaign briefs, metric constraints, and eligible placements.
`extraction/campaign_parser.py` maps explicit request fields and labeled brief
fields into those models. When the structured secondary constraint is incomplete,
the parser may normalize a narrowly supported natural-language form; ambiguous
text is flagged for review rather than guessed. The planner fails closed for
review-required configuration and leaves its known budget unallocated.

The eight-column scored CSV contract is unchanged. For valid inputs in the
provided 500-case dataset, structured validation is recorded in each retrieval
trace. Pydantic is declared in `requirements.txt`.

## Constrained budget optimization

After the existing eligibility, protected-metric, cutoff, creative-approval,
and spend-cap gates, `optimization/budget_optimizer.py` uses SciPy's linear
optimizer to compare supported spend segments jointly. Each segment is bounded
by the spend of a matching historical delivery with settled outcomes and a
passing protected metric; the planner does not extrapolate beyond that
delivery's spend. Segment response rates are historical estimates, not causal
forecasts. The optimizer enforces campaign, placement, and scope caps and
leaves unsupported or negative-value spend unallocated.

If delivery-level evidence is incomplete, the solver is unavailable, or a
request uses the special full-budget reservation format, the original ranked
allocator remains the explicit fallback. The trace records the optimization
status and a ranked-baseline comparison. The full evaluator summarizes
estimated outcome and net-value changes, budget utilization, and runtime;
these diagnostics do not replace the per-case hard-constraint checks.

The implementation reads the request CSV, campaign briefs, all eight SQLite evidence sources, and the local media files referenced by eligible client creatives. It filters delivery and reporting evidence to each request's `as_of` cutoff, and reports confirmed versus unsettled metrics separately. Budget allocation is guarded by campaign ownership, audience eligibility, the latest effective spend caps, signed creative approvals, confirmed secondary-metric evidence, and request-specific budget limits. Unused budget stays unallocated.

Completed A/B tests are reconstructed from their delivery assignments, including per-arm spend, qualifying outcomes, and the numerator/denominator for the protected metric. Proposed tests change one creative dimension and keep the market, eligible audience, placement, offer, and measurement window fixed. Where signed quotes include audience minimums, availability, delivery throughput, review time, start dates, and cost, the agent checks the sample, budget, and result-deadline feasibility before selecting a slot. Creative files are read locally. Pillow extracts a coarse foreground light/dark pixel summary for signed image-tone requirements; this is not product, logo, or semantic scene recognition. Video segment reports provide playback windows and engagement, not scene content, so the agent withholds spend when an active approval requires confirming which scene appeared in the actually played footage.

## Run

From the repository root in PowerShell:

```powershell
python .\code\main.py
python .\code\evaluation\main.py
```

Install the single image-analysis dependency from the code directory before running:

```powershell
python -m pip install -r .\code\requirements.txt
```

The first command writes `output.csv` and `code/agent_traces.jsonl`. The evaluator writes `code/evaluation/evaluation.md` and `code/evaluation/usage_report.md`.

The current full-dataset run used no language-model endpoint because none was configured; its usage report records zero model calls and tokens. Configure an approved endpoint before rerunning if you want semantic reranking in the final predictions.

Run the included focused tests:

```powershell
python -m unittest discover -s .\code\tests -v
```

To run a different request file without changing the source dataset:

```powershell
python .\code\main.py --requests .\dataset\sample_marketing_requests.csv --output .\sample-output.csv --traces .\sample-traces.jsonl
```

## Optional language-model ranking

The default run is offline and reproducible. If you have an authorized OpenAI-compatible endpoint, the planner can use the model to semantically rerank only candidates that already pass the hard evidence and secondary-limit filters. The model cannot add candidates, create evidence, waive a limit, or change the budget guards. Configure these environment variables outside the submission archive:

```powershell
$env:CAMPAIGN_LLM_ENDPOINT = "https://your-approved-endpoint/v1/chat/completions"
$env:CAMPAIGN_LLM_MODEL = "your-model-name"
$env:CAMPAIGN_LLM_PROVIDER = "provider-name"
$env:CAMPAIGN_LLM_API_KEY = "your-secret"
```

If the endpoint returns token usage and both price variables are set, the run-specific usage report includes the measured tokens and estimated cost:

```powershell
$env:CAMPAIGN_LLM_INPUT_COST_PER_MILLION = "0"
$env:CAMPAIGN_LLM_OUTPUT_COST_PER_MILLION = "0"
```

The model may make the ranking nondeterministic despite temperature zero. Its validated order and returned usage are recorded per request. Never place credentials in the repository or submission archive.

## Evaluation

The evaluator checks all 500 scored case IDs, CSV schema and JSON arrays, budget reconciliation, eligible scopes, campaign ad ownership, scope and ad-specific spend caps, and confirmed secondary-limit compliance for every funded placement. It independently recomputes delivery spend, settled outcome counts, cost per outcome, and secondary rates from their underlying reports. For full-budget alternatives, it also recomputes projected whole outcomes, signed contribution after incentive, net value, and the winning reservation. It checks citation IDs and dates, test-arm support, and trace coverage for scoped deliveries and locally read creative assets. The 37 worked examples are used for allocation calibration; they are not hardcoded into the planner.

Automated checks verify evidence provenance and hard constraints, not causal certainty or guaranteed future performance. Review the generated recommendations before committing client spend.

## Statistical Uncertainty, Creative Intelligence, and Experimentation

- **Statistical uncertainty (`campaign_statistics/uncertainty.py`)**: Computes Wilson score confidence intervals, Beta-Binomial posteriors, and exact Poisson cost-per-outcome intervals, plus configurable evidence confidence categories (`ConfidencePolicy`). `require_secondary_interval_pass=False` preserves challenge-compatible allocations while flagging overlapping intervals; setting `require_secondary_interval_pass=True` withholds spend when the confidence interval overlaps the limit.
- **Multimodal creative intelligence (`creative/`)**: Adds checksum-keyed caching, safe asset integrity/path checks, optional PaddleOCR/Tesseract text checks, optional vision API support, video timestamp/segment alignment, and human-review flagging.
- **Experimentation engine (`experiments/`)**: Adds two-proportion z-tests, Fisher's exact tests, Bayesian Beta-Binomial comparison, Holm-Bonferroni adjustment, sample-size and duration estimation, design-isolation checks, and configurable experiment verdicts.
- **Full-stack app & operations (`backend/`, `frontend/`, `operations/`)**: Provides FastAPI endpoints, RBAC authentication, rate limiting, SQLite run/approval persistence, health/metrics endpoints, and a React + TypeScript + Recharts dashboard.
- **Advanced evaluation (`evaluation/report_generator.py`)**: Runs data-quality audits, adversarial tests, optimization benchmarks, Monte Carlo statistical validation, regression checks, and measured runtime/memory benchmarks.

