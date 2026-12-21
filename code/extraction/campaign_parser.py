"""Build validated campaign configuration from request rows and scope records."""

from __future__ import annotations

import re
from typing import Any

from models.campaign import CampaignBrief, CampaignConfig, EligiblePlacement, MetricConstraint


class AmbiguousConstraintError(ValueError):
    """Raised when natural-language constraint text cannot be normalized safely."""


_OPERATOR_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:must\s+not\s+exceed|does\s+not\s+exceed|not\s+exceed|no\s+more\s+than|at\s+most|maximum(?:\s+acceptable)?)\b", "<="),
    (r"\b(?:below|under|less\s+than)\b", "<"),
    (r"\b(?:at\s+least|no\s+less\s+than|minimum(?:\s+acceptable)?)\b", ">="),
    (r"\b(?:at\s+or\s+below|no\s+higher\s+than)\b", "<="),
    (r"\b(?:above|over|greater\s+than|more\s+than)\b", ">"),
    (r"(?<![<>=])<=(?![=])|≤", "<="),
    (r"(?<![<>=])>=(?![=])|≥", ">="),
    (r"(?<![<>=])<(?![=])", "<"),
    (r"(?<![<>=])>(?![=])", ">"),
)
_THRESHOLD_PATTERN = re.compile(
    r"(?<![\w.])(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>%|percent(?:age)?\b|USD\b|dollars?\b)",
    re.IGNORECASE,
)


def normalize_metric_constraint(text: str, metric_name: str) -> MetricConstraint:
    """Normalize a supported single-metric instruction without guessing its unit.

    Only explicit operators and one explicit percent/currency threshold are accepted.
    Ambiguous or unsupported wording raises ``AmbiguousConstraintError`` for review.
    """
    operator_matches = sorted(
        (
            (match.start(), match.end(), operator)
            for pattern, operator in _OPERATOR_PATTERNS
            for match in re.finditer(pattern, text, re.IGNORECASE)
        ),
        key=lambda item: (item[0], -(item[1] - item[0])),
    )
    selected_matches: list[tuple[int, int, str]] = []
    for candidate in operator_matches:
        if any(
            candidate[0] < selected[1] and selected[0] < candidate[1]
            for selected in selected_matches
        ):
            continue
        selected_matches.append(candidate)
    operators = {operator for _, _, operator in selected_matches}
    if len(operators) != 1:
        raise AmbiguousConstraintError(
            "constraint text must contain exactly one unambiguous comparison operator"
        )

    thresholds = list(_THRESHOLD_PATTERN.finditer(text))
    if len(thresholds) != 1:
        raise AmbiguousConstraintError(
            "constraint text must contain exactly one threshold with an explicit unit"
        )

    threshold = thresholds[0]
    raw_unit = threshold.group("unit").casefold()
    unit = "percent" if raw_unit in {"%", "percent", "percentage"} else "USD"
    operator = next(iter(operators))
    return MetricConstraint(
        name=metric_name.strip(),
        operator=operator,  # Pydantic validates the supported operator literal.
        threshold=float(threshold.group("value")),
        unit=unit,
    )


def _optional_number(row: dict[str, Any], field: str) -> float | None:
    value = row.get(field)
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} must be a number or blank") from error


def _placements(scopes: list[dict[str, Any]]) -> tuple[EligiblePlacement, ...]:
    placements = []
    for scope in scopes:
        placements.append(
            EligiblePlacement(
                scope_id=scope.get("scope_id"),
                market=scope.get("region") or scope.get("country"),
                audience=scope.get("audience"),
                platform=scope.get("platform"),
                placement=scope.get("channel"),
                eligible=bool(scope.get("eligible")),
                max_spend_usd=scope.get("max_spend_usd"),
            )
        )
    return tuple(placements)


def parse_campaign_brief(campaign_id: str, brief: dict[str, Any]) -> CampaignBrief:
    """Extract explicitly labeled values from the supplied campaign brief."""
    text = str(brief.get("text") or "")
    title_match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    description_match = re.search(
        r"^## What the campaign is about\s*\n(.*?)(?=^## |\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )

    def field_value(label: str) -> str | None:
        match = re.search(
            rf"^- \*\*{re.escape(label)}\*\*\s+(.+?)\s*$",
            text,
            re.MULTILINE,
        )
        return match.group(1).strip() if match else None

    brief_id_match = re.search(
        r"^- \*\*Campaign ID\*\*\s+`([^`]+)`\s*$",
        text,
        re.MULTILINE,
    )
    brief_id = brief_id_match.group(1) if brief_id_match else ""
    review_flags: list[str] = []
    if not brief_id:
        raise ValueError(f"Campaign brief for {campaign_id} has no labeled campaign ID")
    if brief_id != campaign_id:
        review_flags.append(
            f"campaign brief ID {brief_id} does not match request campaign ID {campaign_id}"
        )

    total_budget_text = field_value("Total budget")
    testing_allowance_text = field_value("Testing allowance")
    currency_pattern = re.compile(r"\bUSD\s+([\d,]+(?:\.\d+)?)\b", re.IGNORECASE)

    def budget_value(label: str, raw_value: str | None) -> float | None:
        if raw_value is None:
            review_flags.append(f"campaign brief is missing {label}")
            return None
        match = currency_pattern.search(raw_value)
        if not match:
            review_flags.append(f"campaign brief {label} has no explicit USD amount")
            return None
        return float(match.group(1).replace(",", ""))

    primary_metric = field_value("Primary metric")
    qualifying_outcome = field_value("Qualifying outcome")
    if not primary_metric:
        review_flags.append("campaign brief is missing its primary metric")
    if not qualifying_outcome:
        review_flags.append("campaign brief is missing its qualifying outcome")

    return CampaignBrief(
        campaign_id=brief_id,
        title=title_match.group(1).strip() if title_match else None,
        description=description_match.group(1).strip() if description_match else None,
        primary_metric=primary_metric,
        qualifying_outcome=qualifying_outcome,
        total_budget_usd=budget_value("total budget", total_budget_text),
        testing_allowance_usd=budget_value("testing allowance", testing_allowance_text),
        decision_deadline=field_value("Decision deadline"),
        review_flags=tuple(review_flags),
    )


def parse_campaign_config(
    request: dict[str, Any],
    scopes: list[dict[str, Any]],
    brief: dict[str, Any] | None = None,
) -> CampaignConfig:
    """Validate a request and its evidence-derived eligible placements.

    Structured CSV fields take precedence. If the secondary constraint is absent,
    a narrowly supported natural-language form may supply it; otherwise the returned
    config is explicitly flagged for human review.
    """
    review_flags: list[str] = []
    parsed_brief = (
        parse_campaign_brief(str(request.get("campaign_id") or ""), brief)
        if brief is not None
        else None
    )
    if parsed_brief is None:
        review_flags.append("campaign brief was not supplied")
    else:
        review_flags.extend(parsed_brief.review_flags)
    if not scopes:
        review_flags.append("no case-scoped placement records were found")
    secondary_metric = request.get("secondary_metric")
    secondary_operator = request.get("secondary_operator")
    secondary_threshold = _optional_number(request, "secondary_limit_pct")

    secondary_constraint = None
    if secondary_metric and secondary_operator and secondary_threshold is not None:
        secondary_constraint = MetricConstraint(
            name=str(secondary_metric),
            operator=secondary_operator,
            threshold=secondary_threshold,
            unit="percent",
        )
        try:
            text_constraint = normalize_metric_constraint(
                str(request.get("question") or ""), str(secondary_metric)
            )
        except AmbiguousConstraintError:
            text_constraint = None
        if text_constraint and (
            text_constraint.operator != secondary_constraint.operator
            or text_constraint.threshold != secondary_constraint.threshold
        ):
            review_flags.append(
                "structured secondary constraint conflicts with its explicit textual instruction"
            )
    elif secondary_metric:
        question = str(request.get("question") or "")
        try:
            text_constraint = normalize_metric_constraint(question, str(secondary_metric))
        except AmbiguousConstraintError as error:
            review_flags.append(f"secondary metric constraint requires review: {error}")
        else:
            structured_operator = secondary_operator or None
            if structured_operator and structured_operator != text_constraint.operator:
                review_flags.append(
                    "structured secondary operator conflicts with its textual instruction"
                )
            if (
                secondary_threshold is not None
                and secondary_threshold != text_constraint.threshold
            ):
                review_flags.append(
                    "structured secondary threshold conflicts with its textual instruction"
                )
            secondary_constraint = text_constraint
    elif any(
        value not in (None, "")
        for value in (secondary_operator, request.get("secondary_limit_pct"))
    ):
        review_flags.append("secondary metric name is missing; constraint cannot be validated")
    else:
        review_flags.append("secondary metric constraint is missing or unsupported")

    raw = {
        "case_id": request.get("case_id"),
        "campaign_id": request.get("campaign_id"),
        "primary_objective": request.get("objective"),
        "success_event": request.get("success_event"),
        "budget_usd": request.get("budget_usd"),
        "as_of": request.get("as_of"),
        "decision_deadline": request.get("decision_deadline") or None,
        "outcome_value_usd": _optional_number(request, "outcome_value_usd"),
        "incentive_cost_usd": _optional_number(request, "incentive_cost_usd"),
        "brief": parsed_brief,
        "secondary_constraint": secondary_constraint,
        "eligible_placements": _placements(scopes),
        "review_flags": tuple(review_flags),
    }
    return CampaignConfig.model_validate(raw)
