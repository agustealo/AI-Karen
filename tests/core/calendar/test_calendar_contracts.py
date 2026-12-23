"""CAL-02 contract tests: timestamps, all-day events, patches, receipts."""

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ai_karen_engine.core.calendar.contracts import (
    CalendarEvent,
    CalendarEventCancel,
    CalendarEventCreate,
    CalendarEventUpdate,
    PersistedCalendarEventReceipt,
    apply_event_patch,
)

NOW = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)


def _event(**overrides):
    values = dict(
        id=uuid4(), tenant_id=uuid4(), owner_id=uuid4(),
        title="Standup", timezone="UTC",
        starts_at=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 10, 30, tzinfo=timezone.utc),
        revision=1, created_at=NOW, updated_at=NOW,
    )
    values.update(overrides)
    return CalendarEvent(**values)


def test_timed_and_all_day_creates_are_valid():
    timed = CalendarEventCreate(
        idempotency_key=uuid4(), title="Call", timezone="America/New_York",
        starts_at=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc),
    )
    all_day = CalendarEventCreate(
        idempotency_key=uuid4(), title="Birthday", timezone="Europe/Paris",
        start_date=date(2027, 3, 14), end_date=date(2027, 3, 15),
    )
    assert timed.starts_at is not None and timed.start_date is None
    assert all_day.start_date is not None and all_day.starts_at is None


@pytest.mark.parametrize("overrides", [
    # both representations
    dict(
        starts_at=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc),
        start_date=date(2026, 12, 24), end_date=date(2026, 12, 25),
    ),
    # neither representation
    dict(),
    # partial timed
    dict(ends_at=None),
    # partial all-day
    dict(
        starts_at=None, ends_at=None,
        start_date=date(2026, 12, 24), end_date=None,
    ),
    # inverted timed range
    dict(
        starts_at=datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
    ),
    # exclusive end_date must follow start_date
    dict(
        starts_at=None, ends_at=None,
        start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    ),
    # naive datetime
    dict(
        starts_at=datetime(2026, 12, 24, 10, 0),
        ends_at=datetime(2026, 12, 24, 11, 0),
    ),
    # unknown zone
    dict(timezone="Mars/Olympus_Mons"),
])
def test_invalid_temporal_combinations_are_rejected(overrides):
    payload = dict(idempotency_key=uuid4(), title="Test", timezone="UTC")
    payload.update(overrides)
    with pytest.raises(ValidationError):
        CalendarEventCreate(**payload)


def test_all_day_end_date_is_exclusive_and_does_not_shift():
    vacation = _event(
        starts_at=None, ends_at=None,
        start_date=date(2027, 7, 1), end_date=date(2027, 7, 8),
        timezone="America/Los_Angeles",
    )
    assert (vacation.end_date - vacation.start_date).days == 7
    # Dates are timezone-independent values: re-viewing in another zone keeps them.
    as_tokyo = vacation.model_copy(update={"timezone": "Asia/Tokyo"})
    assert as_tokyo.start_date == date(2027, 7, 1)
    assert as_tokyo.end_date == date(2027, 7, 8)


def test_patch_omitted_fields_are_unchanged_and_nulls_clear():
    current = _event(description="bring notes", location="Room 3")
    patched = apply_event_patch(current, {"description": None}, now=NOW + timedelta(minutes=5))
    assert patched.description == ""
    assert patched.location == "Room 3"
    assert patched.title == "Standup"
    assert patched.revision == 2


def test_patch_cannot_clear_non_nullable_fields():
    current = _event()
    with pytest.raises(ValueError):
        apply_event_patch(current, {"title": None}, now=NOW)
    with pytest.raises(ValueError):
        apply_event_patch(current, {"timezone": None}, now=NOW)


def test_patch_representation_switch_requires_clearing_the_old_pair():
    current = _event()
    with pytest.raises(ValueError):
        apply_event_patch(
            current,
            {"start_date": date(2026, 12, 24), "end_date": date(2026, 12, 25)},
            now=NOW,
        )
    switched = apply_event_patch(
        current,
        {
            "start_date": date(2026, 12, 24), "end_date": date(2026, 12, 25),
            "starts_at": None, "ends_at": None,
        },
        now=NOW,
    )
    assert switched.starts_at is None and switched.end_date == date(2026, 12, 25)


def test_patch_without_effective_change_is_rejected():
    current = _event()
    with pytest.raises(ValueError):
        apply_event_patch(current, {"title": "Standup"}, now=NOW)


@pytest.mark.parametrize("title", [" ", "   ", "\t\n"])
def test_space_only_titles_are_rejected(title):
    with pytest.raises(ValidationError):
        CalendarEventCreate(
            idempotency_key=uuid4(), title=title, timezone="UTC",
            start_date=date(2027, 1, 1), end_date=date(2027, 1, 2),
        )
    with pytest.raises(ValidationError):
        CalendarEventUpdate(
            idempotency_key=uuid4(), expected_revision=1, title=title,
        )


def test_cancel_and_receipt_contracts_validate_identity_and_time():
    cancel = CalendarEventCancel(idempotency_key=uuid4(), expected_revision=2)
    assert cancel.expected_revision == 2
    with pytest.raises(ValidationError):
        PersistedCalendarEventReceipt(
            event_id=uuid4(), tenant_id=uuid4(), revision=1,
            idempotency_key=uuid4(),
            persisted_at=datetime(2026, 12, 23, 10, 0), correlation_id="c",
        )
    with pytest.raises(ValidationError):
        CalendarEventUpdate(idempotency_key=uuid4(), expected_revision=0)
