"""Reminder selection contract: identity, dedup, cancellation, no delivery."""

from datetime import datetime, timezone

import pytest

from ai_karen_engine.core.calendar.agenda import (
    AgendaItem, AgendaPage, AgendaSourceStatus, AgendaSourceType, AgendaTemporalKind,
)
from ai_karen_engine.core.calendar.reminders import (
    ReminderKind, reminder_identity, select_reminders,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def _item(**overrides):
    values = dict(
        source_type=AgendaSourceType.CALENDAR,
        source_id="event-1",
        occurrence_id="2026-12-24T15:00:00Z",
        title="Engineering review",
        temporal_kind=AgendaTemporalKind.TIMED,
        starts_at=datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc),
        timezone="America/New_York",
        status="scheduled",
        allowed_actions=["open"],
        revision=1,
    )
    values.update(overrides)
    return AgendaItem(**values)


def _page(items):
    return AgendaPage(
        window_start=NOW, window_end=LATER, timezone="America/New_York",
        items=list(items), sources=[], partial=False,
    )


def test_identity_is_stable_and_distinguishes_source_and_occurrence():
    item = _item()
    assert reminder_identity(item) == reminder_identity(item)
    assert reminder_identity(item).startswith("calendar:event-1:")
    other = _item(occurrence_id="2026-12-25T15:00:00Z")
    assert reminder_identity(item) != reminder_identity(other)
    scheduler = _item(source_type=AgendaSourceType.SCHEDULER, source_id="cron-1")
    assert reminder_identity(scheduler).startswith("scheduler:cron-1:")


def test_duplicate_occurrences_are_selected_once():
    candidates = select_reminders(_page([_item(), _item()]), window_end=LATER)
    assert len(candidates) == 1
    assert candidates[0].kind == ReminderKind.EVENT
    assert candidates[0].reminder_id == candidates[0].cancellation_key


def test_cancelled_and_completed_items_are_not_selected():
    completed = _item(
        source_type=AgendaSourceType.PLANNER, source_id="commitment-1",
        title="Submit report", temporal_kind=AgendaTemporalKind.DEADLINE,
        status="completed",
    )
    cancelled_identity = reminder_identity(_item())
    candidates = select_reminders(
        _page([_item(), completed]), window_end=LATER,
        cancelled_ids=[cancelled_identity],
    )
    assert candidates == []


def test_history_is_never_a_future_reminder_and_window_is_bounded():
    past_run = _item(
        source_type=AgendaSourceType.EXECUTION, source_id="job-1",
        title="Yesterday run", temporal_kind=AgendaTemporalKind.EXECUTION,
        starts_at=datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc),
    )
    far_future = _item(
        occurrence_id="2027-01-10T15:00:00Z",
        starts_at=datetime(2027, 1, 10, 15, 0, tzinfo=timezone.utc),
    )
    candidates = select_reminders(_page([past_run, far_future]), window_end=LATER)
    assert candidates == []


def test_selection_is_ordered_and_limited():
    first = _item(occurrence_id="a", starts_at=datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc))
    second = _item(occurrence_id="b", starts_at=datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc))
    candidates = select_reminders(_page([second, first]), window_end=LATER, limit=1)
    assert len(candidates) == 1
    assert candidates[0].due_at == first.starts_at


def test_invalid_bounds_fail_closed():
    with pytest.raises(ValueError):
        select_reminders(_page([_item()]), window_end=datetime(2026, 12, 24, 12, 0))
    with pytest.raises(ValueError):
        select_reminders(_page([_item()]), window_end=LATER, limit=0)
