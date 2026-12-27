"""Health and readiness checks for evidence SQLite databases and persistence."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


REQUIRED_TABLES = {
    "case_scopes.sqlite": "case_scopes",
    "ads.sqlite": "ads",
    "delivery_report.sqlite": "delivery_report",
    "outcome_reports.sqlite": "outcome_reports",
    "secondary_reports.sqlite": "secondary_reports",
    "ad_limits.sqlite": "ad_limits",
    "ab_tests.sqlite": "ab_tests",
    "video_segment_metrics.sqlite": "video_segment_metrics",
}


def check_system_health(
    dataset_dir: Path,
    run_db_path: Path | None = None,
) -> dict[str, Any]:
    """Verify dataset files, SQLite schema readability, and run-state storage."""
    checks: dict[str, Any] = {}
    healthy = True

    requests_csv = dataset_dir / "marketing_requests.csv"
    checks["marketing_requests_csv"] = requests_csv.is_file()
    if not requests_csv.is_file():
        healthy = False

    briefs_dir = dataset_dir / "campaign_briefs"
    brief_count = len(list(briefs_dir.glob("*.md"))) if briefs_dir.is_dir() else 0
    checks["campaign_briefs_count"] = brief_count
    if brief_count == 0:
        healthy = False

    db_status: dict[str, Any] = {}
    for filename, table_name in REQUIRED_TABLES.items():
        path = dataset_dir / filename
        if not path.is_file():
            db_status[filename] = "missing"
            healthy = False
            continue
        try:
            conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
            try:
                count = conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0]
                db_status[filename] = {"status": "ok", "rows": int(count)}
            finally:
                conn.close()
        except sqlite3.Error as error:
            db_status[filename] = {"status": "error", "detail": str(error)}
            healthy = False
    checks["evidence_databases"] = db_status

    if run_db_path is not None:
        try:
            run_db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(run_db_path), timeout=5)
            try:
                quick = conn.execute("PRAGMA quick_check").fetchone()
                if not quick or quick[0] != "ok":
                    raise sqlite3.DatabaseError(f"quick_check failed: {quick}")
            finally:
                conn.close()
            checks["run_store"] = "ok"
        except sqlite3.Error as error:
            checks["run_store"] = f"error: {error}"
            healthy = False

    return {
        "status": "ready" if healthy else "degraded",
        "healthy": healthy,
        "checks": checks,
    }
