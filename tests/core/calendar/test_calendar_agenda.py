"""Unified temporal agenda projection tests.

The projection consumes each owner's canonical result set: the calendar owner
already expands recurring series into occurrences, the scheduler owner owns the
cron grid, and each authority owns its own write boundary.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

import ai_karen_engine.core.calendar.agenda as agenda_module
from ai_karen_engine.core.calendar.agenda import (
    MAX_CRON_OCCURRENCES_PER_SCHEDULE,
    MAX_PLANNER_SOURCE_ITEMS,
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


def _occurrence(series, *, key, starts_at, ends_at, **overrides):
    """An occurrence as the calendar repository returns it: rule inherited."""
    return _event(
        id=uuid4(), title=series.title, series_id=series.id,
        occurrence_key=key, recurrence_rule=series.recurrence_rule,
        starts_at=starts_at, ends_at=ends_at, **overrides,
    )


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
    def __init__(self, pages, occurrences=None):
        self.pages = list(pages) if isinstance(pages, list) else [pages]
        self.occurrences = occurrences or {}
        self.calls = []

    @property
    def names(self):
        return [name for name, _ in self.calls]

    async def list_owned(self, **kwargs):
        index = len([call for call in self.calls if call[0] == "list_owned"])
        self.calls.append(("list_owned", kwargs))
        return self.pages[min(index, len(self.pages) - 1)]

    async def list_occurrences(self, **kwargs):
        self.calls.append(("list_occurrences", kwargs))
        result = self.occurrences.get(
            kwargs["series_id"],
            CalendarEventPage(items=[], next_cursor=None, has_more=False),
        )
        if isinstance(result, Exception):
            raise result
        return result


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


def _cron_record(**overrides):
    values = {
        "id": "cron-jamaica",
        "taskName": "Jamaica news",
        "schedule": "0 7 * * *",
        "timezone_id": "America/New_York",
        "enabled": True,
        "next_run_at": datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        "targetId": "task_research",
    }
    values.update(overrides)
    return values


def _writable(user, permission):
    return True


def _read_only(user, permission):
    return False


def _service(**overrides):
    kwargs = dict(
        calendar_service=_Calendar(CalendarEventPage(items=[], next_cursor=None, has_more=False)),
        planner_service=_Planner([]),
        definition_service=_Definitions([]),
        job_service=_Jobs([]),
        permission_check=_writable,
    )
    kwargs.update(overrides)
    return TemporalAgendaService(**kwargs)


def test_unified_agenda_represents_all_sources_without_mutation_authority():
    event = _event()
    planner = _Planner([_commitment()])
    definitions = _Definitions([_cron_record()])
    jobs = _Jobs([{
        "id": "job_briefing", "name": "Jamaica briefing run", "status": "Success",
        "last_run": datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc),
    }])
    service = _service(
        calendar_service=_Calendar(
            CalendarEventPage(items=[event], next_cursor=None, has_more=False),
        ),
        planner_service=planner, definition_service=definitions, job_service=jobs,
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
    assert all(status.complete for status in page.sources)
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


def test_read_only_principal_is_not_offered_mutations():
    service = _service(
        calendar_service=_Calendar(CalendarEventPage(
            items=[_event()], next_cursor=None, has_more=False,
        )),
        planner_service=_Planner([_commitment()]),
        definition_service=_Definitions([_cron_record()]),
        permission_check=_read_only,
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York",
    ))
    actions = {item.source_type: item.allowed_actions for item in page.items}
    assert actions[AgendaSourceType.CALENDAR] == ["open"]
    assert actions[AgendaSourceType.PLANNER] == ["open"]
    assert actions[AgendaSourceType.SCHEDULER] == ["open", "inspect_schedule"]


def test_calendar_write_feature_gate_removes_calendar_mutations_only():
    service = _service(
        calendar_service=_Calendar(CalendarEventPage(
            items=[_event()], next_cursor=None, has_more=False,
        )),
        planner_service=_Planner([_commitment()]),
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR, AgendaSourceType.PLANNER],
        calendar_write_enabled=False,
    ))
    calendar_item = next(i for i in page.items if i.source_type == AgendaSourceType.CALENDAR)
    planner_item = next(i for i in page.items if i.source_type == AgendaSourceType.PLANNER)
    assert calendar_item.allowed_actions == ["open"]
    assert "complete" in planner_item.allowed_actions


def test_recurring_occurrences_are_consumed_once_with_canonical_identity():
    series = _event(recurrence_rule="FREQ=DAILY;COUNT=3", title="Jamaica news")
    first = _occurrence(
        series, key="20261223T120000Z",
        starts_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc),
    )
    second = _occurrence(
        series, key="20261224T120000Z",
        starts_at=datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc),
    )
    calendar = _Calendar(
        CalendarEventPage(items=[first, second], next_cursor=None, has_more=False),
    )
    service = _service(calendar_service=calendar)
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    # Exactly once each, never re-expanded from a generated occurrence id.
    assert calendar.names == ["list_owned"]
    assert [item.occurrence_id for item in page.items] == [
        "20261223T120000Z", "20261224T120000Z",
    ]
    assert {item.source_id for item in page.items} == {str(series.id)}
    assert page.items[0].source_reference["occurrence_key"] == "20261223T120000Z"
    assert page.items[0].source_reference["series_id"] == str(series.id)
    assert "cancel_occurrence" in page.items[0].allowed_actions
    assert page.sources[0].status == "ok" and page.sources[0].complete is True
    assert page.partial is False


def test_overridden_occurrence_keeps_its_authoritative_time():
    series = _event(recurrence_rule="FREQ=DAILY;COUNT=3", title="Jamaica news")
    moved = _occurrence(
        series, key="20261223T120000Z", occurrence_override=True,
        starts_at=datetime(2026, 12, 23, 15, 30, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 23, 16, 30, tzinfo=timezone.utc),
        revision=2,
    )
    service = _service(calendar_service=_Calendar(CalendarEventPage(
        items=[moved], next_cursor=None, has_more=False,
    )))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    # The projection never recomputes a time from the rule: the override owns it.
    assert page.items[0].starts_at == datetime(2026, 12, 23, 15, 30, tzinfo=timezone.utc)
    assert page.items[0].occurrence_id == "20261223T120000Z"
    assert page.items[0].revision == 2


def test_calendar_read_never_requests_cancelled_records():
    calendar = _Calendar(CalendarEventPage(items=[_event()], next_cursor=None, has_more=False))
    service = _service(calendar_service=calendar)
    asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    assert calendar.calls[0][1]["include_cancelled"] is False


def test_series_row_without_occurrence_identity_is_expanded_by_its_own_id():
    series = _event(recurrence_rule="FREQ=DAILY;COUNT=3", title="Jamaica news")
    occurrence = _occurrence(
        series, key="20261223T120000Z",
        starts_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc),
    )
    calendar = _Calendar(
        CalendarEventPage(items=[series], next_cursor=None, has_more=False),
        occurrences={series.id: CalendarEventPage(
            items=[occurrence], next_cursor=None, has_more=False,
        )},
    )
    service = _service(calendar_service=calendar)
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    assert calendar.names == ["list_owned", "list_occurrences"]
    assert calendar.calls[1][1]["series_id"] == series.id
    assert len(page.items) == 1 and page.items[0].occurrence_id == "20261223T120000Z"


def test_unexpandable_series_degrades_to_disclosed_partial_not_empty_success():
    series = _event(recurrence_rule="FREQ=DAILY;COUNT=3", title="Jamaica news")
    service = _service(
        calendar_service=_Calendar(
            CalendarEventPage(items=[series, _event(title="Standalone")], next_cursor=None, has_more=False),
            occurrences={series.id: RuntimeError("recurrence lookup failed")},
        ),
    )
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    status = page.sources[0]
    assert status.status == "ok" and status.complete is False
    assert status.error is not None
    assert page.partial is True
    # The healthy record is still projected; the failure is not hidden.
    assert [item.title for item in page.items] == ["Standalone"]


def test_calendar_pagination_collects_every_page():
    calendar = _Calendar([
        CalendarEventPage(
            items=[_event(title="First", starts_at=datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc),
                          ends_at=datetime(2026, 12, 23, 11, 0, tzinfo=timezone.utc))],
            next_cursor="cursor-1", has_more=True,
        ),
        CalendarEventPage(
            items=[_event(title="Second", starts_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
                          ends_at=datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc))],
            next_cursor=None, has_more=False,
        ),
    ])
    service = _service(calendar_service=calendar)
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    assert [item.title for item in page.items] == ["First", "Second"]
    assert calendar.calls[0][1]["cursor"] is None
    assert calendar.calls[1][1]["cursor"] == "cursor-1"
    assert page.sources[0].complete is True and page.partial is False


def test_calendar_retrieval_cap_is_disclosed_not_silent(monkeypatch):
    monkeypatch.setattr(agenda_module, "MAX_CALENDAR_PAGES", 2)
    monkeypatch.setattr(agenda_module, "MAX_CALENDAR_SOURCE_ITEMS", 4)
    page_with_more = CalendarEventPage(
        items=[_event(title="a"), _event(title="b")],
        next_cursor="cursor-x", has_more=True,
    )
    service = _service(calendar_service=_Calendar([page_with_more]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    ))
    assert page.sources[0].status == "ok"
    assert page.sources[0].complete is False
    assert page.partial is True
    assert len(page.items) == 4


def test_has_more_reports_the_page_cap_after_complete_retrieval():
    events = [_event(title=name) for name in ("one", "two", "three")]
    service = _service(calendar_service=_Calendar(CalendarEventPage(
        items=events, next_cursor=None, has_more=False,
    )))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR], limit=2,
    ))
    assert page.has_more is True
    assert len(page.items) == 2
    assert page.partial is False


def test_planner_read_is_bounded_and_discloses_overflow():
    commitments = [_commitment(title=f"Commitment {index}") for index in range(MAX_PLANNER_SOURCE_ITEMS)]
    planner = _Planner(commitments)
    service = _service(planner_service=planner)
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.PLANNER],
    ))
    assert planner.calls[0]["limit"] == MAX_PLANNER_SOURCE_ITEMS
    assert len(page.items) == MAX_PLANNER_SOURCE_ITEMS
    assert page.sources[0].complete is False
    assert page.partial is True


def test_planner_failure_yields_explicit_partial_agenda():
    service = _service(
        calendar_service=_Calendar(CalendarEventPage(
            items=[_event()], next_cursor=None, has_more=False,
        )),
        planner_service=_Planner([], error=RuntimeError("planner unavailable")),
        definition_service=_Definitions([_cron_record()]),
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

    service = _service(
        calendar_service=_Denied(),
        planner_service=_Planner([_commitment()]),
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
    service = _service(planner_service=_Planner([outside]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York",
    ))
    assert page.items == []


def test_cron_projection_starts_at_genuine_occurrence_not_window_boundary():
    # next_run_at is days before the window; the window boundary is not a
    # scheduled instant and must never be presented as one.
    record = _cron_record(next_run_at=datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))
    service = _service(definition_service=_Definitions([record]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    starts = [item.starts_at for item in page.items]
    assert starts[0] == datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    assert WINDOW_START not in starts
    assert starts == [
        datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
    ]


def test_cron_projection_ignores_next_run_beyond_the_window():
    record = _cron_record(next_run_at=datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc))
    service = _service(definition_service=_Definitions([record]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    assert page.items == []
    assert page.sources[0].complete is True


def test_schedule_change_moves_projection_without_creating_calendar_records():
    record = _cron_record()
    definitions = _Definitions([record])
    service = _service(definition_service=definitions)
    first = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    assert [i.starts_at for i in first.items][:1] == [
        datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    ]
    # 08:00 in America/New_York is the genuine occurrence on the same grid.
    record["schedule"] = "0 8 * * *"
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


def test_off_grid_next_run_is_snapped_forward_not_emitted():
    # next_run_at that is not a cron grid instant cannot become an occurrence.
    record = _cron_record(next_run_at=datetime(2026, 12, 23, 12, 30, tzinfo=timezone.utc))
    service = _service(definition_service=_Definitions([record]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    starts = [item.starts_at for item in page.items]
    assert datetime(2026, 12, 23, 12, 30, tzinfo=timezone.utc) not in starts
    assert starts[0] == datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def test_unresolvable_schedule_is_disclosed_not_silently_empty():
    record = _cron_record(schedule="*/5 * * * *", timezone_id="America/New_York")
    service = _service(definition_service=_Definitions([record]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="America/New_York", sources=[AgendaSourceType.SCHEDULER],
    ))
    assert page.items == []
    assert page.sources[0].status == "ok"
    assert page.sources[0].complete is False
    assert page.partial is True


def test_scheduler_occurrence_cap_is_disclosed():
    record = _cron_record(schedule="* * * * *", timezone_id="UTC")
    service = _service(definition_service=_Definitions([record]))
    page = asyncio.run(service.agenda(
        user=_user(), window_start=WINDOW_START, window_end=WINDOW_END,
        timezone="UTC", sources=[AgendaSourceType.SCHEDULER],
    ))
    assert len(page.items) == MAX_CRON_OCCURRENCES_PER_SCHEDULE
    assert page.sources[0].complete is False


def test_forbidden_window_and_unknown_source_fail_closed():
    service = _service()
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
