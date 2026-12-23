"""Unified temporal agenda projection.

One authorized read contract over existing authorities: personal calendar
events, personal-planner commitments and the automation scheduler. This module
owns no persistence and never mutates a source record; actions are routed back
to the originating authority.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone as dt_timezone
from enum import Enum
from typing import Any, Iterable, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.calendar.contracts import CalendarEvent, CalendarEventPage
from ai_karen_engine.services.calendar_events import CalendarEventService

MAX_AGENDA_WINDOW = timedelta(days=366)
MAX_AGENDA_ITEMS = 500
MAX_CRON_OCCURRENCES_PER_SCHEDULE = 100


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
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_type: AgendaSourceType
    status: Literal["ok", "denied", "unavailable"]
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
    model_config = ConfigDict(extra="forbid", frozen=True)

    window_start: datetime
    window_end: datetime
    timezone: str
    items: list[AgendaItem]
    sources: list[AgendaSourceStatus]
    partial: bool
    has_more: bool = False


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


def _sort_key(item: AgendaItem) -> tuple[int, str, str]:
    if item.starts_at is not None:
        return (0, item.starts_at.astimezone(dt_timezone.utc).isoformat(), item.source_id)
    if item.start_date is not None:
        return (1, item.start_date.isoformat(), item.source_id)
    return (2, "", item.source_id)


class TemporalAgendaService:
    """Read-only composition of the calendar, planner and scheduler owners."""

    def __init__(
        self,
        *,
        calendar_service: CalendarEventService | None = None,
        planner_service: Any | None = None,
        definition_service: Any | None = None,
        job_service: Any | None = None,
    ) -> None:
        self._calendar = calendar_service
        self._planner = planner_service
        self._definitions = definition_service
        self._jobs = job_service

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

    async def agenda(
        self,
        *,
        user: UserData,
        window_start: datetime,
        window_end: datetime,
        timezone: str,
        sources: Iterable[AgendaSourceType] | None = None,
        limit: int = 200,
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
            try:
                items.extend(
                    await self._calendar_items(
                        user=user, window_start=window_start,
                        window_end=window_end, timezone=timezone,
                    )
                )
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.CALENDAR, status="ok",
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.CALENDAR, status="denied",
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.CALENDAR,
                    status="unavailable", error="calendar_projection_failed",
                ))

        if AgendaSourceType.PLANNER in requested:
            try:
                items.extend(await self._planner_items(
                    user=user, window_start=window_start, window_end=window_end,
                ))
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.PLANNER, status="ok",
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.PLANNER, status="denied",
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.PLANNER,
                    status="unavailable", error="planner_projection_failed",
                ))

        if AgendaSourceType.SCHEDULER in requested:
            try:
                items.extend(await self._scheduler_items(
                    user=user, window_start=window_start, window_end=window_end,
                ))
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.SCHEDULER, status="ok",
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.SCHEDULER, status="denied",
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.SCHEDULER,
                    status="unavailable", error="scheduler_projection_failed",
                ))

        if AgendaSourceType.EXECUTION in requested:
            try:
                items.extend(await self._execution_items(
                    user=user, window_start=window_start, window_end=window_end,
                ))
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.EXECUTION, status="ok",
                ))
            except PermissionError:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.EXECUTION, status="denied",
                ))
            except Exception:
                statuses.append(AgendaSourceStatus(
                    source_type=AgendaSourceType.EXECUTION,
                    status="unavailable", error="execution_projection_failed",
                ))

        items.sort(key=_sort_key)
        has_more = len(items) > limit
        return AgendaPage(
            window_start=window_start,
            window_end=window_end,
            timezone=timezone,
            items=items[:limit],
            sources=statuses,
            partial=any(status.status != "ok" for status in statuses),
            has_more=has_more,
        )

    async def _calendar_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
        timezone: str,
    ) -> list[AgendaItem]:
        service = self._calendar_service()
        page: CalendarEventPage = await service.list_owned(
            user=user, window_start=window_start, window_end=window_end,
            timezone=timezone, include_cancelled=False,
            limit=200,
        )
        items: list[AgendaItem] = []
        for event in page.items:
            if event.recurrence_rule is None:
                items.append(_calendar_item(event))
                continue
            occurrences = await service.list_occurrences(
                user=user, series_id=event.id, window_start=window_start,
                window_end=window_end, timezone=timezone,
            )
            for occurrence in occurrences.items:
                items.append(_calendar_item(occurrence, series=event))
        return items

    async def _planner_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
    ) -> list[AgendaItem]:
        commitments = await self._planner_service().list_due_between(
            user=user, start=window_start, end=window_end, limit=20,
        )
        items: list[AgendaItem] = []
        for commitment in commitments:
            if commitment.due_at is None or commitment.status in {"cancelled"}:
                continue
            if not window_start <= commitment.due_at < window_end:
                continue
            open_status = commitment.status in {"todo", "in_progress"}
            items.append(AgendaItem(
                source_type=AgendaSourceType.PLANNER,
                source_id=str(commitment.id),
                title=commitment.title,
                temporal_kind=AgendaTemporalKind.DEADLINE,
                starts_at=commitment.due_at,
                timezone=commitment.timezone,
                status=commitment.status.value,
                blocks_availability=False,
                allowed_actions=(
                    ["open", "complete", "change_deadline"] if open_status
                    else ["open"]
                ),
                revision=commitment.revision,
                source_reference={"kind": "planner_commitment", "id": str(commitment.id)},
            ))
        return items

    async def _scheduler_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
    ) -> list[AgendaItem]:
        records = await self._definition_service().list_cron(user=user)
        items: list[AgendaItem] = []
        for record in records:
            if not record.get("enabled"):
                continue
            schedule = str(record.get("schedule") or "").strip()
            if not schedule:
                continue
            timezone_id = str(record.get("timezone_id") or "UTC")
            next_run = record.get("next_run_at")
            if not isinstance(next_run, datetime):
                continue
            cursor = max(next_run, window_start)
            emitted = 0
            while cursor < window_end and emitted < MAX_CRON_OCCURRENCES_PER_SCHEDULE:
                from ai_karen_engine.services.automation.definitions import next_cron_run

                items.append(AgendaItem(
                    source_type=AgendaSourceType.SCHEDULER,
                    source_id=str(record.get("id") or ""),
                    occurrence_id=cursor.astimezone(dt_timezone.utc).isoformat(),
                    title=str(record.get("taskName") or "Scheduled automation"),
                    temporal_kind=AgendaTemporalKind.SCHEDULE,
                    starts_at=cursor,
                    timezone=timezone_id,
                    status="scheduled",
                    blocks_availability=False,
                    allowed_actions=["open", "inspect_schedule", "pause", "reschedule"],
                    revision=1,
                    source_reference={
                        "kind": "automation_cron",
                        "id": str(record.get("id") or ""),
                        "target_id": str(record.get("targetId") or ""),
                    },
                ))
                emitted += 1
                cursor = next_cron_run(schedule, timezone_id=timezone_id, now=cursor + timedelta(seconds=1))
        return items

    async def _execution_items(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
    ) -> list[AgendaItem]:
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
        return items


def _calendar_item(event: CalendarEvent, *, series: CalendarEvent | None = None) -> AgendaItem:
    all_day = event.starts_at is None
    recurring = (series or event).recurrence_rule is not None
    if all_day:
        actions = ["open", "edit", "cancel"]
        if recurring:
            actions = ["open", "edit_occurrence", "edit_series", "cancel_occurrence", "cancel_series"]
        return AgendaItem(
            source_type=AgendaSourceType.CALENDAR,
            source_id=str((series or event).id),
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
            source_reference={"kind": "calendar_event", "id": str((series or event).id)},
        )
    actions = ["open", "edit", "reschedule", "cancel"]
    if recurring:
        actions = ["open", "edit_occurrence", "edit_series", "cancel_occurrence", "cancel_series"]
    return AgendaItem(
        source_type=AgendaSourceType.CALENDAR,
        source_id=str((series or event).id),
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
        source_reference={"kind": "calendar_event", "id": str((series or event).id)},
    )


__all__ = [
    "AgendaItem",
    "AgendaPage",
    "AgendaSourceStatus",
    "AgendaSourceType",
    "AgendaTemporalKind",
    "TemporalAgendaService",
]
