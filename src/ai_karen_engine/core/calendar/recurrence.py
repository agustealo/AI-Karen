"""RFC 5545 recurrence helpers for the personal calendar authority.

Expansion and rule parsing are delegated to python-dateutil; nothing here is a
custom recurrence engine. Rules are canonicalized once before persistence so
case differences cannot bypass COUNT/UNTIL validation. Expansion is bounded
during iteration and includes occurrences that started before the requested
window but still overlap it.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

MAX_RULE_COUNT = 5_000
MAX_OCCURRENCES_PER_SERIES = 500
SUPPORTED_FREQUENCIES = frozenset({"DAILY", "WEEKLY", "MONTHLY", "YEARLY"})

_COUNT_RE = re.compile(r"(?:^|;)COUNT=(\d+)(?:;|$)")
_UNTIL_RE = re.compile(r"(?:^|;)UNTIL=([^;]+)")
_FREQ_RE = re.compile(r"(?:^|;)FREQ=([A-Z]+)(?:;|$)")
_INTERVAL_RE = re.compile(r"(?:^|;)INTERVAL=(\d+)(?:;|$)")


class RecurrenceError(ValueError):
    """The recurrence rule is malformed or cannot be safely expanded."""


class ExpansionLimitError(RecurrenceError):
    """A series needs more occurrences than the bounded response allows."""


def normalize_rule(rule: str | None) -> str | None:
    """Canonical RRULE text: uppercase, de-prefixed, whitespace-squeezed."""
    if rule is None:
        return None
    normalized = " ".join(str(rule).split())
    if normalized.upper().startswith("RRULE:"):
        normalized = normalized[6:]
    normalized = normalized.rstrip(";")
    if not normalized:
        raise RecurrenceError("Recurrence rule must not be empty")
    if "DTSTART" in normalized.upper():
        raise RecurrenceError("Server supplies DTSTART; RRULE parts only")
    parts: list[str] = []
    for raw in normalized.split(";"):
        part = raw.strip()
        if not part:
            continue
        if "=" not in part:
            raise RecurrenceError("Malformed recurrence rule part")
        key, value = part.split("=", 1)
        key, value = key.strip().upper(), value.strip().upper()
        if not key or not value:
            raise RecurrenceError("Malformed recurrence rule part")
        parts.append(f"{key}={value}")
    if not any(part.startswith("FREQ=") for part in parts):
        raise RecurrenceError("Recurrence rule requires FREQ")
    return ";".join(parts)


def _timed_anchor(starts_at: datetime, timezone_name: str):
    if starts_at.tzinfo is None or starts_at.utcoffset() is None:
        raise RecurrenceError("Recurring starts_at must be timezone-aware")
    return starts_at.astimezone(ZoneInfo(timezone_name))


def _validate_parts(rule: str) -> None:
    freq = _FREQ_RE.search(rule)
    if not freq:
        raise RecurrenceError("Recurrence rule requires FREQ")
    if freq.group(1) not in SUPPORTED_FREQUENCIES:
        raise RecurrenceError(
            "Unsupported recurrence frequency; DAILY, WEEKLY, MONTHLY or YEARLY required"
        )
    count = _COUNT_RE.search(rule)
    if count is not None:
        value = int(count.group(1))
        if value < 1:
            raise RecurrenceError("Recurrence COUNT must be positive")
        if value > MAX_RULE_COUNT:
            raise RecurrenceError("Recurrence COUNT exceeds the supported bound")
    interval = _INTERVAL_RE.search(rule)
    if interval is not None and int(interval.group(1)) < 1:
        raise RecurrenceError("Recurrence INTERVAL must be positive")


def _validate_until(rule: str, *, all_day: bool) -> None:
    match = _UNTIL_RE.search(rule)
    if not match:
        return
    value = match.group(1)
    if all_day:
        if not re.fullmatch(r"\d{8}", value):
            raise RecurrenceError("All-day UNTIL must be a date (YYYYMMDD)")
        try:
            datetime.strptime(value, "%Y%m%d")
        except ValueError as exc:
            raise RecurrenceError("All-day UNTIL is not a valid date") from exc
    else:
        if not re.fullmatch(r"\d{8}T\d{6}Z", value):
            raise RecurrenceError("Timed recurrence UNTIL must be UTC (ending Z)")
        try:
            datetime.strptime(value, "%Y%m%dT%H%M%SZ")
        except ValueError as exc:
            raise RecurrenceError("Timed recurrence UNTIL is not a valid instant") from exc


def validate_rule(
    rule: str | None, *, starts_at: datetime | None, start_date: date | None,
    timezone_name: str,
) -> None:
    if rule is None:
        return
    normalized = normalize_rule(rule)
    assert normalized is not None
    _validate_parts(normalized)
    if starts_at is None:
        if start_date is None:
            raise RecurrenceError("All-day recurrence requires start_date")
        _validate_until(normalized, all_day=True)
        anchor: datetime | date = start_date
        probe_start = datetime.combine(start_date, time.min)
    else:
        anchor = _timed_anchor(starts_at, timezone_name)
        _validate_until(normalized, all_day=False)
        probe_start = anchor
    try:
        parsed = rrulestr(f"RRULE:{normalized}", dtstart=anchor)
        first = next(parsed.xafter(probe_start - timedelta(seconds=1), count=1, inc=True))
        if first is None:
            raise RecurrenceError("Recurrence rule produces no occurrence")
    except StopIteration as exc:
        raise RecurrenceError("Recurrence rule produces no occurrence") from exc
    except (ValueError, OverflowError) as exc:
        raise RecurrenceError("Invalid RFC 5545 recurrence rule") from exc


def occurrence_key(start: datetime | date, *, all_day: bool) -> str:
    if all_day:
        if not isinstance(start, date) or isinstance(start, datetime):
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
    normalized = normalize_rule(rule)
    assert normalized is not None
    _validate_parts(normalized)
    occurrences: list[dict] = []
    all_day = starts_at is None
    if all_day:
        if start_date is None or end_date is None:
            raise RecurrenceError("All-day series requires start_date/end_date")
        from_date, to_date = _civil_dates(window_start, window_end, viewer_timezone)
        duration_days = (end_date - start_date).days
        parsed = rrulestr(
            f"RRULE:{normalized}", dtstart=datetime.combine(start_date, time.min),
        )
        lower_day = from_date - timedelta(days=max(duration_days, 1))
        for value in parsed.xafter(datetime.combine(lower_day, time.min),
                                   count=cap + 2, inc=True):
            occ_start = value.date()
            if occ_start >= to_date:
                break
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
    parsed = rrulestr(f"RRULE:{normalized}", dtstart=anchor)
    lower = window_start - duration
    for value in parsed.xafter(lower, count=cap + 2, inc=True):
        if value >= window_end:
            break
        occ_end = value + duration
        if value < window_end and occ_end > window_start:
            occurrences.append({
                "occurrence_key": occurrence_key(value, all_day=False),
                "starts_at": value.astimezone(dt_timezone.utc),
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
    """Zero-based index of the occurrence key inside the series (bounded)."""
    normalized = normalize_rule(rule)
    assert normalized is not None
    all_day = starts_at is None
    if all_day:
        if start_date is None:
            raise RecurrenceError("All-day series requires start_date")
        parsed = rrulestr(
            f"RRULE:{normalized}", dtstart=datetime.combine(start_date, time.min),
        )
        for index, value in enumerate(parsed):
            if index >= cap:
                break
            if occurrence_key(value.date(), all_day=True) == key:
                return index
    else:
        if starts_at is None:
            raise RecurrenceError("Timed series requires starts_at")
        anchor = _timed_anchor(starts_at, timezone_name)
        parsed = rrulestr(f"RRULE:{normalized}", dtstart=anchor)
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
    normalized = normalize_rule(rule)
    assert normalized is not None
    if occurrence_index <= 0:
        raise RecurrenceError("Split requires an occurrence after the first")
    count_match = _COUNT_RE.search(normalized)
    if count_match:
        total = int(count_match.group(1))
        if occurrence_index >= total:
            raise RecurrenceError("Split occurrence is outside the series")
        original = _COUNT_RE.sub(
            f";COUNT={occurrence_index}", normalized, count=1,
        ).lstrip(";")
        continuation = _COUNT_RE.sub(
            f";COUNT={total - occurrence_index}", normalized, count=1,
        ).lstrip(";")
        return original, continuation
    if all_day:
        until_value = (occurrence_start - timedelta(days=1)).strftime("%Y%m%d")
    else:
        assert isinstance(occurrence_start, datetime)
        cut = occurrence_start.astimezone(dt_timezone.utc) - timedelta(seconds=1)
        until_value = cut.strftime("%Y%m%dT%H%M%SZ")
    if _UNTIL_RE.search(normalized):
        original = _UNTIL_RE.sub(
            f";UNTIL={until_value}", normalized, count=1,
        ).lstrip(";")
    else:
        original = f"{normalized};UNTIL={until_value}"
    return original, normalized


def rule_count(rule: str | None) -> int | None:
    if not rule:
        return None
    normalized = normalize_rule(rule)
    assert normalized is not None
    match = _COUNT_RE.search(normalized)
    return int(match.group(1)) if match else None
