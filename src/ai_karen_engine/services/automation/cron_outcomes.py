"""Sanitized consumer outcome and blocker contracts for scheduled automation.

Consumer-facing schedule state must separate:
- when the scheduler evaluated an occurrence (`last_scheduled_occurrence_at`),
- when the target Task or Job actually executed (`last_run_at`),
- when the intended deliverable succeeded or was accepted (`last_successful_delivery_at`),
- why execution is currently blocked (`current_blocker`), and
- when the scheduler will next evaluate the schedule (`nextRun`).

Raw exception classes, tracebacks, database details, provider payloads, or
sensitive request context must never be persisted to or returned through
consumer schedule surfaces.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Tuple


class CronEnqueueUnavailableError(RuntimeError):
    """Raised when the durable automation queue rejects or drops an enqueue."""


_CORRELATION_RE = re.compile(r"^[A-Za-z0-9:_-]{1,128}$")

_VALID_STATUSES = frozenset({
    "delivered",
    "awaiting_review",
    "blocked",
    "enqueued",
    "failed",
    "rejected",
    "error",
})

_VALID_TARGET_STATUSES = frozenset({
    "Pending",
    "Running",
    "ReviewRequired",
    "Success",
    "Failed",
    "Rejected",
})

_REASON_CATALOG: Dict[str, Tuple[str, str]] = {
    "scheduled_execution_succeeded": (
        "delivered",
        "Scheduled execution completed and delivered.",
    ),
    "deliverable_awaiting_review": (
        "awaiting_review",
        "Execution completed. The deliverable is ready for your review.",
    ),
    "deliverable_reviewed_and_approved": (
        "delivered",
        "Deliverable reviewed and accepted. Scheduled runs will resume on the next occurrence.",
    ),
    "deliverable_reviewed_and_rejected": (
        "rejected",
        "Previous deliverable was rejected. Scheduled runs will resume on the next occurrence.",
    ),
    "blocked_awaiting_review": (
        "blocked",
        "The previous deliverable is ready for review. The scheduled occurrence was skipped.",
    ),
    "occurrence_enqueued": (
        "enqueued",
        "Scheduled occurrence was enqueued for worker execution.",
    ),
    "scheduled_target_failed": (
        "failed",
        "Scheduled execution finished with a failed target status.",
    ),
    "scheduled_target_rejected": (
        "rejected",
        "Scheduled execution finished with a rejected target status.",
    ),
    "target_execution_in_progress": (
        "error",
        "The scheduled target already has an active or unreconciled execution. The scheduler will retry after it settles.",
    ),
    "target_not_found": (
        "error",
        "The scheduled task or job could not be found. Check or update the schedule target.",
    ),
    "owner_authorization_unavailable": (
        "error",
        "The schedule owner is not currently authorized to execute this automation.",
    ),
    "scheduler_claim_lost": (
        "error",
        "The scheduler lease expired before execution could finish. The occurrence remains queued for recovery.",
    ),
    "queue_enqueue_unavailable": (
        "error",
        "The scheduler could not enqueue this occurrence. It will retry after the lease expires.",
    ),
    "scheduled_dispatch_failed": (
        "error",
        "The scheduled occurrence could not be dispatched due to an internal error.",
    ),
}

_BLOCKER_METADATA: Dict[str, Tuple[str, str]] = {
    "blocked_awaiting_review": ("Awaiting your review", "review_deliverable"),
    "deliverable_awaiting_review": ("Awaiting your review", "review_deliverable"),
    "target_execution_in_progress": ("Execution already in progress", "inspect_execution"),
    "target_not_found": ("Target unavailable", "manage_schedule"),
    "owner_authorization_unavailable": ("Authorization required", "manage_schedule"),
    "scheduler_claim_lost": ("Recovery pending", "inspect_execution"),
    "queue_enqueue_unavailable": ("Queue unavailable", "manage_schedule"),
    "scheduled_dispatch_failed": ("Dispatch error", "inspect_execution"),
}


def sanitize_correlation_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or not _CORRELATION_RE.match(candidate):
        return None
    return candidate


def new_cron_error_correlation_id() -> str:
    return f"cronerr_{uuid.uuid4().hex[:12]}"


def build_cron_outcome(
    reason_code: str,
    *,
    correlation_id: Optional[str] = None,
    target_status: Optional[str] = None,
    recorded_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a strictly typed, consumer-safe cron outcome payload."""
    code = reason_code if reason_code in _REASON_CATALOG else "scheduled_dispatch_failed"
    status, summary = _REASON_CATALOG[code]
    safe_target_status = target_status if target_status in _VALID_TARGET_STATUSES else None
    timestamp = recorded_at or datetime.now(timezone.utc)
    return {
        "status": status,
        "reason_code": code,
        "summary": summary,
        "correlation_id": sanitize_correlation_id(correlation_id),
        "target_status": safe_target_status,
        "recorded_at": timestamp.astimezone(timezone.utc).isoformat(),
    }


def format_sanitized_last_error(outcome: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Project a consumer-safe legacy `last_error` string from a structured outcome."""
    if not outcome:
        return None
    status = str(outcome.get("status") or "")
    reason_code = str(outcome.get("reason_code") or "")
    summary = str(outcome.get("summary") or "")
    correlation_id = sanitize_correlation_id(outcome.get("correlation_id"))

    if status in {"delivered", "awaiting_review", "enqueued"}:
        return None
    if reason_code in {"scheduled_target_failed", "scheduled_target_rejected"}:
        return reason_code
    if reason_code == "deliverable_reviewed_and_rejected":
        return None
    if status == "blocked":
        return f"{reason_code}: {summary}" if summary else reason_code
    if status == "error":
        if correlation_id:
            return f"{reason_code}: {summary} (ref: {correlation_id})"
        return f"{reason_code}: {summary}" if summary else reason_code
    return None


def classify_cron_dispatch_exception(
    exc: BaseException,
    *,
    correlation_id: Optional[str] = None,
    recorded_at: Optional[datetime] = None,
) -> Tuple[Dict[str, Any], str]:
    """Map an arbitrary dispatch exception to a sanitized outcome and error code.

    Raw exception messages (`str(exc)`) and class names are intentionally never
    copied into consumer-visible fields.
    """
    from ai_karen_engine.persistence.repositories.automation_repository import (
        TaskExecutionRequestConflict,
    )
    from ai_karen_engine.services.automation.claim_lease import ClaimLeaseLost
    from ai_karen_engine.services.automation.cron_lease import CronClaimLost
    from ai_karen_engine.services.automation.execution import (
        AutomationPrincipalUnavailable,
        AutomationTargetNotFound,
        AutomationTaskAwaitingReview,
        AutomationTaskBusy,
        AutomationTaskExecutionForbidden,
        ScheduledSourceClaimLost,
    )

    ref = sanitize_correlation_id(correlation_id) or new_cron_error_correlation_id()
    target_status: Optional[str] = None

    if isinstance(exc, AutomationTaskAwaitingReview):
        reason_code = "blocked_awaiting_review"
        target_status = "ReviewRequired"
    elif isinstance(exc, (AutomationTaskBusy, TaskExecutionRequestConflict)):
        reason_code = "target_execution_in_progress"
    elif isinstance(exc, AutomationTargetNotFound):
        reason_code = "target_not_found"
    elif isinstance(
        exc,
        (AutomationPrincipalUnavailable, AutomationTaskExecutionForbidden, PermissionError),
    ):
        reason_code = "owner_authorization_unavailable"
    elif isinstance(exc, (ScheduledSourceClaimLost, ClaimLeaseLost, CronClaimLost)):
        reason_code = "scheduler_claim_lost"
    elif isinstance(exc, CronEnqueueUnavailableError):
        reason_code = "queue_enqueue_unavailable"
    else:
        reason_code = "scheduled_dispatch_failed"

    outcome = build_cron_outcome(
        reason_code,
        correlation_id=ref,
        target_status=target_status,
        recorded_at=recorded_at,
    )
    return outcome, format_sanitized_last_error(outcome) or reason_code


def _outcome_from_legacy_error(raw_error: str) -> Dict[str, Any]:
    """Sanitize pre-migration raw `last_error` text without disclosing internals."""
    text = raw_error.strip()
    lower = text.lower()
    if lower.startswith("blocked: awaiting review") or lower.startswith("blocked_awaiting_review"):
        return build_cron_outcome(
            "blocked_awaiting_review",
            target_status="ReviewRequired",
        )
    if text == "scheduled_target_failed":
        return build_cron_outcome("scheduled_target_failed", target_status="Failed")
    if text == "scheduled_target_rejected":
        return build_cron_outcome("scheduled_target_rejected", target_status="Rejected")
    return build_cron_outcome("scheduled_dispatch_failed")


def normalize_cron_outcome_for_consumer(
    raw_outcome: Any,
    raw_last_error: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Return `(sanitized_outcome, sanitized_last_error)` safe for API responses.

    Re-validates persisted JSON against the closed reason catalog so neither
    tampered rows nor pre-migration raw exception strings can leak internals.
    """
    if isinstance(raw_outcome, Mapping):
        reason_code = str(raw_outcome.get("reason_code") or "")
        if reason_code in _REASON_CATALOG:
            status, summary = _REASON_CATALOG[reason_code]
            target_status = raw_outcome.get("target_status")
            safe_target_status = (
                target_status if isinstance(target_status, str) and target_status in _VALID_TARGET_STATUSES
                else None
            )
            recorded_at = raw_outcome.get("recorded_at")
            safe_recorded_at = recorded_at if isinstance(recorded_at, str) and len(recorded_at) <= 64 else None
            outcome: Dict[str, Any] = {
                "status": status,
                "reason_code": reason_code,
                "summary": summary,
                "correlation_id": sanitize_correlation_id(raw_outcome.get("correlation_id")),
                "target_status": safe_target_status,
                "recorded_at": safe_recorded_at,
            }
            return outcome, format_sanitized_last_error(outcome)

    if isinstance(raw_last_error, str) and raw_last_error.strip():
        synthesized = _outcome_from_legacy_error(raw_last_error)
        return synthesized, format_sanitized_last_error(synthesized)

    return None, None


def derive_cron_blocker(outcome: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return structured `current_blocker` when the schedule needs intervention."""
    if not outcome:
        return None
    reason_code = str(outcome.get("reason_code") or "")
    status = str(outcome.get("status") or "")
    if reason_code not in _BLOCKER_METADATA:
        return None
    if status not in {"blocked", "awaiting_review", "error"}:
        return None
    title, recommended_action = _BLOCKER_METADATA[reason_code]
    _, summary = _REASON_CATALOG[reason_code]
    return {
        "code": reason_code,
        "title": title,
        "summary": summary,
        "recommended_action": recommended_action,
        "correlation_id": sanitize_correlation_id(outcome.get("correlation_id")),
    }


__all__ = [
    "CronEnqueueUnavailableError",
    "build_cron_outcome",
    "classify_cron_dispatch_exception",
    "derive_cron_blocker",
    "format_sanitized_last_error",
    "new_cron_error_correlation_id",
    "normalize_cron_outcome_for_consumer",
    "sanitize_correlation_id",
]
