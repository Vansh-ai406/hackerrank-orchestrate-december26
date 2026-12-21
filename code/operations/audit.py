"""Reproducible audit trail records for campaign budget recommendations."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ENGINE_VERSION = "2.0.0"


def compute_file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_audit_record(
    *,
    run_id: str,
    case_id: str,
    dataset_checksum: str,
    config_version: str,
    evidence_record_ids: list[str],
    optimizer_version: str,
    model_usage: dict[str, Any] | None,
    allocations: list[dict[str, Any]],
    approval_status: str = "PENDING_REVIEW",
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "input_request_id": case_id,
        "dataset_version_checksum": dataset_checksum,
        "campaign_config_version": config_version,
        "evidence_record_ids": list(evidence_record_ids),
        "decision_engine_version": ENGINE_VERSION,
        "optimizer_version": optimizer_version,
        "model_usage": model_usage or {"provider": "none", "name": "offline"},
        "final_allocation": list(allocations),
        "approval_status": approval_status,
        "auto_spend_executed": False,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }
