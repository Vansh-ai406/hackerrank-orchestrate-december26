"""Environment-driven application settings without hardcoded secrets."""

from __future__ import annotations

import hashlib
import os
import secrets
from dataclasses import dataclass
from pathlib import Path


_PROCESS_FALLBACK_SECRET = secrets.token_hex(32)
DEFAULT_TRUSTED_PROXY_CIDRS: tuple[str, ...] = (
    "127.0.0.1/32",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
)


@dataclass(frozen=True)
class AppSettings:
    environment: str = "development"
    log_level: str = "INFO"
    auth_required: bool = False
    api_keys_by_token: dict[str, str] | None = None
    session_secret: str = ""
    session_ttl_seconds: int = 28800
    cookie_secure: bool = False
    trust_proxy_headers: bool = False
    trusted_proxy_cidrs: tuple[str, ...] = DEFAULT_TRUSTED_PROXY_CIDRS
    allow_insecure_dev_auth: bool = False
    max_concurrent_analyses: int = 4
    rate_limit_per_minute: int = 120
    login_max_attempts_per_window: int = 10
    login_window_seconds: int = 300
    cors_allowed_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )
    dataset_dir: Path | None = None
    run_db_path: Path | None = None


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(raw: str | None, default: int, minimum: int = 1) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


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


def _derive_session_secret(explicit: str, keys: dict[str, str]) -> str:
    if explicit:
        return explicit
    if keys:
        digest = hashlib.sha256()
        digest.update(b"campaign-decision-support-session-v1:")
        for token, role in sorted(keys.items()):
            digest.update(f"{token}:{role}\n".encode("utf-8"))
        return digest.hexdigest()
    return _PROCESS_FALLBACK_SECRET


def load_settings() -> AppSettings:
    environment = os.getenv("CAMPAIGN_ENV", "development").strip().lower() or "development"
    is_prod = environment == "production"
    allow_insecure_dev_auth = _parse_bool(os.getenv("CAMPAIGN_ALLOW_INSECURE_DEV_AUTH"), False)
    parsed_keys = _parse_api_keys(os.getenv("CAMPAIGN_API_KEYS", ""))
    auth_raw = os.getenv("CAMPAIGN_AUTH_REQUIRED", "").strip()

    if is_prod and not allow_insecure_dev_auth:
        auth_required = True
    else:
        auth_required = _parse_bool(auth_raw, False) or bool(parsed_keys)

    origins = tuple(
        item.strip()
        for item in os.getenv(
            "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",")
        if item.strip()
    )
    rate_limit = _parse_int(os.getenv("RATE_LIMIT_PER_MINUTE"), 120, minimum=1)
    login_max_attempts = _parse_int(os.getenv("LOGIN_MAX_ATTEMPTS_PER_WINDOW"), 10, minimum=1)
    login_window_seconds = _parse_int(os.getenv("LOGIN_WINDOW_SECONDS"), 300, minimum=30)
    max_concurrent = _parse_int(os.getenv("MAX_CONCURRENT_ANALYSES"), 4, minimum=1)
    session_ttl = _parse_int(os.getenv("CAMPAIGN_SESSION_TTL_SECONDS"), 28800, minimum=300)
    session_secret = _derive_session_secret(
        os.getenv("CAMPAIGN_SESSION_SECRET", "").strip(), parsed_keys
    )
    cookie_secure = _parse_bool(os.getenv("CAMPAIGN_COOKIE_SECURE"), is_prod)
    trust_proxy_headers = _parse_bool(os.getenv("TRUST_PROXY_HEADERS"), is_prod)
    trusted_proxy_cidrs = tuple(
        item.strip()
        for item in os.getenv(
            "TRUSTED_PROXY_CIDRS", ",".join(DEFAULT_TRUSTED_PROXY_CIDRS)
        ).split(",")
        if item.strip()
    )

    ds = os.getenv("CAMPAIGN_DATASET_DIR")
    db = os.getenv("CAMPAIGN_RUN_DB_PATH")
    return AppSettings(
        environment=environment,
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        auth_required=auth_required,
        api_keys_by_token=parsed_keys,
        session_secret=session_secret,
        session_ttl_seconds=session_ttl,
        cookie_secure=cookie_secure,
        trust_proxy_headers=trust_proxy_headers,
        trusted_proxy_cidrs=trusted_proxy_cidrs or DEFAULT_TRUSTED_PROXY_CIDRS,
        allow_insecure_dev_auth=allow_insecure_dev_auth,
        max_concurrent_analyses=max_concurrent,
        rate_limit_per_minute=rate_limit,
        login_max_attempts_per_window=login_max_attempts,
        login_window_seconds=login_window_seconds,
        cors_allowed_origins=origins,
        dataset_dir=Path(ds) if ds else None,
        run_db_path=Path(db) if db else None,
    )
