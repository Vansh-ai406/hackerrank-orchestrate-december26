# System Architecture & Operations Guide

## 1. Original vs Upgraded Architecture

### Original Baseline
- Single-module deterministic planner (`code/agent.py`) reading CSV, Markdown briefs, and 8 SQLite files.
- Regex-based request parsing, heuristic ranked allocation, Pillow pixel-tone summary, basic A/B arm reconstruction, and static `demo-preview/` HTML viewer.

### Upgraded Modular Decision-Support System
1. **Data Ingestion & Structured Configuration (`code/models/`, `code/extraction/`)**
   - Pydantic v2 models (`CampaignConfig`, `MetricConstraint`, `CampaignBrief`, `EligiblePlacement`) normalize variant phrasings, reject malformed budgets/operators, and flag ambiguous or conflicting requirements for human review.
2. **Evidence Retrieval (`code/agent.py`)**
   - Read-only SQLite evidence retrieval (`mode=ro`) filtered strictly by `as_of` cutoff and case scope.
3. **Statistical Confidence & Uncertainty (`code/campaign_statistics/uncertainty.py`)**
   - Wilson score intervals (`wilson_interval`), Beta-Binomial posteriors (`beta_binomial_posterior`), Garwood exact Poisson cost-per-outcome intervals (`poisson_cost_interval`), configurable confidence categories, and optional conservative CI gating (`ConfidencePolicy.require_secondary_interval_pass`).
4. **Multimodal Creative Intelligence (`code/creative/`)**
   - Checksum- and model-version-keyed `AssetCache`, safe image/video decoding (`image_analyzer.py`, `video_analyzer.py`), optional PaddleOCR/Tesseract integration (`ocr_engine.py`), optional OpenAI-compatible vision client (`vision_client.py`), and human-review validation (`creative_validator.py`).
5. **Constrained Budget Optimization (`code/optimization/budget_optimizer.py`)**
   - `scipy.optimize.linprog` joint optimization across historical delivery spend segments with diminishing-return piecewise-linear modeling, preserving hard constraints and retaining the ranked allocator as fallback.
6. **Experimentation Engine (`code/experiments/`)**
   - Two-proportion z-test, Fisher's exact test, Bayesian Beta-Binomial quadrature, Holm-Bonferroni adjustment, sample-size & duration estimation, design-isolation checks, and configurable 6-way verdicts.
7. **Full-Stack API & Dashboard (`backend/app/`, `frontend/src/`)**
   - FastAPI backend delegating directly to `CampaignAgent` via `DecisionService`, SQLite `RunStore` persistence, RBAC auth (`viewer`, `analyst`, `approver`, `admin`), rate limiting, and React + TypeScript + Recharts 6-page dashboard with human approval workflow (`GENERATED -> PENDING_REVIEW -> APPROVED / REJECTED / NEEDS_REVISION`).
8. **Production Operations & Advanced Evaluation (`code/operations/`, `code/evaluation/`)**
   - Structured JSON logging with secret redaction, reproducible audit records, `/health` & `/ready` & `/api/metrics` observability, Docker/Compose templates, and Stage 8 data quality, adversarial, Monte Carlo statistical validation, optimization benchmarking, regression, and performance reporting.

## 2. Running Locally

### Challenge CLI & Evaluator
```powershell
python -m pip install -r .\code\requirements.txt
python .\code\main.py
python .\code\evaluation\main.py
python .\code\evaluation\report_generator.py
```

### Full-Stack Backend & Frontend
```powershell
# Terminal 1: FastAPI Backend
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# Terminal 2: React Dashboard
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173` in a browser.

## 3. Environment Configuration
Copy `.env.example` to `.env` (never commit secrets). Key variables:
- `CAMPAIGN_AUTH_REQUIRED`: `false` (dev) or `true` (enforce `X-API-Key` / Bearer auth).
- `CAMPAIGN_API_KEYS`: comma-separated `token:role` pairs (`viewer`, `analyst`, `approver`, `admin`).
- `CORS_ALLOWED_ORIGINS`: allowed frontend origins.
- `RATE_LIMIT_PER_MINUTE`: per-client request limit.
- `CAMPAIGN_LLM_*` / `CAMPAIGN_VISION_*`: optional external LLM/vision endpoint settings.

## 4. Database Backup & Restore
- **Evidence databases (`dataset/*.sqlite`)**: Opened strictly read-only (`uri=True`, `mode=ro`); treat as immutable source snapshots.
- **Run & approval store (`backend/data/app_state.sqlite`)**: Uses SQLite WAL mode. Back up safely using SQLite's online backup API while the server is running:
```powershell
python -c "import sqlite3; src=sqlite3.connect('backend/data/app_state.sqlite'); dst=sqlite3.connect('backend/data/app_state.backup.sqlite'); src.backup(dst); dst.close(); src.close()"
```
In Docker Compose, `backend_data` volume persists `/app/backend/data`.

## 5. Known Limitations
- Historical-segment projections are descriptive estimates, not causal predictions.
- Local OCR (`paddleocr`/`pytesseract`) and video frame extraction (`cv2`/`ffmpeg`) are optional; when absent, deterministic metadata/segment checks run and flag frame-level checks for human review.
- Container execution via `docker-compose.yml` was not tested locally where `docker` is unavailable.
- Recommendations never execute advertising spend automatically; human authorization is always required.
