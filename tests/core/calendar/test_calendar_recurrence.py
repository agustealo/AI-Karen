"""CAL-04 recurrence helpers: validation, expansion, identity and splits."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from ai_karen_engine.core.calendar.recurrence import (
    ExpansionLimitError,
    RecurrenceError,
    expand_series,
    occurrence_key,
    rule_count,
    series_occurrence_index,
    split_rules,
    validate_rule,
)

NY = ZoneInfo("America/New_York")


def _ny(year, month, day, hour=9, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=NY)


def test_timed_rule_requires_utc_until():
    with pytest.raises(RecurrenceError):
        validate_rule(
            "FREQ=WEEKLY;UNTIL=20270301T090000", starts_at=_ny(2027, 1, 4),
            start_date=None, timezone_name="America/New_York",
        )
    validate_rule(
        "FREQ=WEEKLY;UNTIL=20270301T140000Z", starts_at=_ny(2027, 1, 4),
        start_date=None, timezone_name="America/New_York",
    )


def test_all_day_until_must_be_a_date():
    with pytest.raises(RecurrenceError):
        validate_rule(
            "FREQ=DAILY;UNTIL=20270301T000000Z", starts_at=None,
            start_date=date(2027, 1, 1), timezone_name="UTC",
        )
    validate_rule(
        "FREQ=DAILY;UNTIL=20270301", starts_at=None,
        start_date=date(2027, 1, 1), timezone_name="UTC",
    )


def test_rule_rejects_embedded_dtstart_and_out_of_bound_count():
    with pytest.raises(RecurrenceError):
        validate_rule("DTSTART:20270101T090000Z\nFREQ=DAILY",
                      starts_at=_ny(2027, 1, 1), start_date=None,
                      timezone_name="America/New_York")
    with pytest.raises(RecurrenceError):
        validate_rule("FREQ=DAILY;COUNT=9000", starts_at=_ny(2027, 1, 1),
                      start_date=None, timezone_name="America/New_York")


def test_weekly_local_time_survives_the_november_dst_change():
    occurrences = expand_series(
        series_id=__import__("uuid").uuid4(),
        rule="FREQ=WEEKLY;BYDAY=SU;COUNT=4",
        starts_at=_ny(2026, 10, 25), ends_at=_ny(2026, 10, 25, 10),
        start_date=None, end_date=None, timezone_name="America/New_York",
        window_start=datetime(2026, 10, 20, tzinfo=timezone.utc),
        window_end=datetime(2026, 11, 20, tzinfo=timezone.utc),
        viewer_timezone="America/New_York",
    )
    assert [item["starts_at"].isoformat() for item in occurrences] == [
        "2026-10-25T13:00:00+00:00",
        "2026-11-01T14:00:00+00:00",
        "2026-11-08T14:00:00+00:00",
        "2026-11-15T14:00:00+00:00",
    ]
    assert occurrences[1]["ends_at"].isoformat() == "2026-11-01T15:00:00+00:00"
    assert occurrences[1]["occurrence_key"] == "20261101T140000Z"


def test_daily_all_day_series_uses_civil_keys():
    occurrences = expand_series(
        series_id=__import__("uuid").uuid4(),
        rule="FREQ=DAILY;COUNT=3",
        starts_at=None, ends_at=None, start_date=date(2027, 3, 1),
        end_date=date(2027, 3, 2), timezone_name="UTC",
        window_start=datetime(2027, 2, 28, 8, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 10, 8, tzinfo=timezone.utc),
        viewer_timezone="Pacific/Kiritimati",
    )
    assert [item["occurrence_key"] for item in occurrences] == [
        "2027-03-01", "2027-03-02", "2027-03-03",
    ]


def test_window_overlap_includes_occurrence_starting_before_the_window():
    occurrences = expand_series(
        series_id=__import__("uuid").uuid4(),
        rule="FREQ=DAILY;COUNT=3",
        starts_at=_ny(2027, 1, 1, 23), ends_at=_ny(2027, 1, 2, 1),
        start_date=None, end_date=None, timezone_name="America/New_York",
        window_start=datetime(2027, 1, 2, 4, tzinfo=timezone.utc),
        window_end=datetime(2027, 1, 2, 8, tzinfo=timezone.utc),
        viewer_timezone="America/New_York",
    )
    assert [item["occurrence_key"] for item in occurrences] == ["20270102T040000Z"]


def test_expansion_is_bounded_not_silently_truncated():
    with pytest.raises(ExpansionLimitError):
        expand_series(
            series_id=__import__("uuid").uuid4(),
            rule="FREQ=DAILY;COUNT=900",
            starts_at=_ny(2027, 1, 1, 0), ends_at=_ny(2027, 1, 1, 1),
            start_date=None, end_date=None, timezone_name="America/New_York",
            window_start=datetime(2027, 1, 1, tzinfo=timezone.utc),
            window_end=datetime(2027, 4, 1, tzinfo=timezone.utc),
            viewer_timezone="America/New_York",
            cap=10,
        )


def test_all_day_expansion_enforces_the_cap_during_iteration():
    with pytest.raises(ExpansionLimitError):
        expand_series(
            series_id=__import__("uuid").uuid4(),
            rule="FREQ=DAILY",
            starts_at=None, ends_at=None, start_date=date(2027, 1, 1),
            end_date=date(2027, 1, 2), timezone_name="UTC",
            window_start=datetime(2027, 1, 1, tzinfo=timezone.utc),
            window_end=datetime(2027, 2, 1, tzinfo=timezone.utc),
            viewer_timezone="UTC",
            cap=5,
        )


def test_unsupported_frequency_and_nonpositive_values_are_rejected():
    with pytest.raises(RecurrenceError):
        validate_rule(
            "FREQ=HOURLY", starts_at=_ny(2027, 1, 1), start_date=None,
            timezone_name="America/New_York",
        )
    with pytest.raises(RecurrenceError):
        validate_rule(
            "FREQ=DAILY;INTERVAL=0", starts_at=_ny(2027, 1, 1), start_date=None,
            timezone_name="America/New_York",
        )


def test_lowercase_rules_cannot_bypass_count_validation():
    from ai_karen_engine.core.calendar.recurrence import normalize_rule

    assert normalize_rule(" freq=weekly; byday=mo ") == "FREQ=WEEKLY;BYDAY=MO"
    validate_rule(
        "freq=daily;count=3", starts_at=_ny(2027, 1, 1), start_date=None,
        timezone_name="America/New_York",
    )
    with pytest.raises(RecurrenceError):
        validate_rule(
            "freq=daily;count=9000", starts_at=_ny(2027, 1, 1), start_date=None,
            timezone_name="America/New_York",
        )
    original, continuation = split_rules(
        "freq=weekly;byday=mo;count=6",
        occurrence_start=_ny(2027, 1, 18), occurrence_index=2, all_day=False,
    )
    assert original == "FREQ=WEEKLY;BYDAY=MO;COUNT=2"
    assert continuation == "FREQ=WEEKLY;BYDAY=MO;COUNT=4"


def test_long_timed_occurrences_overlapping_the_window_are_all_returned():
    occurrences = expand_series(
        series_id=__import__("uuid").uuid4(),
        rule="FREQ=DAILY;COUNT=5",
        starts_at=_ny(2027, 1, 1, 0), ends_at=_ny(2027, 1, 4, 0),
        start_date=None, end_date=None, timezone_name="America/New_York",
        window_start=datetime(2027, 1, 3, 12, tzinfo=timezone.utc),
        window_end=datetime(2027, 1, 3, 18, tzinfo=timezone.utc),
        viewer_timezone="America/New_York",
    )
    assert [item["occurrence_key"] for item in occurrences] == [
        "20270101T050000Z", "20270102T050000Z", "20270103T050000Z",
    ]


def test_all_day_occurrence_index_terminates_at_the_cap():
    import time as _time

    started = _time.monotonic()
    with pytest.raises(RecurrenceError):
        series_occurrence_index(
            "FREQ=DAILY", starts_at=None, start_date=date(2027, 1, 1),
            timezone_name="UTC", key="2027-01-09", cap=5,
        )
    assert _time.monotonic() - started < 2.0


def test_nonexistent_and_ambiguous_local_times_are_deterministic():
    spring = expand_series(
        series_id=__import__("uuid").uuid4(),
        rule="FREQ=WEEKLY;COUNT=2",
        starts_at=_ny(2027, 3, 7, 2, 30), ends_at=_ny(2027, 3, 7, 3, 30),
        start_date=None, end_date=None, timezone_name="America/New_York",
        window_start=datetime(2027, 3, 1, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 20, tzinfo=timezone.utc),
        viewer_timezone="America/New_York",
    )
    assert [item["starts_at"].isoformat() for item in spring] == [
        "2027-03-07T07:30:00+00:00", "2027-03-14T07:30:00+00:00",
    ]
    fall = expand_series(
        series_id=__import__("uuid").uuid4(),
        rule="FREQ=WEEKLY;COUNT=2",
        starts_at=_ny(2026, 10, 25, 1, 30), ends_at=_ny(2026, 10, 25, 2, 30),
        start_date=None, end_date=None, timezone_name="America/New_York",
        window_start=datetime(2026, 10, 20, tzinfo=timezone.utc),
        window_end=datetime(2026, 11, 10, tzinfo=timezone.utc),
        viewer_timezone="America/New_York",
    )
    assert [item["starts_at"].isoformat() for item in fall] == [
        "2026-10-25T05:30:00+00:00", "2026-11-01T05:30:00+00:00",
    ]
    assert len({item["occurrence_key"] for item in fall}) == 2


def test_split_count_and_until_rules():
    original, continuation = split_rules(
        "FREQ=WEEKLY;BYDAY=MO;COUNT=6",
        occurrence_start=_ny(2027, 1, 18), occurrence_index=2, all_day=False,
    )
    assert original == "FREQ=WEEKLY;BYDAY=MO;COUNT=2"
    assert continuation == "FREQ=WEEKLY;BYDAY=MO;COUNT=4"

    original, continuation = split_rules(
        "FREQ=DAILY", occurrence_start=date(2027, 3, 5),
        occurrence_index=1, all_day=True,
    )
    assert original == "FREQ=DAILY;UNTIL=20270304"
    assert continuation == "FREQ=DAILY"


def test_occurrence_identity_and_index():
    key = occurrence_key(_ny(2026, 11, 1), all_day=False)
    assert key == "20261101T140000Z"
    assert occurrence_key(date(2027, 3, 1), all_day=True) == "2027-03-01"
    index = series_occurrence_index(
        "FREQ=WEEKLY;BYDAY=SU;COUNT=4",
        starts_at=_ny(2026, 10, 25), start_date=None,
        timezone_name="America/New_York", key=key,
    )
    assert index == 1
    assert rule_count("FREQ=WEEKLY;COUNT=4") == 4
