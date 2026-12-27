"""Deployment preflight verification script (dependencies, health, Docker configs, media)."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from creative.ocr_engine import OCREngine
from operations.health import check_system_health
from operations.settings import load_settings


def run_preflight(root: Path, check_production_env: bool = False) -> dict[str, Any]:
    health = check_system_health(root / "dataset", root / "backend" / "data" / "app_state.sqlite")
    required_files = [
        "backend/Dockerfile",
        "frontend/Dockerfile",
        "frontend/nginx.conf",
        "docker-compose.yml",
        ".env.example",
        "frontend/dist/index.html",
    ]
    missing_files = [rel for rel in required_files if not (root / rel).is_file()]
    ocr_backend = OCREngine().available_backend()
    ffmpeg_path = shutil.which("ffmpeg")
    tesseract_path = shutil.which("tesseract")

    production_warnings: list[str] = []
    if check_production_env or os.getenv("CAMPAIGN_ENV", "").strip().lower() == "production":
        cfg = load_settings()
        if not cfg.auth_required:
            production_warnings.append("CAMPAIGN_AUTH_REQUIRED is disabled.")
        if not (cfg.api_keys_by_token or {}):
            production_warnings.append("CAMPAIGN_API_KEYS is empty.")
        if not os.getenv("CAMPAIGN_SESSION_SECRET", "").strip():
            production_warnings.append("CAMPAIGN_SESSION_SECRET is not explicitly set.")
        if not cfg.cookie_secure:
            production_warnings.append("CAMPAIGN_COOKIE_SECURE is false (HTTPS recommended in production).")

    ready = bool(health["healthy"]) and not missing_files
    if check_production_env and production_warnings:
        ready = False

    return {
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "health": health,
        "missing_deployment_files": missing_files,
        "media_capabilities": {
            "ocr_backend": ocr_backend,
            "tesseract_binary": bool(tesseract_path),
            "ffmpeg_binary": bool(ffmpeg_path),
        },
        "production_warnings": production_warnings,
        "ready": ready,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify deployment readiness.")
    parser.add_argument(
        "--production",
        action="store_true",
        help="Fail unless production environment variables (auth keys, session secret, secure cookie) are configured.",
    )
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parents[2]
    report = run_preflight(repo_root, check_production_env=args.production)
    print(report)
    if not report["ready"]:
        raise SystemExit(1)
