"""API request and response schemas for the marketing decision-support backend."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class AnalysisRunRequest(BaseModel):
    case_id: str | None = Field(default=None, min_length=1, max_length=64)
    campaign_id: str | None = Field(default=None, min_length=1, max_length=64)
    question: str = Field(
        default="Recommend budget allocation across eligible placements within secondary safety limits.",
        min_length=1,
        max_length=4000,
    )
    as_of: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    decision_deadline: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    budget_usd: float | None = Field(default=None, gt=0)
    objective: Literal["cost_per_outcome", "max_confirmed_outcomes", "net_value"] | None = None
    success_event: str | None = Field(default=None, min_length=1, max_length=128)
    secondary_metric: str | None = Field(default=None, min_length=1, max_length=128)
    secondary_operator: Literal["<=", ">=", "<", ">", "=="] | None = None
    secondary_limit_pct: float | None = Field(default=None, ge=0, le=100)
    outcome_value_usd: float | None = Field(default=None, ge=0)
    incentive_cost_usd: float | None = Field(default=None, ge=0)
    require_secondary_interval_pass: bool = False

    @field_validator("case_id", "campaign_id")
    @classmethod
    def strip_ids(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class LoginRequest(BaseModel):
    api_key: str = Field(..., min_length=1, max_length=512)


class SessionStatusResponse(BaseModel):
    auth_required: bool
    authenticated: bool
    role: str | None = None


class ApprovalRequest(BaseModel):
    run_id: str = Field(..., min_length=1, max_length=128)
    decision: Literal["APPROVED", "REJECTED", "NEEDS_REVISION", "PENDING_REVIEW"]
    reviewer: str = Field(default="agency_reviewer", min_length=1, max_length=128)
    notes: str = Field(default="", max_length=2000)


class ApprovalResponse(BaseModel):
    approval_id: str
    run_id: str
    state: str
    reviewer: str
    notes: str
    created_at: str
    auto_spend_executed: bool = False
    message: str


class AnalysisRunSummary(BaseModel):
    run_id: str
    case_id: str
    campaign_id: str
    as_of: str
    budget_usd: float
    allocated_usd: float
    unallocated_budget_usd: float
    approval_state: str
    review_required: bool
    optimization_status: str
    created_at: str
