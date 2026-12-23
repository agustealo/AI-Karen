"""Frozen contracts for the personal calendar authority.

CAL-02 scope: single events, timed or all-day. No recurrence, no external refs.
Tenant and owner identities are never part of client-supplied create/update
payloads; they come from the authenticated principal.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ai_karen_engine.core.calendar.recurrence import (
    RecurrenceError,
    normalize_rule,
    validate_rule,
)


def _require_nonblank(value: str) -> str:
    if not value or not value.strip():
        raise ValueError("Calendar title must contain non-whitespace characters")
    return value

EventStatus = Literal["scheduled", "cancelled"]


def _validate_timezone(timezone: str) -> None:
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown IANA timezone") from exc


def _require_aware(value: datetime, field: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"Calendar {field} must be timezone-aware")


def _validate_temporal(
    *, starts_at: datetime | None, ends_at: datetime | None,
    start_date: date | None, end_date: date | None, timezone: str,
) -> None:
    """Exactly one representation, with ordering checks."""
    _validate_timezone(timezone)
    timed_values = (starts_at, ends_at)
    dated_values = (start_date, end_date)
    timed_present = any(value is not None for value in timed_values)
    dated_present = any(value is not None for value in dated_values)
    if timed_present == dated_present:
        raise ValueError(
            "Calendar events require exactly one of starts_at/ends_at or start_date/end_date"
        )
    if timed_present:
        if starts_at is None or ends_at is None:
            raise ValueError("Timed events require both starts_at and ends_at")
        _require_aware(starts_at, "starts_at")
        _require_aware(ends_at, "ends_at")
        if ends_at <= starts_at:
            raise ValueError("Calendar ends_at must be after starts_at")
        return
    if start_date is None or end_date is None:
        raise ValueError("All-day events require both start_date and end_date")
    if end_date <= start_date:
        raise ValueError("All-day end_date must be after start_date (exclusive)")


class CalendarEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    tenant_id: UUID
    owner_id: UUID
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=10_000)
    location: str = Field(default="", max_length=512)
    status: EventStatus = "scheduled"
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None
    timezone: str = Field(min_length=1, max_length=128)
    recurrence_rule: str | None = Field(default=None, max_length=1024)
    series_id: UUID | None = None
    occurrence_key: str | None = Field(default=None, max_length=64)
    occurrence_override: bool = False
    revision: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime

    @field_validator("title")
    @classmethod
    def _title_must_be_nonblank(cls, value: str) -> str:
        return _require_nonblank(value)

    @field_validator("recurrence_rule")
    @classmethod
    def _canonical_rule(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return normalize_rule(value)
        except RecurrenceError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def validate_record(self) -> "CalendarEvent":
        _validate_temporal(
            starts_at=self.starts_at, ends_at=self.ends_at,
            start_date=self.start_date, end_date=self.end_date,
            timezone=self.timezone,
        )
        _require_aware(self.created_at, "created_at")
        _require_aware(self.updated_at, "updated_at")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at precedes created_at")
        try:
            validate_rule(
                self.recurrence_rule, starts_at=self.starts_at,
                start_date=self.start_date, timezone_name=self.timezone,
            )
        except RecurrenceError as exc:
            raise ValueError(str(exc)) from exc
        return self


class CalendarEventCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: UUID
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=10_000)
    location: str = Field(default="", max_length=512)
    timezone: str = Field(min_length=1, max_length=128)
    recurrence_rule: str | None = Field(default=None, max_length=1024)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("title")
    @classmethod
    def _title_must_be_nonblank(cls, value: str) -> str:
        return _require_nonblank(value)

    @field_validator("recurrence_rule")
    @classmethod
    def _canonical_rule(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return normalize_rule(value)
        except RecurrenceError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def validate_create(self) -> "CalendarEventCreate":
        _validate_temporal(
            starts_at=self.starts_at, ends_at=self.ends_at,
            start_date=self.start_date, end_date=self.end_date,
            timezone=self.timezone,
        )
        try:
            validate_rule(
                self.recurrence_rule, starts_at=self.starts_at,
                start_date=self.start_date, timezone_name=self.timezone,
            )
        except RecurrenceError as exc:
            raise ValueError(str(exc)) from exc
        return self


class CalendarEventUpdate(BaseModel):
    """PATCH payload: omitted fields are unchanged; explicit null clears."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: UUID
    expected_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=10_000)
    location: str | None = Field(default=None, max_length=512)
    timezone: str | None = Field(default=None, min_length=1, max_length=128)
    recurrence_rule: str | None = Field(default=None, max_length=1024)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("title")
    @classmethod
    def _title_must_be_nonblank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_nonblank(value)

    @field_validator("recurrence_rule")
    @classmethod
    def _canonical_rule(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return normalize_rule(value)
        except RecurrenceError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def validate_patch_values(self) -> "CalendarEventUpdate":
        if self.timezone is not None:
            _validate_timezone(self.timezone)
        for field, value in (("starts_at", self.starts_at), ("ends_at", self.ends_at)):
            if value is not None:
                _require_aware(value, field)
        return self


class CalendarEventCancel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: UUID
    expected_revision: int = Field(ge=1)


class OccurrenceCancel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: UUID
    expected_series_revision: int = Field(ge=1)


class OccurrenceOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: UUID
    expected_series_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=10_000)
    location: str | None = Field(default=None, max_length=512)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None


class SeriesSplit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idempotency_key: UUID
    expected_revision: int = Field(ge=1)
    occurrence_key: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=10_000)
    location: str | None = Field(default=None, max_length=512)


class PersistedCalendarOccurrenceReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    series_id: UUID
    occurrence_key: str
    operation: Literal["cancel", "override", "split"]
    revision: int = Field(ge=1)
    idempotency_key: UUID
    persisted_at: datetime
    correlation_id: str


class CalendarOccurrenceMutation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    occurrence: CalendarEvent
    receipt: PersistedCalendarOccurrenceReceipt


class CalendarSeriesSplitMutation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    original: CalendarEvent
    new_event: CalendarEvent
    receipt: PersistedCalendarOccurrenceReceipt


class PersistedCalendarEventReceipt(BaseModel):
    """Only the authorized repository issues this after commit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    tenant_id: UUID
    revision: int = Field(ge=1)
    idempotency_key: UUID
    persisted_at: datetime
    correlation_id: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_persisted_at(self) -> "PersistedCalendarEventReceipt":
        _require_aware(self.persisted_at, "persisted_at")
        return self


class CalendarEventPage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[CalendarEvent]
    next_cursor: str | None = None
    has_more: bool = False


MUTABLE_EVENT_FIELDS = (
    "title", "description", "location", "timezone", "recurrence_rule",
    "starts_at", "ends_at", "start_date", "end_date",
)


def apply_event_patch(
    current: CalendarEvent, provided: dict, *, now: datetime,
) -> CalendarEvent:
    """Merge a PATCH payload onto the stored event and validate the candidate.

    Omitted fields stay unchanged, explicit null clears a nullable field, and
    switching representations requires setting the new pair and nulling the old
    pair in the same patch. Non-nullable fields (title, timezone) cannot be
    cleared, and a patch with no effective change is rejected.
    """
    unknown = set(provided) - set(MUTABLE_EVENT_FIELDS)
    if unknown:
        raise ValueError("Calendar patch contains unknown fields")
    if not provided:
        raise ValueError("At least one calendar field must change")
    for field in ("title", "timezone"):
        if field in provided and provided[field] is None:
            raise ValueError(f"Calendar {field} cannot be cleared")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Calendar patch instant must be timezone-aware")
    values = current.model_dump()
    for field, value in provided.items():
        if field in ("description", "location") and value is None:
            value = ""
        values[field] = value
    values.update(revision=current.revision + 1, updated_at=now)
    candidate = CalendarEvent.model_validate(values)
    if all(
        getattr(candidate, field) == getattr(current, field)
        for field in MUTABLE_EVENT_FIELDS
    ):
        raise ValueError("Calendar patch has no effective change")
    return candidate
