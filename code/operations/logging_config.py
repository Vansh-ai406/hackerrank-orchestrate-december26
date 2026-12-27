"""Structured logging with automatic secret redaction."""

from __future__ import annotations

import json
import logging
import re
from typing import Any


SECRET_KEY_PATTERN = re.compile(
    r"(api[_-]?key|authorization|bearer|secret|password|cookie|csrf|session|(?:access|auth|refresh|id|session)[_-]?token|^token$)",
    re.I,
)


def redact_secrets(payload: Any) -> Any:
    """Recursively mask sensitive keys or bearer tokens before logging."""
    if isinstance(payload, dict):
        sanitized: dict[str, Any] = {}
        for key, value in payload.items():
            if SECRET_KEY_PATTERN.search(str(key)):
                sanitized[key] = "***REDACTED***"
            else:
                sanitized[key] = redact_secrets(value)
        return sanitized
    if isinstance(payload, list):
        return [redact_secrets(item) for item in payload]
    if isinstance(payload, str):
        return re.sub(
            r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***REDACTED***", payload, flags=re.I
        )
    return payload


def configure_logging(level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger("campaign_decision_support")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    return logger


def log_decision_event(
    logger: logging.Logger,
    *,
    run_id: str | None = None,
    case_id: str | None = None,
    campaign_id: str | None = None,
    stage: str,
    decision_status: str,
    failure_reason: str | None = None,
    runtime_ms: float | None = None,
    model_usage: dict[str, Any] | None = None,
    validation_result: str | None = None,
) -> None:
    record = redact_secrets(
        {
            "run_id": run_id,
            "case_id": case_id,
            "campaign_id": campaign_id,
            "stage": stage,
            "decision_status": decision_status,
            "failure_reason": failure_reason,
            "runtime_ms": runtime_ms,
            "model_usage": model_usage,
            "validation_result": validation_result,
        }
    )
    logger.info(json.dumps(record, ensure_ascii=False))
