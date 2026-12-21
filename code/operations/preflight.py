"""Deployment preflight verification script (dependencies, health, Docker configs)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from operations.health import check_system_health


def run_preflight(root: Path) -> dict[str, Any]:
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
    return {
        "python_version": sys.version.split()[0],
        "health": health,
        "missing_deployment_files": missing_files,
        "ready": bool(health["healthy"]) and not missing_files,
    }


if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[2]
    report = run_preflight(repo_root)
    print(report)
    if not report["ready"]:
        raise SystemExit(1)
