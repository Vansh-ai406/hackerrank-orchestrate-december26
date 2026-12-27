# HackerRank Orchestrate - December 2026

## Are the Campaigns Working?

Build an agent that tells a marketing agency where to spend its clients’ remaining campaign budgets.

Across 30 client campaigns, decide which ads to fund, where to run them, and how much to spend. Use each client’s goal, the metric they need to protect, and the evidence available at the decision date.

Inspect the copy, image, or video when it could change your recommendation. Use completed A/B comparisons to explain what the evidence supports, or propose a future test when the client needs more evidence.

Read [`problem_statement.md`](./problem_statement.md) for the complete challenge contract.

---

## Quick Start

Clone the repository and open it at the root.

```bash
git clone https://github.com/interviewstreet/hackerrank-orchestrate-december26.git
cd hackerrank-orchestrate-december26
```

Start your AI coding tool from the repository root. Follow the per-turn logging format in [`AGENTS.md`](./AGENTS.md).

Build your agent and evaluator in `code/`. Use the Python starter files or another language, and document your setup and run commands in your solution README.

- Read the supplied files in `dataset/` and use the sample requests and worked plans to check your implementation.
- Generate one campaign plan for each request in `dataset/marketing_requests.csv`. Write the generated file to `output.csv` in the repository root.
- Run your evaluator on the agent traces for the scored requests and include the results in `code.zip`.

After implementing the Python starter, run it with the command below.

```bash
python3 code/main.py
```

The blank template at [`dataset/output.csv`](./dataset/output.csv) shows the required header. Submit the `output.csv` generated at the repository root.

---

## Dataset

The supplied performance figures are synthetic. Each request is a separate client decision from the campaign archive. Use `case_id` to find the evidence for that request and `campaign_id` to find the shared brief.

| File or folder | Contents |
| --- | --- |
| [`marketing_requests.csv`](./dataset/marketing_requests.csv) | 500 scored requests with decision dates, budgets, and metric rules |
| [`sample_marketing_requests.csv`](./dataset/sample_marketing_requests.csv) | 37 sample requests |
| [`sample_output.csv`](./dataset/sample_output.csv) | 37 worked plans matched to the sample requests by `case_id` |
| [`campaign_briefs/`](./dataset/campaign_briefs/) | Goals, target audiences, success criteria, budgets, and deadlines for 30 campaigns |
| [`ads.sqlite`](./dataset/ads.sqlite) | Client and competitor ad copy, call-to-action labels, and media paths |
| [`media/`](./dataset/media/) | Creative assets referenced in the ad catalog |
| [`case_scopes.sqlite`](./dataset/case_scopes.sqlite) | Markets, audiences, placements, eligibility, and scope caps |
| [`delivery_report.sqlite`](./dataset/delivery_report.sqlite) | Ads that ran, delivery dates, impressions, engagement, and spend |
| [`outcome_reports.sqlite`](./dataset/outcome_reports.sqlite) | Funnel counts and qualifying outcomes by reporting date |
| [`secondary_reports.sqlite`](./dataset/secondary_reports.sqlite) | Secondary metric counts, denominators, and observation windows |
| [`ad_limits.sqlite`](./dataset/ad_limits.sqlite) | Ad-specific spending and fulfillment limits |
| [`ab_tests.sqlite`](./dataset/ab_tests.sqlite) | Completed A/B comparisons and the deliveries assigned to each arm |
| [`video_segment_metrics.sqlite`](./dataset/video_segment_metrics.sqlite) | Playback and CTA engagement by timestamp range for selected videos |
| [`output.csv`](./dataset/output.csv) | Blank submission template |

See the [problem statement](problem_statement.md#input) for how to use the request fields and reporting cutoff.

---

## Output

Write `output.csv` with these columns in this exact order.

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

Include exactly 500 data rows, one per scored `case_id`. Each plan gives the recommended ad variants, scopes, and amounts, plus the unallocated budget, supporting metrics and citations, and a brief rationale. Include a creative recommendation or A/B comparison where the request calls for one.

Each `_json` column holds a JSON array of objects. Use `[]` for an empty array, `null` for a pending or undefined value, and `0` for a measured zero. Use the [JSON field guide](./dataset/output_json.md) as references.

---

## Full-Stack Decision-Support System & Production Architecture

In addition to the offline challenge CLI (`code/main.py`) and evaluator (`code/evaluation/main.py`), this repository includes a modular 8-stage decision-support platform:

- **Core Decision Engine (`code/`):**
  - **Structured Config (`code/models/`, `code/extraction/`):** Pydantic v2 normalization and ambiguity detection across campaign briefs and request limits.
  - **Constrained Optimization (`code/optimization/budget_optimizer.py`):** Piecewise-linear diminishing-returns spend optimization using SciPy `linprog` (HiGHS), with ranked allocator fallback.
  - **Statistical Uncertainty (`code/campaign_statistics/uncertainty.py`):** Wilson score intervals, Beta-Binomial posteriors, and Garwood exact Poisson cost intervals.
  - **Multimodal Creative QA (`code/creative/`):** SHA-256 asset caching, OCR extraction (Windows WinRT locally; `tesseract-ocr`/`pytesseract` or PaddleOCR on Linux), video keyframe sampling (`ffmpeg` on Linux; WPF `MediaPlayer` locally), CTA alignment, and optional Vision API client.
  - **Experimentation Engine (`code/experiments/`):** Two-proportion z-test, Fisher's exact test, Bayesian Beta-Binomial comparisons, Holm-Bonferroni correction, design-isolation checks, and sample-size/duration planning.
  - **Operations & Benchmarking (`code/operations/`, `code/evaluation/`):** Structured redacted logging, readiness checks, adversarial tests, Monte Carlo calibration checks, and latency/memory telemetry.
- **FastAPI Backend (`backend/app/`):** RBAC + `HttpOnly` signed session cookie authentication, rate limiting, SQLite WAL persistence (`backend/data/app_state.sqlite`), media streaming, and human approval workflow (`GENERATED -> PENDING_REVIEW -> APPROVED / REJECTED / NEEDS_REVISION`). No automatic ad spend is ever executed.
- **React Dashboard (`frontend/src/`):** Lazy-loaded TypeScript + Vite + Recharts UI across 6 views (`OverviewPage`, `CampaignDetailsPage`, `BudgetAllocationPage`, `CreativeIntelligencePage`, `ExperimentationPage`, `DecisionExplanationPage`).

### Dashboard Views (Local / Deployed UI)

1. `1. Overview` — Portfolio KPIs, budget utilization chart, recent runs, and quick case runner.
2. `2. Campaign Details` — Markdown campaign brief, eligible markets, constraints, and full override analysis form.
3. `3. Budget Allocation` — Recommended placement spend charts, expected outcomes, and optimization solver diagnostics.
4. `4. Creative Intelligence` — Image preview, sampled video keyframe filmstrip, OCR text extraction, CTA checks, and review flags.
5. `5. Experimentation` — Arm-level A/B comparisons, statistical significance tests, isolation status, and test sizing plans.
6. `6. Decision Explanation` — Selected vs. rejected reasoning, evidence citations, reproducibility audit IDs, and human approval controls.

*(UI screenshots can be captured from `http://localhost:5173` locally or `http://localhost:3000` under Docker Compose.)*

### Quick Local & Container Deployment

- **Architecture details:** See [`ARCHITECTURE.md`](./ARCHITECTURE.md)
- **Full cloud & Docker production guide:** See [`DEPLOYMENT.md`](./DEPLOYMENT.md)

```powershell
# Run automated test suite (59 tests) and deployment preflight
python -m unittest discover -s .\code\tests -v
$env:PYTHONPATH = "code"; python .\code\operations\preflight.py

# Start local interactive backend (:8000) + React UI (:5173)
.\start_demo.ps1

# Or build & launch hardened production containers (requires Docker + .env)
docker compose up -d --build
```

### Known Limitations

- Docker Compose build/runtime has been validated statically and via Nginx/Dockerfile config checks, but **Docker Engine was not installed locally**, so `docker compose up --build` must be run once on a Docker host before public deployment.
- Live external LLM/Vision inference (`CAMPAIGN_LLM_*`, `CAMPAIGN_VISION_*`) is optional and disabled by default (`$0` API cost); creative QA falls back safely to deterministic checks when disabled.
- Single-instance SQLite (`RunStore`) and in-memory rate limiting target single-node container hosting with a persistent disk volume; horizontal multi-replica scaling requires migrating to PostgreSQL and Redis (detailed in [`DEPLOYMENT.md`](./DEPLOYMENT.md)).

---

## Evaluation

Scoring considers whether each plan uses eligible ads and placements, reconciles to the request budget, and supports the client’s objective and secondary limit. It also considers whether the metrics, creative recommendations, comparison findings or test proposals, citations, and rationale follow from the evidence available by `as_of`.

Build and run an evaluator on your agent’s full scored run. Check how the agent retrieved evidence, reasoned about the available results, and reached its final decision. Include the following files in `code.zip`.

```text
evaluation/evaluation.md
evaluation/usage_report.md
```
---

## Chat Transcript

Keep an append-only `log.txt` beside `AGENTS.md`. Each turn should include `User Prompt`, `Agent Response Summary`, `Actions`, and `Context`. Mark any summaries, omissions, and redactions. Follow the [development transcript format](./AGENTS.md#development-transcript).

Export the coding-agent sessions you used to build the solution into `agent-trace.zip`. Put it alongside `log.txt` at the root of `chat_transcript.zip`. Follow the [trace export instructions](./agent_trace_instructions.md).

```text
chat_transcript.zip
├── log.txt
└── agent-trace.zip
```

---

## Packaging and Submission

| Item | Description |
| --- | --- |
| `code.zip` | Runnable agent, evaluator, and tools, plus prompts, dependencies, configuration templates, a solution README, scored agent traces, and both evaluation reports |
| `output.csv` | Generated campaign plans for the 500 scored requests |
| `chat_transcript.zip` | Development log and exported coding-agent session traces |

Include setup instructions and commands to reproduce `output.csv` and the evaluator results in your solution README. Explain how your agent uses comparisons, how your evaluator reviews decisions, and any nondeterminism that affects reproducibility.

From the repository root, archive the contents of `code/` so the reports land at `evaluation/evaluation.md` and `evaluation/usage_report.md` inside the ZIP. Follow the [Code ZIP instructions](SUBMISSION.md#code-zip) to exclude local files, and move any earlier `code.zip` aside before packaging.

**macOS and Linux**

```bash
(cd code && zip -r ../code.zip . -x '__pycache__/*' '*/__pycache__/*' '.venv/*' '*/.venv/*' 'node_modules/*' '*/node_modules/*')
```

**Windows PowerShell**

```powershell
Compress-Archive -Path .\code\* -DestinationPath .\code.zip
```

### Submit with Orchestrate MCP

1. Open the [December challenge](https://www.hackerrank.com/contests/hackerrank-orchestrate-december26/challenges/are-the-campaigns-working), click **Setup MCP**, and follow the instructions for your coding assistant. If prompted, sign in with the HackerRank account you registered with and authorize the connection.
2. Open this repository in your assistant. When your solution is ready, ask **“Help me prepare my December Orchestrate submission.”** Your assistant can check the live requirements and help prepare `code.zip`, `output.csv`, and `chat_transcript.zip` using [SUBMISSION.md](SUBMISSION.md).
3. Review the files, then ask **“Upload my prepared files and ask me before final submission.”** Check the file list and any warnings before confirming. After final submission, complete the AI interview before its deadline.

You can also upload directly on the challenge page. See [Step 3 · Submit your work](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate?lang=en#step-3-submit-your-work) for both options.
