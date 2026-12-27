"""API key + signed HttpOnly cookie authentication, revocation, CSRF, and RBAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request

SESSION_COOKIE_NAME = "campaign_session"
CSRF_COOKIE_NAME = "campaign_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_EPHEMERAL_SECRET = secrets.token_hex(32)

ROLE_HIERARCHY: dict[str, int] = {
    "viewer": 1,
    "analyst": 2,
    "approver": 3,
    "admin": 4,
}


@dataclass(frozen=True)
class SessionClaims:
    role: str
    exp: int
    jti: str


class LoginBruteForceGuard:
    """Thread-safe sliding-window login failure tracker per client IP."""

    def __init__(self, max_attempts: int = 10, window_seconds: int = 300) -> None:
        self.max_attempts = max(1, max_attempts)
        self.window_seconds = max(30, window_seconds)
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def check_allowed(self, client_ip: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._failures[client_ip]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_attempts:
                raise HTTPException(
                    status_code=429,
                    headers={"Retry-After": str(self.window_seconds)},
                    detail="Too many failed login attempts. Try again later.",
                )

    def record_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._failures[client_ip]
            while q and q[0] < cutoff:
                q.popleft()
            q.append(now)

    def reset(self, client_ip: str) -> None:
        with self._lock:
            self._failures.pop(client_ip, None)


def get_session_secret(settings) -> str:
    if getattr(settings, "session_secret", ""):
        return settings.session_secret
    keys = getattr(settings, "api_keys_by_token", None) or {}
    if keys:
        digest = hashlib.sha256()
        digest.update(b"campaign-decision-support-session-v1:")
        for token, role in sorted(keys.items()):
            digest.update(f"{token}:{role}\n".encode("utf-8"))
        return digest.hexdigest()
    return _EPHEMERAL_SECRET


def resolve_token_role(token: str, settings) -> str | None:
    keys = getattr(settings, "api_keys_by_token", None) or {}
    for expected_token, role in keys.items():
        if hmac.compare_digest(token, expected_token):
            return role if role in ROLE_HIERARCHY else None
    return None


def issue_session_cookie_value(role: str, secret: str, ttl_seconds: int = 28800) -> str:
    if role not in ROLE_HIERARCHY:
        raise ValueError(f"Unsupported role '{role}'.")
    payload = json.dumps(
        {
            "role": role,
            "exp": int(time.time()) + max(60, ttl_seconds),
            "jti": secrets.token_hex(12),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_cookie_claims(cookie_value: str, secret: str) -> SessionClaims | None:
    if not cookie_value or "." not in cookie_value:
        return None
    b64, sig = cookie_value.rsplit(".", 1)
    expected_sig = hmac.new(
        secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    padded = b64 + "=" * (-len(b64) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    role = data.get("role")
    exp = data.get("exp")
    jti = str(data.get("jti") or "")
    if not isinstance(role, str) or role not in ROLE_HIERARCHY:
        return None
    if not isinstance(exp, (int, float)) or exp <= time.time():
        return None
    return SessionClaims(role=role, exp=int(exp), jti=jti)


def verify_session_cookie_value(cookie_value: str, secret: str) -> str | None:
    claims = verify_session_cookie_claims(cookie_value, secret)
    return claims.role if claims is not None else None


def _is_revoked(request: Request, jti: str) -> bool:
    if not jti:
        return False
    service = getattr(request.app.state, "decision_service", None)
    run_store = getattr(service, "run_store", None) if service else None
    if run_store is None:
        return False
    return run_store.is_session_revoked(jti)


def _extract_header_token(request: Request) -> str | None:
    token = request.headers.get("X-API-Key")
    if token:
        return token
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


def _validate_same_origin(request: Request) -> None:
    origin = request.headers.get("Origin")
    if not origin:
        referer = request.headers.get("Referer")
        if referer:
            parsed = urlparse(referer)
            if parsed.scheme and parsed.netloc:
                origin = f"{parsed.scheme}://{parsed.netloc}"
    if not origin:
        return
    settings = request.app.state.settings
    allowed = set(getattr(settings, "cors_allowed_origins", ()) or ())
    host_header = request.headers.get("Host", "").strip()
    if host_header:
        proto = request.headers.get("X-Forwarded-Proto", request.url.scheme).split(",")[0].strip().lower()
        allowed.add(f"{proto}://{host_header}")
        allowed.add(f"{request.url.scheme}://{host_header}")
    if origin not in allowed:
        raise HTTPException(status_code=403, detail="Cross-origin state-changing request rejected.")


def verify_csrf_for_cookie_request(request: Request) -> None:
    """Enforce Origin + double-submit CSRF verification for cookie-authenticated mutations."""
    if request.method.upper() in SAFE_METHODS:
        return
    if _extract_header_token(request):
        return
    if not request.cookies.get(SESSION_COOKIE_NAME):
        return
    _validate_same_origin(request)
    cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME, "")
    header_csrf = request.headers.get(CSRF_HEADER_NAME, "")
    if not cookie_csrf or not header_csrf or not hmac.compare_digest(cookie_csrf, header_csrf):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid.")


def resolve_optional_role(request: Request) -> str | None:
    """Return authenticated role if credentials are valid and non-revoked, else None."""
    settings = request.app.state.settings
    if not settings.auth_required:
        return "admin"

    token = _extract_header_token(request)
    if token:
        return resolve_token_role(token, settings)

    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_val:
        claims = verify_session_cookie_claims(cookie_val, get_session_secret(settings))
        if claims is not None and not _is_revoked(request, claims.jti):
            return claims.role
    return None


def authenticate_request(request: Request) -> str:
    """Validate API key header or signed HttpOnly session cookie (plus CSRF for mutations)."""
    settings = request.app.state.settings
    if not settings.auth_required:
        return "admin"

    token = _extract_header_token(request)
    if token:
        role = resolve_token_role(token, settings)
        if role is not None:
            return role
        raise HTTPException(status_code=403, detail="Invalid API credentials.")

    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_val:
        claims = verify_session_cookie_claims(cookie_val, get_session_secret(settings))
        if claims is None or _is_revoked(request, claims.jti):
            raise HTTPException(status_code=401, detail="Session expired or revoked. Please sign in again.")
        verify_csrf_for_cookie_request(request)
        return claims.role

    raise HTTPException(status_code=401, detail="Authentication required.")


def require_role(minimum_role: str):
    """Dependency enforcing minimum RBAC role."""
    required_level = ROLE_HIERARCHY.get(minimum_role, 99)

    def _dependency(role: str = Depends(authenticate_request)) -> str:
        actual_level = ROLE_HIERARCHY.get(role, 0)
        if actual_level < required_level:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{role}' lacks required '{minimum_role}' permission.",
            )
        return role

    return _dependency