"""Unified temporal agenda projection tests."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai_karen_engine.core.calendar.agenda import (
    AgendaSourceType,
    AgendaTemporalKind,
    TemporalAgendaService,
)
from ai_karen_engine.core.calendar.contracts import CalendarEvent, CalendarEventPage
from ai_karen_engine.core.planner.contracts import CommitmentStatus, PersonalCommitment

WINDOW_START = datetime(2026, 12, 23, 5, 0, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 12, 26, 5, 0, tzinfo=timezone.utc)


def _user():
    return SimpleNamespace(tenant_id=str(uuid4()), user_id=str(uuid4()), is_active=True)


def _event(**overrides):
    tenant, owner = uuid4(), uuid4()
    values = dict(
        id=uuid4(), tenant_id=tenant, owner_id=owner, title="Engineering review",
        starts_at=datetime(2026, 12, 23, 16, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 23, 17, 0, tzinfo=timezone.utc),
        timezone="America/New_York", revision=1,
        created_at=datetime(2026, 12, 20, tzinfo=timezone.utc),
        updated_at=datetime(2026, 12, 20, tzinfo=timezone.utc),
    )
    values.update(overrides)
    return CalendarEvent(**values)


def _commitment(**overrides):
    values = dict(
        id=uuid4(), tenant_id=uuid4(), owner_id=uuid4(),
        title="Submit report", status=CommitmentStatus.TODO,
        due_at=datetime(2026, 12, 24, 22, 0, tzinfo=timezone.utc),
        timezone="America/New_York", revision=1,
        created_at=datetime(2026, 12, 20, tzinfo=timezone.utc),
        updated_at=datetime(2026, 12, 20, tzinfo=timezone.utc),
    )
    values.update(overrides)
    return PersonalCommitment(**values)


class _Calendar:
    def __init__(self, page, occurrences=None):
        self.page = page
        self.occurrences = occurrences or {}
        self.calls = []

    async def list_owned(self, **kwargs):
        self.calls.append(("list_owned", kwargs))
        return self.page

    async def list_occurrences(self, **kwargs):
        self.calls.append(("list_occurrences", kwargs))
        return self.occurrences.get(kwargs["series_id"], CalendarEventPage(items=[], next_cursor=None, has_more=False))


class _Planner:
    def __init__(self, items, error=None):
        self.items = items
        self.error = error
        self.calls = []

    async def list_due_between(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.items


class _Definitions:
    def __init__(self, records=None, error=None):
        self.records = records or []
        self.error = error

    async def list_cron(self, **kwargs):
        if self.error:
            raise self.error
        return self.records


class _Jobs:
    def __init__(self, records=None, error=None):
        self.records = records or []
        self.error = error

    async def list_jobs(self, user):
        if self.error:
            raise self.error
        return self.records


def _cron_record():
    return {
        "id": "cron-jamaica",
        "taskName": "Jamaica news",
        "schedule": "0 7 * * *",
        "timezone_id": "America/New_York",
        "enabled": True,
        "next_run_at": datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        "targetId": "task_research",
    }


def test_unified_agenda_represents_all_sources_without_mutation_authority():
    event = _event()
    planner = _Planner([_commitment()])
    definitions = _Definitions([_cron_record()])
    jobs = _Jobs([{
        "id": "job_briefing", "name": "Jamaica briefing run", "status": "Success",
        "last_run": datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc),
    }])
    service = TemporalAgendaService(
        calendar_service=_Calendar(CalendarEventPage(items=[event], next_cursor=None, has_more=False)),
        planner_service=planner,
        definition_service=definitions,
        job_service=jobs,
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York",
    ))
    assert page.partial is False
    kinds = {item.source_type for item in page.items}
    assert kinds == {
        AgendaSourceType.CALENDAR, AgendaSourceType.PLANNER,
        AgendaSourceType.SCHEDULER, AgendaSourceType.EXECUTION,
    }
    calendar_item = next(i for i in page.items if i.source_type == AgendaSourceType.CALENDAR)
    assert calendar_item.temporal_kind == AgendaTemporalKind.TIMED
    assert calendar_item.blocks_availability is True
    assert calendar_item.allowed_actions == ["open", "edit", "reschedule", "cancel"]
    planner_item = next(i for i in page.items if i.source_type == AgendaSourceType.PLANNER)
    assert planner_item.temporal_kind == AgendaTemporalKind.DEADLINE
    assert planner_item.blocks_availability is False
    assert planner_item.allowed_actions == ["open", "complete", "change_deadline"]
    scheduler_items = [i for i in page.items if i.source_type == AgendaSourceType.SCHEDULER]
    assert len(scheduler_items) == 3
    assert all(i.blocks_availability is False for i in scheduler_items)
    assert all("pause" in i.allowed_actions for i in scheduler_items)
    execution_item = next(i for i in page.items if i.source_type == AgendaSourceType.EXECUTION)
    assert execution_item.temporal_kind == AgendaTemporalKind.EXECUTION
    assert execution_item.status == "Success"
    assert execution_item.blocks_availability is False
    assert execution_item.allowed_actions == ["open", "view_execution"]
    ordered = [i.starts_at for i in page.items if i.starts_at is not None]
    assert ordered == sorted(ordered)


def test_planner_failure_yields_explicit_partial_agenda():
    service = TemporalAgendaService(
        calendar_service=_Calendar(CalendarEventPage(items=[_event()], next_cursor=None, has_more=False)),
        planner_service=_Planner([], error=RuntimeError("planner unavailable")),
        definition_service=_Definitions([_cron_record()]),
        job_service=_Jobs([]),
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York",
    ))
    assert page.partial is True
    statuses = {status.source_type: status.status for status in page.sources}
    assert statuses[AgendaSourceType.PLANNER] == "unavailable"
    assert statuses[AgendaSourceType.CALENDAR] == "ok"
    assert any(i.source_type == AgendaSourceType.CALENDAR for i in page.items)


def test_denied_source_is_not_reported_as_empty_success():
    class _Denied:
        async def list_owned(self, **kwargs):
            raise PermissionError("denied")

    service = TemporalAgendaService(
        calendar_service=_Denied(),
        planner_service=_Planner([_commitment()]),
        definition_service=_Definitions([]),
        job_service=_Jobs([]),
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York",
    ))
    statuses = {status.source_type: status.status for status in page.sources}
    assert statuses[AgendaSourceType.CALENDAR] == "denied"
    assert page.partial is True


def test_planner_items_outside_the_window_are_not_invented():
    outside = _commitment(due_at=datetime(2027, 1, 5, tzinfo=timezone.utc))
    service = TemporalAgendaService(
        calendar_service=_Calendar(CalendarEventPage(items=[], next_cursor=None, has_more=False)),
        planner_service=_Planner([outside]),
        definition_service=_Definitions([]),
        job_service=_Jobs([]),
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York",
    ))
    assert page.items == []


def test_recurring_series_is_projected_through_its_owner_service():
    series = _event(recurrence_rule="FREQ=DAILY;COUNT=3", title="Jamaica news")
    occurrence = _event(
        id=uuid4(), title="Jamaica news", series_id=series.id,
        occurrence_key="20261223T120000Z",
        starts_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc),
    )
    calendar = _Calendar(
        CalendarEventPage(items=[series], next_cursor=None, has_more=False),
        occurrences={series.id: CalendarEventPage(items=[occurrence], next_cursor=None, has_more=False)},
    )
    service = TemporalAgendaService(
        calendar_service=calendar, planner_service=_Planner([]), definition_service=_Definitions([]),
        job_service=_Jobs([]),
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    assert len(page.items) == 1
    item = page.items[0]
    assert item.occurrence_id == "20261223T120000Z"
    assert item.source_id == str(series.id)
    assert "cancel_occurrence" in item.allowed_actions
    assert [name for name, _ in calendar.calls] == ["list_owned", "list_occurrences"]


def test_schedule_change_moves_projection_without_creating_calendar_records():
    record = _cron_record()
    definitions = _Definitions([record])
    service = TemporalAgendaService(
        calendar_service=_Calendar(CalendarEventPage(items=[], next_cursor=None, has_more=False)),
        planner_service=_Planner([]), definition_service=definitions, job_service=_Jobs([]),
    )
    first = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    assert [i.starts_at for i in first.items][:1] == [
        datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    ]
    record["next_run_at"] = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    second = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    assert [i.starts_at for i in second.items][:1] == [
        datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    ]
    assert all(i.source_type == AgendaSourceType.SCHEDULER for i in second.items)
    assert not hasattr(service, "execute")


def test_forbidden_window_and_unknown_source_fail_closed():
    service = TemporalAgendaService(
        calendar_service=_Calendar(CalendarEventPage(items=[], next_cursor=None, has_more=False)),
        planner_service=_Planner([]), definition_service=_Definitions([]),
        job_service=_Jobs([]),
    )
    with pytest.raises(ValueError):
        asyncio.run(service.agenda(
            user=_user(), window_start=WINDOW_END, window_end=WINDOW_START,
            timezone="America/New_York",
        ))
    with pytest.raises(ValueError):
        asyncio.run(service.agenda(
            user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
            timezone="America/New_York", sources=["not-a-source"],
        ))
