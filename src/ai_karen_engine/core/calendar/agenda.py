"""Unified temporal agenda projection.

One authorized read contract over existing authorities: personal calendar
events, personal-planner commitments and the automation scheduler. This module
owns no persistence and never mutates a source record; actions are routed back
to the originating authority.

Projection rules (CAL-06R1 temporal authority convergence):

- The calendar owner already expands recurring series into canonical
  occurrences. This projection consumes that result instead of expanding a
  second time, so every occurrence appears exactly once with its real series
  and occurrence identity.
- The scheduler owner's cron recurrence is authoritative for scheduled times.
  The projection advances to the next genuine occurrence inside the window and
  never manufactures one at the window boundary.
- Every source reports whether retrieval was complete. A truncated or failed
  source is disclosed and can never look like an empty successful result.
- ``allowed_actions`` follows the caller's actual write permissions. Seeing a
  record never implies being allowed to mutate it, and each authority still
  re-checks its own boundary when the action arrives.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone as dt_timezone
from enum import Enum
from typing import Any, Callable, Iterable, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.core.calendar.contracts import CalendarEvent, CalendarEventPage
from ai_karen_engine.services.calendar_events import CalendarEventService

MAX_AGENDA_WINDOW = timedelta(days=366)
MAX_AGENDA_ITEMS = 500
MAX_CRON_OCCURRENCES_PER_SCHEDULE = 100

# Bounded, explicit source-level retrieval. Every bound here can be exhausted;
# exhausting one marks the source incomplete instead of shortening the agenda
# silently.
CALENDAR_PAGE_LIMIT = 200
MAX_CALENDAR_PAGES = 10
MAX_CALENDAR_SOURCE_ITEMS = CALENDAR_PAGE_LIMIT * MAX_CALENDAR_PAGES
MAX_PLANNER_SOURCE_ITEMS = 200

# A source read is only allowed to report `ok` if it retrieved every record the
# source exposes for the requested window.
_SOURCE_ERROR_TRUNCATED = "source_result_truncated"

PermissionCheck = Callable[[UserData, Permission], bool]


class AgendaSourceType(str, Enum):
    CALENDAR = "calendar"
    PLANNER = "planner"
    SCHEDULER = "scheduler"
    EXECUTION = "execution"


class AgendaTemporalKind(str, Enum):
    TIMED = "timed"
    ALL_DAY = "all_day"
    DEADLINE = "deadline"
    SCHEDULE = "schedule"
    EXECUTION = "execution"


class AgendaSourceStatus(BaseModel):
    """Outcome of one source read.

    ``status`` reports authorization and availability. ``complete`` reports
    whether the whole result set for the window was retrieved: an ``ok`` source
    that hit its retrieval bound has ``complete=False`` and names the reason in
    ``error``. Completeness is about the records the source exposes today, not
    a claim that the source is a complete history.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_type: AgendaSourceType
    status: Literal["ok", "denied", "unavailable"]
    complete: bool = True
    error: str | None = None


class AgendaItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_type: AgendaSourceType
    source_id: str = Field(min_length=1, max_length=128)
    occurrence_id: str | None = Field(default=None, max_length=128)
    title: str = Field(min_length=1, max_length=240)
    temporal_kind: AgendaTemporalKind
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None
    timezone: str = Field(min_length=1, max_length=128)
    status: str = Field(min_length=1, max_length=64)
    blocks_availability: bool = False
    allowed_actions: list[str] = Field(default_factory=list, max_length=16)
    revision: int = Field(ge=1)
    source_reference: dict[str, str] = Field(default_factory=dict)


class AgendaPage(BaseModel):
    """One agenda response.

    ``partial`` is true when any source was denied, unavailable or truncated, so
    the page is not the whole truth for the window. ``has_more`` is true only
    when the response itself was capped at ``limit`` and dropped items from the
    page. They answer different questions and neither implies the other.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    window_start: datetime
    window_end: datetime
    timezone: str
    items: list[AgendaItem]
    sources: list[AgendaSourceStatus]
    partial: bool
    has_more: bool = False


@dataclass(frozen=True)
class _Projection:
    """Items from one source plus whether that source was fully retrieved."""

    items: list[AgendaItem]
    complete: bool


def _rbac_permission_check(user: UserData, permission: Permission) -> bool:
    """Canonical write authority; fails closed rather than guessing."""
    try:
        return bool(get_rbac_manager().has_permission(user, permission))
    except Exception:
        return False


def _validate_window(
    window_start: datetime, window_end: datetime, timezone: str, limit: int,
) -> None:
    for label, value in (("start", window_start), ("end", window_end)):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"Agenda window {label} must be timezone-aware")
    if window_start >= window_end:
        raise ValueError("Agenda window must end after it starts")
    if window_end - window_start > MAX_AGENDA_WINDOW:
        raise ValueError("Agenda window exceeds 366 days")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown agenda timezone") from exc
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_AGENDA_ITEMS:
        raise ValueError("Agenda limit must be between 1 and 500")


def _sort_key(item: AgendaItem) -> tuple[int, str, str, str]:
    if item.starts_at is not None:
        return (0, item.starts_at.astimezone(dt_timezone.utc).isoformat(), item.source_id, item.occurrence_id or "")
    if item.start_date is not None:
        return (1, item.start_date.isoformat(), item.source_id, item.occurrence_id or "")
    return (2, "", item.source_id, item.occurrence_id or "")


class TemporalAgendaService:
    """Read-only composition of the calendar, planner and scheduler owners."""

    def __init__(
        self,
        *,
        calendar_service: CalendarEventService | None = None,
        planner_service: Any | None = None,
        definition_service: Any | None = None,
        job_service: Any | None = None,
        permission_check: PermissionCheck | None = None,
    ) -> None:
        self._calendar = calendar_service
        self._planner = planner_service
        self._definitions = definition_service
        self._jobs = job_service
        self._permission_check = permission_check or _rbac_permission_check

    def _calendar_service(self) -> CalendarEventService:
        if self._calendar is None:
            self._calendar = CalendarEventService()
        return self._calendar

    def _planner_service(self) -> Any:
        if self._planner is None:
            from ai_karen_engine.services.personal_planner import PersonalPlannerService

            self._planner = PersonalPlannerService()
        return self._planner

    def _definition_service(self) -> Any:
        if self._definitions is None:
            from ai_karen_engine.services.automation.definitions import (
                get_automation_definition_service,
            )

            self._definitions = get_automation_definition_service()
        return self._definitions

    def _job_service(self) -> Any:
        if self._jobs is None:
            from ai_karen_engine.services.job_service import get_job_service

            self._jobs = get_job_service()
        return self._jobs

    def _can_write(self, user: UserData, permission: Permission) -> bool:
        try:
            return bool(self._permission_check(user, permission))
        except Exception:
            return False

    async def agenda(
        self,
        *,
        user: UserData,
        window_start: datetime,
        window_end: datetime,
        timezone: str,
        sources: Iterable[AgendaSourceType] | None = None,
        limit: int = 200,
        calendar_write_enabled: bool = True,
    ) -> AgendaPage:
        _validate_window(window_start, window_end, timezone, limit)
        requested = list(sources) if sources is not None else [
            AgendaSourceType.CALENDAR,
            AgendaSourceType.PLANNER,
            AgendaSourceType.SCHEDULER,
            AgendaSourceType.EXECUTION,
        ]
        unknown = [value for value in requested if value not in set(AgendaSourceType)]
        if unknown:
            raise ValueError("Unknown agenda source")
        requested = list(dict.fromkeys(requested))

        items: list[AgendaItem] = []
        statuses: list[AgendaSourceStatus] = []

        if AgendaSourceType.CALENDAR in requested:
            writable = bool(calendar_write_enabled) and self._can_write(
                user, Permission.CALENDAR_WRITE,
            )
            try:
                projection = await self._calendar_items(
                    user=user, window_start=window_start, window_end=window_end,
                    timezone=timezone, writable=writable,
                )
                items.extend(projection.items)
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.CALENDAR, status="ok",
                    complete=projection.complete,
                    error=None if projection.complete else _SOURCE_ERROR_TRUNCATED,
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.CALENDAR, status="denied",
                    complete=False,
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.CALENDAR,
                    status="unavailable", complete=False,
                    error="calendar_projection_failed",
                ))

        if AgendaSourceType.PLANNER in requested:
            try:
                projection = await self._planner_items(
                    user=user, window_start=window_start, window_end=window_end,
                    writable=self._can_write(user, Permission.PLANNER_WRITE),
                )
                items.extend(projection.items)
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.PLANNER, status="ok",
                    complete=projection.complete,
                    error=None if projection.complete else _SOURCE_ERROR_TRUNCATED,
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.PLANNER, status="denied",
                    complete=False,
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.PLANNER,
                    status="unavailable", complete=False,
                    error="planner_projection_failed",
                ))

        if AgendaSourceType.SCHEDULER in requested:
            try:
                projection = await self._scheduler_items(
                    user=user, window_start=window_start, window_end=window_end,
                    writable=self._can_write(user, Permission.SCHEDULER_WRITE),
                )
                items.extend(projection.items)
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.SCHEDULER, status="ok",
                    complete=projection.complete,
                    error=None if projection.complete else _SOURCE_ERROR_TRUNCATED,
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.SCHEDULER, status="denied",
                    complete=False,
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.SCHEDULER,
                    status="unavailable", complete=False,
                    error="scheduler_projection_failed",
                ))

        if AgendaSourceType.EXECUTION in requested:
            try:
                projection = await self._execution_items(
                    user=user, window_start=window_start, window_end=window_end,
                )
                items.extend(projection.items)
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.EXECUTION, status="ok",
                    complete=projection.complete,
                    error=None if projection.complete else _SOURCE_ERROR_TRUNCATED,
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.EXECUTION, status="denied",
                    complete=False,
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.EXECUTION,
                    status="unavailable", complete=False,
                    error="execution_projection_failed",
                ))

        items.sort(key=_sort_key)
        has_more = len(items) > limit
        return AgendaPage(
            window_start=window_start,
            window_end=window_end,
            timezone=timezone,
            items=items[:limit],
            sources=statuses,
            partial=any(
                status.status != "ok" or not status.complete for status in statuses
            ),
            has_more=has_more,
        )

    async def _calendar_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
        timezone: str, writable: bool,
    ) -> _Projection:
        """Consume the calendar owner's canonical, already-expanded projection.

        ``list_owned`` returns single events and every in-window occurrence of
        each recurring series, with ``series_id``/``occurrence_key`` set. Those
        rows are final: expanding them again would look up a generated
        occurrence id as a series id and lose the series identity.
        """
        service = self._calendar_service()
        collected: list[CalendarEvent] = []
        complete = True
        cursor: str | None = None
        pages = 0
        while True:
            page: CalendarEventPage = await service.list_owned(
                user=user, window_start=window_start, window_end=window_end,
                timezone=timezone, include_cancelled=False,
                limit=CALENDAR_PAGE_LIMIT, cursor=cursor,
            )
            collected.extend(page.items)
            pages += 1
            if len(collected) >= MAX_CALENDAR_SOURCE_ITEMS:
                if page.has_more:
                    # Bound reached with rows still unread: never present this
                    # as a complete calendar.
                    complete = False
                    collected = collected[:MAX_CALENDAR_SOURCE_ITEMS]
                break
            if not page.has_more:
                break
            if not page.next_cursor:
                # More rows exist but the owner gave no way to advance.
                complete = False
                break
            if pages >= MAX_CALENDAR_PAGES:
                complete = False
                break
            cursor = page.next_cursor

        items: list[AgendaItem] = []
        for event in collected:
            if event.recurrence_rule is not None and event.series_id is None:
                # A series row without occurrence identity: the only case that
                # still needs the owner's expansion, and it is always expanded
                # by its persisted series id.
                try:
                    occurrences = await service.list_occurrences(
                        user=user, series_id=event.id, window_start=window_start,
                        window_end=window_end, timezone=timezone,
                    )
                except PermissionError:
                    raise
                except Exception:
                    # One unexpandable series must not void the whole calendar.
                    complete = False
                    continue
                for occurrence in occurrences.items:
                    items.append(_calendar_item(occurrence, writable=writable))
                continue
            if event.series_id is not None and not event.occurrence_key:
                # Recurring membership without an occurrence key cannot be
                # addressed for a series-aware mutation; do not pretend.
                complete = False
                continue
            items.append(_calendar_item(event, writable=writable))
        return _Projection(items=items, complete=complete)

    async def _planner_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
        writable: bool,
    ) -> _Projection:
        commitments = await self._planner_service().list_due_between(
            user=user, start=window_start, end=window_end,
            limit=MAX_PLANNER_SOURCE_ITEMS,
        )
        # The planner read is bounded and has no cursor, so a full page cannot
        # be proven complete: disclose that instead of claiming it is.
        complete = len(commitments) < MAX_PLANNER_SOURCE_ITEMS
        items: list[AgendaItem] = []
        for commitment in commitments[:MAX_PLANNER_SOURCE_ITEMS]:
            if commitment.due_at is None or commitment.status.value == "cancelled":
                continue
            if not window_start <= commitment.due_at < window_end:
                continue
            open_status = commitment.status.value in {"todo", "in_progress"}
            actions = ["open"]
            if open_status and writable:
                actions.extend(["complete", "change_deadline"])
            items.append(AgendaItem(
                source_type=AgendaSourceType.PLANNER,
                source_id=str(commitment.id),
                title=commitment.title,
                temporal_kind=AgendaTemporalKind.DEADLINE,
                starts_at=commitment.due_at,
                timezone=commitment.timezone,
                status=commitment.status.value,
                blocks_availability=False,
                allowed_actions=actions,
                revision=commitment.revision,
                source_reference={"kind": "planner_commitment", "id": str(commitment.id)},
            ))
        return _Projection(items=items, complete=complete)

    async def _scheduler_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
        writable: bool,
    ) -> _Projection:
        from ai_karen_engine.services.automation.definitions import next_cron_run

        records = await self._definition_service().list_cron(user=user)
        items: list[AgendaItem] = []
        complete = True
        for record in records:
            if not record.get("enabled"):
                continue
            schedule = str(record.get("schedule") or "").strip()
            record_id = str(record.get("id") or "").strip()
            if not schedule or not record_id:
                complete = False
                continue
            timezone_id = str(record.get("timezone_id") or "UTC")
            next_run = record.get("next_run_at")
            if not isinstance(next_run, datetime) or next_run.tzinfo is None:
                # Enabled but without a resolvable next run: the schedule's
                # future is unknown, so scheduled times cannot be claimed.
                complete = False
                continue
            # next_run_at is the earliest instant the scheduler may still fire.
            # Nothing before it can be presented as a scheduled time, and the
            # cron recurrence decides the real grid from there on. Using
            # max(next_run, window_start) as an occurrence would invent one at
            # the window boundary.
            anchor = max(next_run, window_start)
            if anchor >= window_end:
                continue
            try:
                cursor = next_cron_run(
                    schedule, timezone_id=timezone_id,
                    now=anchor - timedelta(seconds=1),
                )
            except Exception:
                complete = False
                continue
            emitted = 0
            while cursor < window_end:
                if emitted >= MAX_CRON_OCCURRENCES_PER_SCHEDULE:
                    complete = False
                    break
                actions = ["open", "inspect_schedule"]
                if writable:
                    actions.extend(["pause", "reschedule"])
                items.append(AgendaItem(
                    source_type=AgendaSourceType.SCHEDULER,
                    source_id=record_id,
                    occurrence_id=cursor.astimezone(dt_timezone.utc).isoformat(),
                    title=str(record.get("taskName") or "Scheduled automation"),
                    temporal_kind=AgendaTemporalKind.SCHEDULE,
                    starts_at=cursor,
                    timezone=timezone_id,
                    status="scheduled",
                    blocks_availability=False,
                    allowed_actions=actions,
                    revision=1,
                    source_reference={
                        "kind": "automation_cron",
                        "id": record_id,
                        "target_id": str(record.get("targetId") or ""),
                    },
                ))
                emitted += 1
                try:
                    cursor = next_cron_run(
                        schedule, timezone_id=timezone_id,
                        now=cursor + timedelta(seconds=1),
                    )
                except Exception:
                    complete = False
                    break
        return _Projection(items=items, complete=complete)

    async def _execution_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
    ) -> _Projection:
        jobs = await self._job_service().list_jobs(user)
        items: list[AgendaItem] = []
        for job in jobs:
            ran_at = job.get("last_run")
            if not isinstance(ran_at, datetime) or ran_at.tzinfo is None:
                continue
            if not window_start <= ran_at < window_end:
                continue
            status = str(job.get("status") or "unknown")
            items.append(AgendaItem(
                source_type=AgendaSourceType.EXECUTION,
                source_id=str(job.get("id") or ""),
                occurrence_id=ran_at.astimezone(dt_timezone.utc).isoformat(),
                title=str(job.get("name") or "Automation run"),
                temporal_kind=AgendaTemporalKind.EXECUTION,
                starts_at=ran_at,
                timezone="UTC",
                status=status,
                blocks_availability=False,
                allowed_actions=["open", "view_execution"],
                revision=1,
                source_reference={
                    "kind": "automation_job",
                    "id": str(job.get("id") or ""),
                },
            ))
        return _Projection(items=items, complete=True)


def _calendar_item(event: CalendarEvent, *, writable: bool) -> AgendaItem:
    """Project one canonical calendar record for the agenda.

    An expanded occurrence carries its series id and occurrence key; a single
    event carries neither. Mutation eligibility follows the caller's write
    permission, and never widens what the calendar authority will accept.
    """
    series_id = event.series_id or event.id
    recurring = event.recurrence_rule is not None and event.series_id is not None
    all_day = event.starts_at is None
    reference = {"kind": "calendar_event", "id": str(series_id)}
    if event.series_id is not None and event.occurrence_key:
        reference["series_id"] = str(event.series_id)
        reference["occurrence_key"] = event.occurrence_key

    if recurring:
        actions = ["open"]
        if writable:
            actions.extend([
                "edit_occurrence", "edit_series",
                "cancel_occurrence", "cancel_series",
            ])
    elif all_day:
        actions = ["open"] + (["edit", "cancel"] if writable else [])
    else:
        actions = ["open"] + (
            ["edit", "reschedule", "cancel"] if writable else []
        )

    if all_day:
        return AgendaItem(
            source_type=AgendaSourceType.CALENDAR,
            source_id=str(series_id),
            occurrence_id=event.occurrence_key,
            title=event.title,
            temporal_kind=AgendaTemporalKind.ALL_DAY,
            start_date=event.start_date,
            end_date=event.end_date,
            timezone=event.timezone,
            status=event.status,
            blocks_availability=True,
            allowed_actions=actions,
            revision=event.revision,
            source_reference=reference,
        )
    return AgendaItem(
        source_type=AgendaSourceType.CALENDAR,
        source_id=str(series_id),
        occurrence_id=event.occurrence_key,
        title=event.title,
        temporal_kind=AgendaTemporalKind.TIMED,
        starts_at=event.starts_at,
        ends_at=event.ends_at,
        timezone=event.timezone,
        status=event.status,
        blocks_availability=True,
        allowed_actions=actions,
        revision=event.revision,
        source_reference=reference,
    )


__all__ = [
    "AgendaItem",
    "AgendaPage",
    "AgendaSourceStatus",
    "AgendaSourceType",
    "AgendaTemporalKind",
    "TemporalAgendaService",
]
