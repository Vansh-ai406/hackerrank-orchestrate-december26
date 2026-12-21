"""Human-in-the-loop approval state machine guaranteeing no automatic ad spend."""

from __future__ import annotations

from enum import Enum


class ApprovalState(str, Enum):
    GENERATED = "GENERATED"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    NEEDS_REVISION = "NEEDS_REVISION"


ALLOWED_TRANSITIONS: dict[ApprovalState, set[ApprovalState]] = {
    ApprovalState.GENERATED: {
        ApprovalState.PENDING_REVIEW,
        ApprovalState.APPROVED,
        ApprovalState.REJECTED,
        ApprovalState.NEEDS_REVISION,
    },
    ApprovalState.PENDING_REVIEW: {
        ApprovalState.APPROVED,
        ApprovalState.REJECTED,
        ApprovalState.NEEDS_REVISION,
    },
    ApprovalState.NEEDS_REVISION: {
        ApprovalState.PENDING_REVIEW,
        ApprovalState.APPROVED,
        ApprovalState.REJECTED,
    },
    ApprovalState.APPROVED: {ApprovalState.NEEDS_REVISION},
    ApprovalState.REJECTED: {ApprovalState.NEEDS_REVISION, ApprovalState.PENDING_REVIEW},
}


def validate_transition(current: str, target: str) -> ApprovalState:
    cur_state = ApprovalState(current)
    tgt_state = ApprovalState(target)
    if tgt_state != cur_state and tgt_state not in ALLOWED_TRANSITIONS.get(cur_state, set()):
        raise ValueError(f"Invalid approval state transition from {current} to {target}.")
    return tgt_state
