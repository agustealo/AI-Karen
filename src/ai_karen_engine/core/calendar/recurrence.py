"""RFC 5545 recurrence helpers for the personal calendar authority.

Expansion and rule parsing are delegated to python-dateutil; nothing here is a
custom recurrence engine. All occurrence membership is bound to the caller's
window and a hard cap so a response never silently truncates.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

MAX_RULE_COUNT = 5_000
MAX_OCCURRENCES_PER_SERIES = 500

_COUNT_RE = re.compile(r"(?:^|;)COUNT=(\d+)(?:;|$)")
_UNTIL_RE = re.compile(r"(?:^|;)UNTIL=([^;]+)")


class RecurrenceError(ValueError):
    """The recurrence rule is malformed or cannot be safely expanded."""


class ExpansionLimitError(RecurrenceError):
    """A series needs more occurrences than the bounded response allows."""


def _timed_anchor(starts_at: datetime, timezone_name: str) -> datetime:
    if starts_at.tzinfo is None or starts_at.utcoffset() is None:
        raise RecurrenceError("Recurring starts_at must be timezone-aware")
    return starts_at.astimezone(ZoneInfo(timezone_name))


def _validate_until(rule: str, *, all_day: bool) -> None:
    match = _UNTIL_RE.search(rule)
    if not match:
        return
    value = match.group(1)
    if all_day:
        if not re.fullmatch(r"\d{8}", value):
            raise RecurrenceError("All-day UNTIL must be a date (YYYYMMDD)")
    elif not value.endswith("Z"):
        raise RecurrenceError("Timed recurrence UNTIL must be UTC (ending Z)")


def validate_rule(
    rule: str | None, *, starts_at: datetime | None, start_date: date | None,
    timezone_name: str,
) -> None:
    if rule is None:
        return
    if not rule.strip():
        raise RecurrenceError("Recurrence rule must not be empty")
    upper = rule.upper()
    if "DTSTART" in upper:
        raise RecurrenceError("Server anchors DTSTART; supply RRULE parts only")
    if "FREQ=" not in upper:
        raise RecurrenceError("Recurrence rule requires FREQ")
    count_match = _COUNT_RE.search(rule)
    if count_match and int(count_match.group(1)) > MAX_RULE_COUNT:
        raise RecurrenceError("Recurrence COUNT exceeds the supported bound")
    all_day = starts_at is None
    if all_day:
        if start_date is None:
            raise RecurrenceError("All-day recurrence requires start_date")
        _validate_until(rule, all_day=True)
        anchor: datetime | date = start_date
        probe_start = datetime.combine(start_date, time.min)
    else:
        if starts_at is None:
            raise RecurrenceError("Timed recurrence requires starts_at")
        anchor = _timed_anchor(starts_at, timezone_name)
        _validate_until(rule, all_day=False)
        probe_start = anchor
    try:
        parsed = rrulestr(f"RRULE:{rule}", dtstart=anchor)
        parsed.after(probe_start - timedelta(seconds=1))
    except (ValueError, OverflowError) as exc:
        raise RecurrenceError("Invalid RFC 5545 recurrence rule") from exc


def occurrence_key(start: datetime | date, *, all_day: bool) -> str:
    if all_day:
        if not isinstance(start, date):
            raise RecurrenceError("All-day occurrence must be a date")
        return start.strftime("%Y-%m-%d")
    if not isinstance(start, datetime):
        raise RecurrenceError("Timed occurrence must be a datetime")
    return start.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def occurrence_id(series_id: uuid.UUID, key: str) -> uuid.UUID:
    return uuid.uuid5(series_id, key)


def _civil_dates(window_start: datetime, window_end: datetime, viewer_timezone: str):
    local_start = window_start.astimezone(ZoneInfo(viewer_timezone))
    local_end = window_end.astimezone(ZoneInfo(viewer_timezone))
    from_date = local_start.date()
    to_date = local_end.date()
    if local_end.time() > time.min:
        to_date += timedelta(days=1)
    return from_date, to_date


def expand_series(
    *,
    series_id: uuid.UUID,
    rule: str,
    starts_at: datetime | None,
    ends_at: datetime | None,
    start_date: date | None,
    end_date: date | None,
    timezone_name: str,
    window_start: datetime,
    window_end: datetime,
    viewer_timezone: str,
    include_cancelled: bool = False,
    cap: int = MAX_OCCURRENCES_PER_SERIES,
) -> list[dict]:
    """Return bounded occurrence intervals overlapping the window."""
    all_day = starts_at is None
    occurrences: list[dict] = []
    if all_day:
        if start_date is None or end_date is None:
            raise RecurrenceError("All-day series requires start_date/end_date")
        from_date, to_date = _civil_dates(window_start, window_end, viewer_timezone)
        duration_days = (end_date - start_date).days
        anchor = datetime.combine(start_date, time.min)
        parsed = rrulestr(f"RRULE:{rule}", dtstart=anchor)
        stays = parsed.between(
            datetime.combine(from_date - timedelta(days=max(duration_days, 1) + 1), time.min),
            datetime.combine(to_date, time.min),
            inc=True,
        )
        for value in stays:
            occ_start = value.date()
            occ_end = occ_start + timedelta(days=duration_days)
            if occ_start < to_date and occ_end > from_date:
                occurrences.append({
                    "occurrence_key": occurrence_key(occ_start, all_day=True),
                    "start_date": occ_start,
                    "end_date": occ_end,
                })
            if len(occurrences) > cap:
                raise ExpansionLimitError(
                    "Series exceeds the bounded occurrence expansion; narrow the window"
                )
        return occurrences

    if starts_at is None or ends_at is None:
        raise RecurrenceError("Timed series requires starts_at/ends_at")
    anchor = _timed_anchor(starts_at, timezone_name)
    duration = ends_at - starts_at
    parsed = rrulestr(f"RRULE:{rule}", dtstart=anchor)
    candidates: list[datetime] = []
    previous = parsed.before(window_start, inc=True)
    if previous is not None:
        candidates.append(previous)
    for value in parsed.xafter(window_start, count=cap + 2, inc=True):
        if value >= window_end:
            break
        if previous is not None and value == previous:
            continue
        candidates.append(value)
    for value in candidates:
        occ_start = value
        occ_end = occ_start + duration
        if occ_start < window_end and occ_end > window_start:
            occurrences.append({
                "occurrence_key": occurrence_key(occ_start, all_day=False),
                "starts_at": occ_start.astimezone(dt_timezone.utc),
                "ends_at": occ_end.astimezone(dt_timezone.utc),
            })
        if len(occurrences) > cap:
            raise ExpansionLimitError(
                "Series exceeds the bounded occurrence expansion; narrow the window"
            )
    return occurrences


def series_occurrence_index(rule: str, *, starts_at: datetime | None,
                            start_date: date | None, timezone_name: str,
                            key: str, cap: int = MAX_RULE_COUNT) -> int:
    """Zero-based index of the occurrence key inside the series."""
    all_day = starts_at is None
    anchor = start_date if all_day else _timed_anchor(starts_at, timezone_name)  # type: ignore[arg-type]
    if all_day:
        parsed = rrulestr(f"RRULE:{rule}", dtstart=datetime.combine(anchor, time.min))
        iterator = ((value.date(), index) for index, value in enumerate(parsed) if index < cap)
        for value, index in iterator:
            if occurrence_key(value, all_day=True) == key:
                return index
    else:
        parsed = rrulestr(f"RRULE:{rule}", dtstart=anchor)
        for index, value in enumerate(parsed):
            if index >= cap:
                break
            if occurrence_key(value, all_day=False) == key:
                return index
    raise RecurrenceError("Occurrence key does not belong to this series")


def split_rules(
    rule: str, *, occurrence_start: datetime | date, occurrence_index: int,
    all_day: bool,
) -> tuple[str, str]:
    """Return (truncated original rule, continuation rule) for this-and-following."""
    if occurrence_index <= 0:
        raise RecurrenceError("Split requires an occurrence after the first")
    count_match = _COUNT_RE.search(rule)
    if count_match:
        total = int(count_match.group(1))
        if occurrence_index >= total:
            raise RecurrenceError("Split occurrence is outside the series")
        original = _COUNT_RE.sub(f";COUNT={occurrence_index}", rule, count=1).lstrip(";")
        continuation = _COUNT_RE.sub(f";COUNT={total - occurrence_index}", rule, count=1).lstrip(";")
        return original, continuation
    if all_day:
        until_value = (occurrence_start - timedelta(days=1)).strftime("%Y%m%d")
    else:
        assert isinstance(occurrence_start, datetime)
        cut = occurrence_start.astimezone(dt_timezone.utc) - timedelta(seconds=1)
        until_value = cut.strftime("%Y%m%dT%H%M%SZ")
    if _UNTIL_RE.search(rule):
        original = _UNTIL_RE.sub(f";UNTIL={until_value}", rule, count=1).lstrip(";")
    else:
        original = f"{rule.rstrip(';')};UNTIL={until_value}"
    return original, rule


def rule_count(rule: str | None) -> int | None:
    if not rule:
        return None
    match = _COUNT_RE.search(rule)
    return int(match.group(1)) if match else None
