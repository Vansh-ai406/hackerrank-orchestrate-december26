"""FastAPI route definitions for campaign decision support with RBAC and monitoring."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse

from backend.app.middleware.rate_limit import extract_client_ip
from backend.app.schemas.campaigns import (
    AnalysisRunRequest,
    ApprovalRequest,
    ApprovalResponse,
    LoginRequest,
    SessionStatusResponse,
)
from backend.app.security.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    get_session_secret,
    issue_session_cookie_value,
    require_role,
    resolve_optional_role,
    resolve_token_role,
    verify_csrf_for_cookie_request,
    verify_session_cookie_claims,
)
from backend.app.services.decision_service import DecisionService, ServiceBusyError
from operations.health import check_system_health
from operations.logging_config import log_decision_event


router = APIRouter(prefix="/api", tags=["campaigns"])


def _service(request: Request) -> DecisionService:
    return request.app.state.decision_service


@router.get("/auth/session", response_model=SessionStatusResponse)
def get_auth_session(request: Request, response: Response) -> SessionStatusResponse:
    settings = request.app.state.settings
    if not settings.auth_required:
        return SessionStatusResponse(auth_required=False, authenticated=True, role="admin")
    role = resolve_optional_role(request)
    if role is not None and request.cookies.get(SESSION_COOKIE_NAME) and not request.cookies.get(CSRF_COOKIE_NAME):
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=secrets.token_hex(24),
            max_age=getattr(settings, "session_ttl_seconds", 28800),
            httponly=False,
            samesite="lax",
            secure=bool(getattr(settings, "cookie_secure", False)),
            path="/",
        )
    return SessionStatusResponse(
        auth_required=True,
        authenticated=role is not None,
        role=role,
    )


@router.post("/auth/login", response_model=SessionStatusResponse)
def login_with_api_key(
    payload: LoginRequest, request: Request, response: Response
) -> SessionStatusResponse:
    settings = request.app.state.settings
    if not settings.auth_required:
        return SessionStatusResponse(auth_required=False, authenticated=True, role="admin")

    client_ip = extract_client_ip(
        request,
        trust_proxy_headers=bool(getattr(settings, "trust_proxy_headers", False)),
        trusted_networks=getattr(request.app.state, "trusted_networks", []),
    )
    login_guard = getattr(request.app.state, "login_guard", None)
    if login_guard is not None:
        login_guard.check_allowed(client_ip)

    role = resolve_token_role(payload.api_key.strip(), settings)
    if role is None:
        if login_guard is not None:
            login_guard.record_failure(client_ip)
        log_decision_event(
            request.app.state.logger,
            stage="auth_login_failed",
            decision_status="forbidden",
            failure_reason=f"Invalid API credentials from {client_ip}",
        )
        raise HTTPException(status_code=403, detail="Invalid API credentials.")

    if login_guard is not None:
        login_guard.reset(client_ip)

    ttl = getattr(settings, "session_ttl_seconds", 28800)
    secure = bool(getattr(settings, "cookie_secure", False))
    cookie_val = issue_session_cookie_value(
        role=role,
        secret=get_session_secret(settings),
        ttl_seconds=ttl,
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_val,
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=secrets.token_hex(24),
        max_age=ttl,
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
    )
    return SessionStatusResponse(auth_required=True, authenticated=True, role=role)


@router.post("/auth/logout", response_model=SessionStatusResponse)
def logout_session(request: Request, response: Response) -> SessionStatusResponse:
    settings = request.app.state.settings
    if settings.auth_required and request.cookies.get(SESSION_COOKIE_NAME):
        verify_csrf_for_cookie_request(request)
        claims = verify_session_cookie_claims(
            request.cookies.get(SESSION_COOKIE_NAME, ""),
            get_session_secret(settings),
        )
        if claims is not None and claims.jti:
            _service(request).run_store.revoke_session(claims.jti, claims.exp)

    secure = bool(getattr(settings, "cookie_secure", False))
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
    )
    return SessionStatusResponse(
        auth_required=settings.auth_required,
        authenticated=not settings.auth_required,
        role=None if settings.auth_required else "admin",
    )


@router.get("/admin/health", dependencies=[Depends(require_role("admin"))])
def get_admin_health(request: Request) -> dict[str, Any]:
    service = _service(request)
    return check_system_health(service.dataset_dir, service.run_store.db_path)


@router.get("/overview", dependencies=[Depends(require_role("viewer"))])
def get_overview(request: Request) -> dict[str, Any]:
    return _service(request).get_overview()


@router.get("/campaigns", dependencies=[Depends(require_role("viewer"))])
def list_campaigns(request: Request) -> dict[str, Any]:
    return {"campaigns": _service(request).list_campaigns()}


@router.get("/campaigns/{campaign_id}", dependencies=[Depends(require_role("viewer"))])
def get_campaign(campaign_id: str, request: Request) -> dict[str, Any]:
    try:
        return _service(request).get_campaign_detail(campaign_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/runs", dependencies=[Depends(require_role("viewer"))])
def list_runs(request: Request, limit: int = 50, campaign_id: str | None = None) -> dict[str, Any]:
    return {"runs": _service(request).run_store.list_runs(limit=limit, campaign_id=campaign_id)}


@router.post("/analysis/run", dependencies=[Depends(require_role("analyst"))])
def run_analysis(payload: AnalysisRunRequest, request: Request) -> dict[str, Any]:
    service = _service(request)
    metrics = request.app.state.metrics
    logger = request.app.state.logger
    try:
        record = service.run_analysis(payload)
        audit = record["audit"]
        model_usage = audit.get("model_usage") or {}
        tokens = int(model_usage.get("input_tokens", 0) or 0) + int(
            model_usage.get("output_tokens", 0) or 0
        )
        metrics.record_analysis(
            duration_ms=float(audit.get("runtime_ms") or 0.0),
            budget_usd=float(record["budget_usd"]),
            unallocated_usd=float(record["unallocated_budget_usd"]),
            as_of=record["as_of"],
            optimization_status=record["optimization_status"],
            tokens_used=tokens,
            model_cost_usd=float(model_usage.get("estimated_cost_usd") or 0.0),
            failed=False,
        )
        log_decision_event(
            logger,
            run_id=record["run_id"],
            case_id=record["case_id"],
            campaign_id=record["campaign_id"],
            stage="analysis_complete",
            decision_status=record["optimization_status"],
            runtime_ms=float(audit.get("runtime_ms") or 0.0),
            model_usage=model_usage,
            validation_result=(record["trace"].get("configuration") or {}).get("validation"),
        )
        return record
    except KeyError as error:
        metrics.record_analysis(
            duration_ms=0.0, budget_usd=0.0, unallocated_usd=0.0, failed=True
        )
        log_decision_event(
            logger,
            case_id=payload.case_id,
            campaign_id=payload.campaign_id,
            stage="analysis_failed",
            decision_status="not_found",
            failure_reason=str(error),
        )
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ServiceBusyError as error:
        metrics.record_analysis(
            duration_ms=0.0, budget_usd=0.0, unallocated_usd=0.0, failed=True
        )
        raise HTTPException(
            status_code=503,
            headers={"Retry-After": "5"},
            detail=str(error),
        ) from error
    except ValueError as error:
        metrics.record_analysis(
            duration_ms=0.0, budget_usd=0.0, unallocated_usd=0.0, failed=True
        )
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/analysis/{run_id}", dependencies=[Depends(require_role("viewer"))])
def get_analysis(run_id: str, request: Request) -> dict[str, Any]:
    record = _service(request).run_store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Analysis run '{run_id}' not found.")
    return record


@router.get("/analysis/{run_id}/evidence", dependencies=[Depends(require_role("viewer"))])
def get_analysis_evidence(run_id: str, request: Request) -> dict[str, Any]:
    record = _service(request).run_store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Analysis run '{run_id}' not found.")
    return {
        "run_id": run_id,
        "case_id": record["case_id"],
        "as_of": record["as_of"],
        "decision_metrics": record["row"]["decision_metrics"],
        "evidence_refs": record["row"]["evidence_refs"],
        "trace": record["trace"],
        "explanation": record["explanation"],
    }


@router.get("/analysis/{run_id}/creative", dependencies=[Depends(require_role("viewer"))])
def get_analysis_creative(run_id: str, request: Request) -> dict[str, Any]:
    record = _service(request).run_store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Analysis run '{run_id}' not found.")
    return {
        "run_id": run_id,
        "case_id": record["case_id"],
        "creative_analyses": record["creative"],
        "creative_recommendations": record["row"]["creative_recommendations"],
    }


@router.get("/analysis/{run_id}/experiments", dependencies=[Depends(require_role("viewer"))])
def get_analysis_experiments(run_id: str, request: Request) -> dict[str, Any]:
    record = _service(request).run_store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Analysis run '{run_id}' not found.")
    return {
        "run_id": run_id,
        "case_id": record["case_id"],
        "as_of": record["as_of"],
        "comparisons": record["row"]["comparisons"],
    }


@router.post("/approvals", response_model=ApprovalResponse, dependencies=[Depends(require_role("approver"))])
def submit_approval(payload: ApprovalRequest, request: Request) -> ApprovalResponse:
    logger = request.app.state.logger
    try:
        result = _service(request).run_store.record_approval(
            payload.run_id, payload.decision, payload.reviewer, payload.notes
        )
        log_decision_event(
            logger,
            run_id=payload.run_id,
            stage="human_approval",
            decision_status=result["state"],
        )
        return ApprovalResponse(**result)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get("/approvals/{run_id}", dependencies=[Depends(require_role("viewer"))])
def list_approvals(run_id: str, request: Request) -> dict[str, Any]:
    record = _service(request).run_store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Analysis run '{run_id}' not found.")
    return {"run_id": run_id, "approval_state": record["approval_state"], "approvals": record["approvals"]}


@router.get("/media/{ad_id}", dependencies=[Depends(require_role("viewer"))])
def get_creative_media(ad_id: str, request: Request, asset_index: int = 0) -> FileResponse:
    service = _service(request)
    ad = service.store.ads_by_id.get(ad_id)
    if ad is None or not ad.get("media_path"):
        raise HTTPException(status_code=404, detail=f"Creative media for '{ad_id}' not found.")
    parts = [p.strip() for p in ad["media_path"].splitlines() if p.strip()]
    if asset_index < 0 or asset_index >= len(parts):
        raise HTTPException(status_code=404, detail=f"Asset index {asset_index} not found for '{ad_id}'.")
    first_rel = parts[asset_index]
    media_root = (service.dataset_dir / "media").resolve()
    target = (service.dataset_dir / first_rel).resolve()
    try:
        target.relative_to(media_root)
    except ValueError as error:
        raise HTTPException(status_code=403, detail="Invalid media path.") from error
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Media file missing on disk.")
    return FileResponse(path=str(target))


@router.get("/metrics", dependencies=[Depends(require_role("viewer"))])
def get_metrics(request: Request) -> dict[str, Any]:
    return request.app.state.metrics.snapshot()
