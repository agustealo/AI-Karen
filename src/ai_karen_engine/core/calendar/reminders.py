"""Durable reminder candidates derived from the unified agenda.

Selection only: this module owns reminder identity, deduplication, ordering and
cancellation keys. It performs no delivery and creates no scheduler; delivery
must reuse an existing eligible channel and is NOT qualified by this slice.
"""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from enum import Enum
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.core.calendar.agenda import AgendaItem, AgendaPage, AgendaSourceType

_DELIVERABLE_STATUSES = {
    "scheduled", "todo", "in_progress",
}


class ReminderKind(str, Enum):
    EVENT = "event"
    DEADLINE = "deadline"
    AUTOMATION = "automation"


class ReminderCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reminder_id: str = Field(min_length=8, max_length=256)
    kind: ReminderKind
    source_type: AgendaSourceType
    source_id: str
    occurrence_id: str | None = None
    title: str
    due_at: datetime
    timezone: str
    status: str
    cancellation_key: str = Field(min_length=8, max_length=256)


def reminder_identity(item: AgendaItem, *, kind: ReminderKind | None = None) -> str:
    """Stable identity: same source occurrence always yields the same id."""
    resolved = kind or _kind_for(item)
    occurrence = item.occurrence_id or (
        item.starts_at.astimezone(dt_timezone.utc).isoformat() if item.starts_at is not None
        else item.start_date.isoformat() if item.start_date is not None else "none"
    )
    return f"{item.source_type.value}:{item.source_id}:{occurrence}:{resolved.value}"


def _kind_for(item: AgendaItem) -> ReminderKind:
    if item.source_type == AgendaSourceType.PLANNER:
        return ReminderKind.DEADLINE
    if item.source_type == AgendaSourceType.SCHEDULER:
        return ReminderKind.AUTOMATION
    return ReminderKind.EVENT


def select_reminders(
    page: AgendaPage,
    *,
    window_end: datetime,
    cancelled_ids: Iterable[str] = (),
    limit: int = 200,
) -> list[ReminderCandidate]:
    """Bounded, deduplicated reminder selection over an agenda page.

    ``cancelled_ids`` are reminder identities the owner cancelled; their
    exclusion is durable only when persisted by the caller in an existing
    authority. No delivery is attempted here.
    """
    if window_end.tzinfo is None or window_end.utcoffset() is None:
        raise ValueError("Reminder window end must be timezone-aware")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("Reminder limit must be between 1 and 500")
    cancelled = set(cancelled_ids)
    seen: set[str] = set()
    candidates: list[ReminderCandidate] = []
    for item in page.items:
        if item.source_type == AgendaSourceType.EXECUTION:
            # Historical runs are evidence, not future reminders.
            continue
        due_at = item.starts_at
        if due_at is None:
            continue
        if due_at > window_end:
            continue
        if item.status not in _DELIVERABLE_STATUSES:
            continue
        kind = _kind_for(item)
        identity = reminder_identity(item, kind=kind)
        if identity in seen or identity in cancelled:
            continue
        seen.add(identity)
        candidates.append(ReminderCandidate(
            reminder_id=identity,
            kind=kind,
            source_type=item.source_type,
            source_id=item.source_id,
            occurrence_id=item.occurrence_id,
            title=item.title,
            due_at=due_at,
            timezone=item.timezone,
            status=item.status,
            cancellation_key=identity,
        ))
    candidates.sort(key=lambda candidate: (candidate.due_at, candidate.reminder_id))
    return candidates[:limit]


__all__ = ["ReminderCandidate", "ReminderKind", "reminder_identity", "select_reminders"]
