"""FastAPI application entry point with production security, health, and observability."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

REPO_ROOT = Path(__file__).resolve().parents[2]
CODE_DIR = REPO_ROOT / "code"
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from backend.app.api.routes import router as api_router  # noqa: E402
from backend.app.middleware.rate_limit import RateLimitMiddleware  # noqa: E402
from backend.app.middleware.request_logging import RequestObservabilityMiddleware  # noqa: E402
from backend.app.services.decision_service import DecisionService  # noqa: E402
from operations.health import check_system_health  # noqa: E402
from operations.logging_config import configure_logging  # noqa: E402
from operations.monitoring import MetricsRegistry  # noqa: E402
from operations.settings import AppSettings, load_settings  # noqa: E402


def create_app(
    dataset_dir: Path | None = None,
    run_db_path: Path | None = None,
    output_csv_path: Path | None = None,
    settings: AppSettings | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    app = FastAPI(
        title="Marketing Budget Optimization Decision-Support API",
        version="2.0.0",
        description="Evidence-grounded campaign analysis, statistical confidence, multimodal creative QA, and human approval workflow.",
    )
    app.state.settings = cfg
    app.state.logger = configure_logging(cfg.log_level)
    app.state.metrics = MetricsRegistry()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.cors_allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    )
    app.add_middleware(RateLimitMiddleware, requests_per_minute=cfg.rate_limit_per_minute)
    app.add_middleware(RequestObservabilityMiddleware)

    resolved_dataset = dataset_dir or cfg.dataset_dir or (REPO_ROOT / "dataset")
    resolved_db = run_db_path or cfg.run_db_path or (REPO_ROOT / "backend" / "data" / "app_state.sqlite")
    app.state.decision_service = DecisionService(
        dataset_dir=resolved_dataset,
        run_db_path=resolved_db,
        output_csv_path=output_csv_path,
    )
    app.include_router(api_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> JSONResponse:
        report = check_system_health(resolved_dataset, resolved_db)
        status_code = 200 if report["healthy"] else 503
        return JSONResponse(status_code=status_code, content=report)

    return app


app = create_app()
