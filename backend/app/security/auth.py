"""API key authentication and role-based authorization."""

from __future__ import annotations

import hmac
from fastapi import Depends, HTTPException, Request

ROLE_HIERARCHY: dict[str, int] = {
    "viewer": 1,
    "analyst": 2,
    "approver": 3,
    "admin": 4,
}


def authenticate_request(request: Request) -> str:
    """Validate API key when auth is enabled and return the caller role."""
    settings = request.app.state.settings
    if not settings.auth_required:
        return "admin"

    token = request.headers.get("X-API-Key")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    keys = settings.api_keys_by_token or {}
    for expected_token, role in keys.items():
        if hmac.compare_digest(token, expected_token):
            return role

    raise HTTPException(status_code=403, detail="Invalid API credentials.")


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
