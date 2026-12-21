"""Environment-driven application settings without hardcoded secrets."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppSettings:
    environment: str = "development"
    log_level: str = "INFO"
    auth_required: bool = False
    api_keys_by_token: dict[str, str] | None = None
    rate_limit_per_minute: int = 120
    cors_allowed_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )
    dataset_dir: Path | None = None
    run_db_path: Path | None = None


def _parse_api_keys(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in raw.split(","):
        cleaned = entry.strip()
        if not cleaned:
            continue
        if ":" in cleaned:
            token, role = cleaned.split(":", 1)
            mapping[token.strip()] = role.strip().lower()
        else:
            mapping[cleaned] = "admin"
    return mapping


def load_settings() -> AppSettings:
    auth_raw = os.getenv("CAMPAIGN_AUTH_REQUIRED", "false").strip().lower()
    keys_raw = os.getenv("CAMPAIGN_API_KEYS", "")
    parsed_keys = _parse_api_keys(keys_raw)
    auth_required = auth_raw in {"1", "true", "yes"} or bool(parsed_keys)
    origins = tuple(
        item.strip()
        for item in os.getenv(
            "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",")
        if item.strip()
    )
    rate_raw = os.getenv("RATE_LIMIT_PER_MINUTE", "120")
    try:
        rate_limit = max(1, int(rate_raw))
    except ValueError:
        rate_limit = 120

    ds = os.getenv("CAMPAIGN_DATASET_DIR")
    db = os.getenv("CAMPAIGN_RUN_DB_PATH")
    return AppSettings(
        environment=os.getenv("CAMPAIGN_ENV", "development"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        auth_required=auth_required,
        api_keys_by_token=parsed_keys,
        rate_limit_per_minute=rate_limit,
        cors_allowed_origins=origins,
        dataset_dir=Path(ds) if ds else None,
        run_db_path=Path(db) if db else None,
    )
