"""Typed campaign request and evidence-scope models."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Objective = Literal["cost_per_outcome", "max_confirmed_outcomes", "net_value"]
MetricOperator = Literal["<", "<=", ">", ">=", "=="]


class MetricConstraint(BaseModel):
    """A normalized constraint for a metric such as an uninstall rate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    operator: MetricOperator
    threshold: float = Field(allow_inf_nan=False)
    unit: str | None = None

    @model_validator(mode="after")
    def validate_threshold(self) -> MetricConstraint:
        if self.threshold < 0:
            raise ValueError("metric threshold must be non-negative")
        if self.unit == "percent" and self.threshold > 100:
            raise ValueError("percentage metric threshold cannot exceed 100")
        return self


class EligiblePlacement(BaseModel):
    """A case-scoped market, audience, and placement from the evidence store."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope_id: str = Field(min_length=1)
    market: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    platform: str = Field(min_length=1)
    placement: str = Field(min_length=1)
    eligible: bool
    max_spend_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class CampaignBrief(BaseModel):
    """Validated fields extracted from the campaign's structured Markdown brief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    campaign_id: str = Field(min_length=1)
    title: str | None = None
    description: str | None = None
    primary_metric: str | None = None
    qualifying_outcome: str | None = None
    total_budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    testing_allowance_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    decision_deadline: str | None = None
    review_flags: tuple[str, ...] = ()


class CampaignConfig(BaseModel):
    """Validated request-level configuration assembled from structured inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(min_length=1)
    campaign_id: str = Field(min_length=1)
    primary_objective: Objective
    success_event: str = Field(min_length=1)
    budget_usd: float = Field(ge=0, allow_inf_nan=False)
    as_of: date
    decision_deadline: date | None = None
    outcome_value_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    incentive_cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    brief: CampaignBrief | None = None
    secondary_constraint: MetricConstraint | None = None
    eligible_placements: tuple[EligiblePlacement, ...] = ()
    review_flags: tuple[str, ...] = ()

    @property
    def review_required(self) -> bool:
        """Return whether an unresolved critical requirement needs human review."""
        return bool(self.review_flags)
