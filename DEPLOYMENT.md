# Production Deployment Guide

This guide covers local development, Docker Compose containerized deployment, security/authentication configuration, Linux OCR & FFmpeg support, SQLite persistence, cloud hosting recommendations, health checks, and operations for **Are the Campaigns Working? — AI-Powered Marketing Budget Optimization Agent**.

---

## 1. System Requirements

- **Python:** `3.13` (supported version in `backend/Dockerfile` and tested on `3.13.1`)
- **Node.js / npm:** Node `22+` (LTS/Docker build image `node:22-alpine`, tested locally on `v25.2.1` / npm `11.14.1`)
- **Container Runtime:** Docker Engine `24+` with Docker Compose v2 (`docker compose`) for containerized deployment
- **Recommended Cloud Compute (Single-Node):** 2 vCPU, 2–4 GB RAM (sufficient for SciPy HiGHS optimization, Tesseract OCR, and FFmpeg keyframe extraction), plus persistent disk storage mounted at `/app/backend/data`
- **Optional External Services:** HTTPS reverse proxy / load balancer (TLS termination), and optional OpenAI-compatible LLM/Vision endpoints (`CAMPAIGN_LLM_*`, `CAMPAIGN_VISION_*`)

---

## 2. Environment Variables

Copy `.env.example` to `.env` and replace all placeholder values before starting production containers. **Never commit `.env` or real secrets to Git.**

| Variable | Required in Prod | Default | Purpose |
| --- | --- | --- | --- |
| `CAMPAIGN_ENV` | Yes | `production` (Compose) / `development` (local) | Enables fail-closed auth enforcement and sanitized `/ready` output when set to `production` |
| `CAMPAIGN_AUTH_REQUIRED` | Yes | `true` (forced in `production`) | Enforces authentication on all `/api/*` routes (except `/api/auth/session`, `/api/auth/login`, `/api/auth/logout`) |
| `CAMPAIGN_API_KEYS` | Yes | *(empty)* | Comma-separated `token:role` pairs (`viewer`, `analyst`, `approver`, `admin`). Startup refuses in `production` if empty |
| `CAMPAIGN_SESSION_SECRET` | Yes | *(empty)* | 32+ byte random HMAC key (`openssl rand -hex 32`) signing `HttpOnly` browser session cookies |
| `CAMPAIGN_SESSION_TTL_SECONDS` | No | `28800` | Session cookie lifetime in seconds (8 hours default) |
| `CAMPAIGN_COOKIE_SECURE` | No | `true` in prod | Adds `Secure` flag to cookies. Keep `true` behind HTTPS; set `false` **only** when testing plain HTTP locally |
| `TRUST_PROXY_HEADERS` | No | `true` in prod | Trusts `X-Forwarded-*` **only** from peers inside `TRUSTED_PROXY_CIDRS` (parsed right-to-left) |
| `TRUSTED_PROXY_CIDRS` | No | Loopback + RFC1918 CIDRs | Comma-separated proxy IP/CIDR allowlist for forwarded headers |
| `LOGIN_MAX_ATTEMPTS_PER_WINDOW` / `LOGIN_WINDOW_SECONDS` | No | `10` / `300` | Per-IP brute-force lockout threshold on `POST /api/auth/login` (`429 Retry-After`) |
| `RATE_LIMIT_PER_MINUTE` | No | `120` | Sliding-window request limit per client IP |
| `MAX_CONCURRENT_ANALYSES` | No | `4` | Bounded concurrent `CampaignAgent` analysis slots; excess bursts receive HTTP `503` with `Retry-After: 5` |
| `CORS_ALLOWED_ORIGINS` | Yes | `http://localhost:3000,http://127.0.0.1:3000` (Compose) | Allowed browser origins (set to `https://your-domain.example` in cloud deployment) |
| `LOG_LEVEL` | No | `INFO` | Python structured JSON logger level |
| `CAMPAIGN_DATASET_DIR` | No | `dataset/` | Override dataset directory containing briefs, CSVs, media, and read-only SQLite DBs |
| `CAMPAIGN_RUN_DB_PATH` | No | `backend/data/app_state.sqlite` | Persistent SQLite database path for analysis runs and human approvals |
| `CAMPAIGN_LLM_*` / `CAMPAIGN_VISION_*` | No | *(empty)* | Optional external LLM/Vision endpoint URLs, model IDs, keys, and token cost rates (`$0` offline fallback when unset) |

---

## 3. Local Development Setup

### Backend + Decision Engine
```powershell
python -m pip install -r .\code\requirements.txt
$env:PYTHONPATH = "$(Get-Location);$(Get-Location)\code"
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

### Frontend Dashboard
```powershell
cd frontend
npm ci
npm run dev
```
Open `http://127.0.0.1:5173`. Or run both together on Windows using `.\start_demo.ps1`.

### Preflight & Regression Checks
```powershell
python -m unittest discover -s .\code\tests -v
$env:PYTHONPATH = "code"; python .\code\operations\preflight.py
cd frontend; npm run build
```

---

## 4. Docker Installation Requirements

On Linux/macOS/Windows servers deploying with containers:
- Install **Docker Engine** and the **Docker Compose v2 plugin** (`docker compose version`).
- Note: Docker was **not** available on the local Windows build host used during development, so run the Docker commands in Section 5 directly on your Docker-enabled host before public rollout.

---

## 5. Docker Deployment Commands

1. Create and configure `.env` with strong random tokens:
   ```bash
   cp .env.example .env
   # Generate tokens (example on Linux/macOS):
   # openssl rand -hex 24   -> use distinct values for viewer, analyst, approver, admin in CAMPAIGN_API_KEYS
   # openssl rand -hex 32   -> set as CAMPAIGN_SESSION_SECRET
   ```
   *(If testing `http://localhost:3000` locally without TLS, set `CAMPAIGN_COOKIE_SECURE=false` and `CORS_ALLOWED_ORIGINS=http://localhost:3000,http://127.0.0.1:3000` in `.env`. Keep `CAMPAIGN_COOKIE_SECURE=true` behind HTTPS in production.)*

2. Validate Compose configuration, build images, and start in detached mode:
   ```bash
   docker compose config
   docker compose build
   docker compose up -d
   ```

3. Verify container health and logs:
   ```bash
   docker compose ps
   docker compose logs --tail=100 backend frontend
   ```

---

## 6. Production Authentication Setup

- **Fail-Closed Enforcement:** When `CAMPAIGN_ENV=production`, `backend/app/main.py` refuses startup unless `CAMPAIGN_AUTH_REQUIRED=true` and `CAMPAIGN_API_KEYS` is non-empty.
- **Role Hierarchy:**
  - `viewer`: read campaigns, overviews, evidence, experiments, and creative media (`/api/media/{ad_id}`).
  - `analyst`: everything in `viewer` + `POST /api/analysis/run`.
  - `approver`: everything in `analyst` + `POST /api/approvals`.
  - `admin`: full access + `GET /api/admin/health` detailed DB diagnostics.
- **Browser & Media Cookie Auth:** The React UI signs in via `POST /api/auth/login`, setting an `HttpOnly`, `SameSite=Lax` HMAC-SHA256 session cookie (`campaign_session` with a `jti` revoked server-side in SQLite on `/api/auth/logout`) alongside a double-submit `campaign_csrf` cookie verified via `X-CSRF-Token` and `Origin` checks on mutations. Browser `fetch()` requests (`credentials: 'include'`) and `<img src="/api/media/...">` / `<video src="/api/media/...">` tags inherit the session cookie without storing tokens in JavaScript or `localStorage`.
- **Network Isolation:** In `docker-compose.yml`, `backend` uses internal `expose: ["8000"]` rather than publishing `8000:8000`, so only Nginx (`frontend`) can reach the backend directly.
- **Programmatic Clients:** Continue using `X-API-Key: <token>` or `Authorization: Bearer <token>`.

---

## 7. Persistent Storage Configuration & Scaling Notes

- **Evidence Databases (`dataset/*.sqlite`):** Immutable snapshots opened strictly read-only (`uri=True`, `mode=ro`).
- **Application State (`backend_data` volume -> `/app/backend/data/app_state.sqlite`):** Stores interactive analysis runs (`analysis_runs`) and audit approval records (`approvals`) in SQLite **WAL mode** with `busy_timeout=5000` and composite indexes.
- **Online Backup Command:**
  ```bash
  docker compose exec backend python -c "import sqlite3; src=sqlite3.connect('/app/backend/data/app_state.sqlite'); dst=sqlite3.connect('/app/backend/data/app_state.backup.sqlite'); src.backup(dst); dst.close(); src.close()"
  ```
- **Multi-Instance Scaling Note:** SQLite + in-memory rate limiting (`RateLimitMiddleware`) + in-memory metrics (`MetricsRegistry`) assume **1 backend container** backed by a persistent disk volume (`backend_data`). If you later scale horizontally across multiple replicas behind a load balancer, migrate `RunStore` to PostgreSQL and `RateLimitMiddleware` to Redis rather than sharing an SQLite file over network filesystems.

---

## 8. OCR and FFmpeg Setup (Linux vs. Windows)

- **Inside Docker (`backend/Dockerfile`):** Uses `python:3.13-slim` with `tesseract-ocr`, `ffmpeg`, and `pytesseract` installed at image build time. `OCREngine` automatically detects `tesseract` via `shutil.which` and `video_analyzer.py` uses `ffmpeg` to extract timestamped keyframes.
- **Local Windows Host:** Uses Windows-native WinRT OCR (`_WinRTOCRWorker`) and WPF `MediaPlayer` (`_WindowsMediaWorker`) automatically when `sys.platform == "win32"`.
- **Fallback Behavior:** If neither local binaries (`tesseract`/`ffmpeg`) nor optional `CAMPAIGN_VISION_*` cloud endpoints exist, creative QA degrades safely with explicit warnings and sets `review_required=True` rather than claiming heuristic checks are OCR or vision AI.

---

## 9. Recommended Cloud Hosting Architecture (Render & Railway Ready)

The repository includes a unified, single-container production build (`Dockerfile.cloud`, `deploy/cloud-nginx.conf.template`, `deploy/cloud-entrypoint.sh`) that runs non-root (`uid=10001`), binds Nginx to dynamic `$PORT`, proxies `/api/*`, `/health`, and `/ready` internally to `127.0.0.1:8000` Uvicorn (keeping backend port `8000` unexposed publicly), and includes `tesseract-ocr` + `ffmpeg`.

### Option A — Deploy on Render (Blueprint via `render.yaml`)
1. Sign in to [Render](https://dashboard.render.com/), choose **New + -> Blueprint**, and select your GitHub repository (`Vansh-ai406/hackerrank-orchestrate-december26`, branch `main`).
2. Render automatically reads `render.yaml` (`Dockerfile.cloud`, `/health` healthcheck, 1 GB persistent disk at `/app/backend/data`, `starter` plan).
3. Enter the three prompted secret environment variables:
   - `CAMPAIGN_API_KEYS` (generated `token:role` pairs)
   - `CAMPAIGN_SESSION_SECRET` (generated 64-hex-char random secret)
   - `CORS_ALLOWED_ORIGINS` (`https://<your-render-service>.onrender.com`)
4. Click **Apply / Deploy** and verify `https://<your-render-service>.onrender.com/ready` returns `{"status":"ready","healthy":true}`.

### Option B — Deploy on Railway (`railway.toml`)
1. Sign in to [Railway](https://railway.com/), click **New Project -> Deploy from GitHub Repo**, and select `Vansh-ai406/hackerrank-orchestrate-december26` (Railway reads `railway.toml` -> `Dockerfile.cloud`, single replica, `/health` healthcheck).
2. Under **Service -> Volumes**, add a Volume mounted at `/app/backend/data`.
   - **Important (Non-Root Volume Security):** Railway mounts volumes as `root:root (0755)`, and unlike Kubernetes has no `fsGroup` mount-UID setting. **Do NOT set `RAILWAY_RUN_UID=0`** (that would run Uvicorn and Nginx as `root`). Instead, `deploy/cloud-entrypoint.sh` starts PID 1 without `USER appuser` solely to run `chown -R 10001:10001 /app/backend/data && chmod 700 /app/backend/data`, then permanently drops privileges with `exec setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs` so both `uvicorn` and `nginx` run strictly as non-root `appuser` (`uid=10001`). *(If your security policy forbids even a 1 ms PID 1 `chown` bootstrap, the platform alternative is migrating `RunStore` to managed Railway PostgreSQL instead of a local SQLite disk volume.)*
3. Under **Service -> Variables**, set:
   - `CAMPAIGN_ENV=production`
   - `CAMPAIGN_AUTH_REQUIRED=true`
   - `CAMPAIGN_COOKIE_SECURE=true`
   - `TRUST_PROXY_HEADERS=true`
   - `TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10`
   - `CAMPAIGN_API_KEYS=<viewer_tok>:viewer,<analyst_tok>:analyst,<approver_tok>:approver,<admin_tok>:admin`
   - `CAMPAIGN_SESSION_SECRET=<64-hex-char-random-secret>`
   - `CORS_ALLOWED_ORIGINS=https://<your-railway-domain>.up.railway.app`
   *(Remove any `RAILWAY_RUN_UID` variable if previously added.)*
4. Generate a public domain under **Settings -> Networking** and confirm `/ready` returns `{"status":"ready","healthy":true}`.

### Production Preflight Command
```bash
PYTHONPATH=code python code/operations/preflight.py --production
```

---

## 10. Health-Check Verification

```bash
# Public liveness
curl -fsS http://127.0.0.1:3000/health
# Expected: {"status":"ok"}

# Readiness (returns minimal status/healthy in production; full diagnostics dev-only)
curl -fsS http://127.0.0.1:3000/ready
# Expected: {"status":"ready","healthy":true}

# Admin diagnostics (requires admin token)
curl -fsS -H "X-API-Key: $ADMIN_TOKEN" http://127.0.0.1:3000/api/admin/health
```

---

## 11. Troubleshooting Common Errors

| Symptom | Likely Cause | Resolution |
| --- | --- | --- |
| Backend exits immediately (`Production startup refused`) | `CAMPAIGN_ENV=production` without `CAMPAIGN_API_KEYS` | Set `CAMPAIGN_API_KEYS` in `.env` with `token:role` pairs |
| Browser stays on Sign-In screen after submitting valid token | `CAMPAIGN_COOKIE_SECURE=true` accessed over plain `http://` | Access over HTTPS in production, or temporarily set `CAMPAIGN_COOKIE_SECURE=false` for local `http://localhost:3000` testing |
| `403` on `/api/analysis/run` or `/api/approvals` | Logged-in token has insufficient RBAC role (`viewer` vs `analyst`/`approver`) | Sign out and sign in with an `analyst` (analysis), `approver` (approvals), or `admin` token |
| `503 Server is currently processing maximum concurrent analyses` | Burst exceeds `MAX_CONCURRENT_ANALYSES` | Retry after `Retry-After` seconds or increase `MAX_CONCURRENT_ANALYSES` paired with more vCPU/RAM |
| Media image/video fails after upgrade | Unauthenticated browser session | Sign in via Workspace Sign-In card so the `campaign_session` cookie is set |

---

## 12. Stop, Restart, and Update

```bash
# Stop gracefully (triggers SIGTERM cleanly)
docker compose down

# Pull latest code, rebuild images, and restart preserving backend_data volume
git pull origin main
docker compose build
docker compose up -d
```
