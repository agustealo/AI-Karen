"""Canonical tenant-scoped persistence for personal calendar events.

Mirrors the personal planner repository: authenticated tenant/owner scope only,
advisory-locked idempotency keys, committed mutation receipts, revision-guarded
writes. Never executes agents or schedules jobs.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text

from ai_karen_engine.core.calendar.contracts import (
    CalendarEvent,
    CalendarEventCancel,
    CalendarEventCreate,
    CalendarEventUpdate,
    OccurrenceCancel,
    OccurrenceOverride,
    PersistedCalendarEventReceipt,
    PersistedCalendarOccurrenceReceipt,
    SeriesSplit,
    apply_event_patch,
)
from ai_karen_engine.core.calendar.recurrence import (
    ExpansionLimitError,
    RecurrenceError,
    expand_series,
    occurrence_id,
    occurrence_key as build_occurrence_key,
    series_occurrence_index,
    split_rules,
)
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope


class CalendarConflictError(RuntimeError):
    """A revision, terminal state or idempotency key conflicts."""


class CalendarNotFoundError(LookupError):
    """No event belongs to the authorized tenant and owner."""


_COLUMNS = """id, tenant_id, owner_id, title, description, location, status,
starts_at, ends_at, start_date, end_date, timezone, recurrence_rule,
revision, created_at, updated_at"""

_EFFECTIVE_START = (
    "COALESCE(starts_at, (start_date::timestamp"
    " AT TIME ZONE CAST(:viewer_tz AS text)))"
)


def _canonical(value: Any) -> Any:
    """Normalize values for stable fingerprints: UTC instants, ISO dates."""
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Calendar datetimes must be timezone-aware")
        return value.astimezone(dt_timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def _fingerprint(operation: str, event_id: UUID | None, revision: int | None,
                 payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        {
            "operation": operation,
            "event_id": str(event_id) if event_id is not None else None,
            "revision": revision,
            "payload": _canonical(payload),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _event_from_row(row: Any) -> CalendarEvent:
    data = dict(row._mapping if hasattr(row, "_mapping") else row)
    data.pop("effective_start", None)
    return CalendarEvent.model_validate(data)


def _receipt_from_row(row: Any) -> PersistedCalendarEventReceipt:
    return PersistedCalendarEventReceipt(
        event_id=UUID(str(row["event_id"])),
        tenant_id=UUID(str(row["tenant_id"])),
        revision=int(row["revision"]),
        idempotency_key=UUID(str(row["idempotency_key"])),
        persisted_at=row["persisted_at"],
        correlation_id=row["correlation_id"],
    )


def encode_cursor(effective_start: datetime, event_id: UUID) -> str:
    if effective_start.tzinfo is None or effective_start.utcoffset() is None:
        raise ValueError("Cursor instant must be timezone-aware")
    raw = json.dumps(
        {
            "s": effective_start.astimezone(dt_timezone.utc).isoformat().replace("+00:00", "Z"),
            "id": str(event_id),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        instant = datetime.fromisoformat(str(data["s"]).replace("Z", "+00:00"))
        event_id = UUID(str(data["id"]))
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid calendar cursor") from exc
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("Invalid calendar cursor")
    return instant, event_id


class CalendarEventRepository:
    async def create(
        self, *, tenant_id: UUID, owner_id: UUID, payload: CalendarEventCreate,
        correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
        self._require_correlation(correlation_id)
        now = datetime.now(dt_timezone.utc)
        event_id = uuid4()
        fingerprint = _fingerprint(
            "create", None, None,
            payload.model_dump(exclude={"idempotency_key"}),
        )
        async with async_transaction_scope(str(tenant_id)) as session:
            await self._lock(session, tenant_id, owner_id, payload.idempotency_key)
            replay = await self._replay(
                session, tenant_id, owner_id, payload.idempotency_key,
                fingerprint=fingerprint, event_id=None,
            )
            if replay is not None:
                return replay
            await session.execute(text("""
                INSERT INTO public.personal_calendar_events
                (id, tenant_id, owner_id, title, description, location, status,
                 starts_at, ends_at, start_date, end_date, timezone,
                 recurrence_rule, revision, created_at, updated_at)
                VALUES (:id, :tenant, :owner, :title, :description, :location,
                        'scheduled', :starts_at, :ends_at, :start_date, :end_date,
                        :timezone, :recurrence_rule, 1, :created, :updated)
            """), {
                "id": event_id, "tenant": tenant_id, "owner": owner_id,
                "title": payload.title, "description": payload.description,
                "location": payload.location, "starts_at": payload.starts_at,
                "ends_at": payload.ends_at, "start_date": payload.start_date,
                "end_date": payload.end_date, "timezone": payload.timezone,
                "recurrence_rule": payload.recurrence_rule,
                "created": now, "updated": now,
            })
            event = CalendarEvent(
                id=event_id, tenant_id=tenant_id, owner_id=owner_id,
                title=payload.title, description=payload.description,
                location=payload.location, status="scheduled",
                starts_at=payload.starts_at, ends_at=payload.ends_at,
                start_date=payload.start_date, end_date=payload.end_date,
                timezone=payload.timezone, recurrence_rule=payload.recurrence_rule,
                revision=1, created_at=now, updated_at=now,
            )
            receipt = PersistedCalendarEventReceipt(
                event_id=event_id, tenant_id=tenant_id, revision=1,
                idempotency_key=payload.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
            await self._write_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                "create", fingerprint, event, correlation_id, now,
            )
        return event, receipt

    async def update(
        self, *, tenant_id: UUID, owner_id: UUID, event_id: UUID,
        payload: CalendarEventUpdate, correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
        self._require_correlation(correlation_id)
        provided = payload.model_dump(
            exclude_unset=True, exclude={"idempotency_key", "expected_revision"},
        )
        if not provided:
            raise ValueError("At least one calendar field must change")
        for field in ("title", "timezone"):
            if field in provided and provided[field] is None:
                raise ValueError(f"Calendar {field} cannot be cleared")
        fingerprint = _fingerprint(
            "update", event_id, payload.expected_revision, provided,
        )
        now = datetime.now(dt_timezone.utc)
        async with async_transaction_scope(str(tenant_id)) as session:
            await self._lock(session, tenant_id, owner_id, payload.idempotency_key)
            replay = await self._replay(
                session, tenant_id, owner_id, payload.idempotency_key,
                fingerprint=fingerprint, event_id=event_id,
            )
            if replay is not None:
                return replay
            current = await self._fetch(session, tenant_id, owner_id, event_id)
            if current is None:
                raise CalendarNotFoundError("Calendar event not found")
            if current.status != "scheduled":
                raise CalendarConflictError("Cancelled calendar events are immutable")
            if current.revision != payload.expected_revision:
                # A stale revision is a conflict even when the patch restates
                # the newer row's values (a duplicate edit under a different
                # idempotency key); never report it as a 422.
                raise CalendarConflictError("Calendar revision conflict: stale expected revision")
            apply_event_patch(current, provided, now=now)
            assignments = ", ".join(f"{field} = :{field}" for field in provided)
            params: dict[str, Any] = {
                field: ("" if field in ("description", "location") and value is None
                        else value)
                for field, value in provided.items()
            }
            params.update(
                id=event_id, tenant=tenant_id, owner=owner_id,
                expected=payload.expected_revision, updated=now,
            )
            result = await session.execute(text(f"""
                UPDATE public.personal_calendar_events
                SET {assignments}, revision = revision + 1, updated_at = :updated
                WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                  AND revision = :expected AND status = 'scheduled'
                RETURNING {_COLUMNS}
            """), params)
            row = result.mappings().first()
            if row is None:
                raise CalendarConflictError("Calendar revision conflict; reload and retry")
            event = _event_from_row(row)
            receipt = PersistedCalendarEventReceipt(
                event_id=event.id, tenant_id=tenant_id, revision=event.revision,
                idempotency_key=payload.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
            await self._write_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                "update", fingerprint, event, correlation_id, now,
            )
        return event, receipt

    async def cancel(
        self, *, tenant_id: UUID, owner_id: UUID, event_id: UUID,
        payload: CalendarEventCancel, correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
        self._require_correlation(correlation_id)
        fingerprint = _fingerprint("cancel", event_id, payload.expected_revision, {})
        now = datetime.now(dt_timezone.utc)
        async with async_transaction_scope(str(tenant_id)) as session:
            await self._lock(session, tenant_id, owner_id, payload.idempotency_key)
            replay = await self._replay(
                session, tenant_id, owner_id, payload.idempotency_key,
                fingerprint=fingerprint, event_id=event_id,
            )
            if replay is not None:
                return replay
            result = await session.execute(text(f"""
                UPDATE public.personal_calendar_events
                SET status = 'cancelled', revision = revision + 1, updated_at = :updated
                WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
                  AND revision = :expected AND status = 'scheduled'
                RETURNING {_COLUMNS}
            """), {
                "id": event_id, "tenant": tenant_id, "owner": owner_id,
                "expected": payload.expected_revision, "updated": now,
            })
            row = result.mappings().first()
            if row is None:
                current = await self._fetch(session, tenant_id, owner_id, event_id)
                if current is None:
                    raise CalendarNotFoundError("Calendar event not found")
                raise CalendarConflictError("Calendar revision conflict or terminal state")
            event = _event_from_row(row)
            receipt = PersistedCalendarEventReceipt(
                event_id=event.id, tenant_id=tenant_id, revision=event.revision,
                idempotency_key=payload.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
            await self._write_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                "cancel", fingerprint, event, correlation_id, now,
            )
        return event, receipt

    async def get(
        self, *, tenant_id: UUID, owner_id: UUID, event_id: UUID,
    ) -> CalendarEvent:
        async with async_transaction_scope(str(tenant_id)) as session:
            event = await self._fetch(session, tenant_id, owner_id, event_id)
        if event is None:
            raise CalendarNotFoundError("Calendar event not found")
        return event

    async def list_owned(
        self, *, tenant_id: UUID, owner_id: UUID,
        window_start: datetime, window_end: datetime,
        viewer_timezone: str,
        include_cancelled: bool, limit: int, cursor: str | None,
    ) -> tuple[list[CalendarEvent], str | None, bool]:
        params: dict[str, Any] = {
            "tenant": tenant_id, "owner": owner_id,
            "window_start": window_start, "window_end": window_end,
            "viewer_tz": viewer_timezone,
            "include_cancelled": include_cancelled,
        }
        # All-day events are civil dates: inclusion is a date-range overlap in
        # the viewer's zone, never an instant conversion of the stored dates.
        # An intraday window end still touches its final civil day; only an end
        # exactly at local midnight makes that date exclusive.
        local_end = (
            "(CAST(:window_end AS timestamptz)"
            " AT TIME ZONE CAST(:viewer_tz AS text))"
        )
        all_day_end_exclusive = (
            f"(({local_end})::date + CASE WHEN ({local_end})::time > TIME '00:00:00'"
            " THEN 1 ELSE 0 END)"
        )
        overlap = (
            "((starts_at IS NOT NULL"
            " AND starts_at < CAST(:window_end AS timestamptz)"
            " AND ends_at > CAST(:window_start AS timestamptz))"
            " OR (starts_at IS NULL"
            f" AND start_date < {all_day_end_exclusive}"
            " AND end_date > ((CAST(:window_start AS timestamptz)"
            " AT TIME ZONE CAST(:viewer_tz AS text))::date)))"
        )
        zone = ZoneInfo(viewer_timezone)
        async with async_transaction_scope(str(tenant_id)) as session:
            single_rows = (await session.execute(text(f"""
                SELECT {_COLUMNS} FROM public.personal_calendar_events
                WHERE tenant_id = :tenant AND owner_id = :owner
                  AND (CAST(:include_cancelled AS boolean) OR status = 'scheduled')
                  AND recurrence_rule IS NULL AND {overlap}
            """), params)).mappings().all()
            series_rows = (await session.execute(text(f"""
                SELECT {_COLUMNS} FROM public.personal_calendar_events
                WHERE tenant_id = :tenant AND owner_id = :owner
                  AND status = 'scheduled' AND recurrence_rule IS NOT NULL
            """), params)).mappings().all()
            series = [_event_from_row(row) for row in series_rows]
            exception_map: dict[tuple[UUID, str], Any] = {}
            if series:
                exception_rows = (await session.execute(text("""
                    SELECT series_id, occurrence_key, action, override_snapshot
                    FROM public.personal_calendar_event_exceptions
                    WHERE tenant_id = :tenant AND owner_id = :owner
                """), params)).mappings().all()
                exception_map = {
                    (UUID(str(row["series_id"])), row["occurrence_key"]): row
                    for row in exception_rows
                }
        items: list[tuple[datetime, CalendarEvent]] = []
        for row in single_rows:
            event = _event_from_row(row)
            items.append((self._effective_start(event, zone), event))
        for series_event in series:
            occurrences = expand_series(
                series_id=series_event.id,
                rule=series_event.recurrence_rule or "",
                starts_at=series_event.starts_at, ends_at=series_event.ends_at,
                start_date=series_event.start_date, end_date=series_event.end_date,
                timezone_name=series_event.timezone,
                window_start=window_start, window_end=window_end,
                viewer_timezone=viewer_timezone,
                include_cancelled=include_cancelled,
            )
            for occurrence in occurrences:
                key = occurrence["occurrence_key"]
                exception = exception_map.get((series_event.id, key))
                cancelled = exception is not None and exception["action"] == "cancelled"
                if cancelled and not include_cancelled:
                    continue
                data = series_event.model_dump()
                if series_event.starts_at is not None:
                    data.update(
                        starts_at=occurrence["starts_at"], ends_at=occurrence["ends_at"],
                        start_date=None, end_date=None,
                    )
                else:
                    data.update(
                        start_date=occurrence["start_date"], end_date=occurrence["end_date"],
                        starts_at=None, ends_at=None,
                    )
                if exception is not None and exception["action"] == "overridden":
                    snapshot = exception["override_snapshot"] or {}
                    for field in (
                        "title", "description", "location",
                        "starts_at", "ends_at", "start_date", "end_date",
                    ):
                        if field in snapshot:
                            data[field] = snapshot[field]
                    data["occurrence_override"] = True
                data.update(
                    id=occurrence_id(series_event.id, key),
                    series_id=series_event.id,
                    occurrence_key=key,
                    status="cancelled" if cancelled else "scheduled",
                    occurrence_override=bool(
                        exception is not None and exception["action"] == "overridden"
                    ),
                )
                projection = CalendarEvent.model_validate(data)
                items.append((self._effective_start(projection, zone), projection))
        items.sort(key=lambda pair: (pair[0], str(pair[1].id)))
        if cursor is not None:
            cursor_start, cursor_id = decode_cursor(cursor)
            items = [
                pair for pair in items
                if pair[0] > cursor_start
                or (pair[0] == cursor_start and str(pair[1].id) > str(cursor_id))
            ]
        page = items[: limit + 1]
        has_more = len(page) > limit
        events = [event for _, event in page[:limit]]
        next_cursor = None
        if has_more and events:
            next_cursor = encode_cursor(page[limit - 1][0], events[-1].id)
        return events, next_cursor, has_more

    @staticmethod
    def _effective_start(event: CalendarEvent, zone: ZoneInfo) -> datetime:
        if event.starts_at is not None:
            return event.starts_at
        assert event.start_date is not None
        return datetime.combine(event.start_date, time.min, tzinfo=zone)

    async def list_occurrences(
        self, *, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        window_start: datetime, window_end: datetime,
        viewer_timezone: str, include_cancelled: bool = False,
    ) -> list[CalendarEvent]:
        async with async_transaction_scope(str(tenant_id)) as session:
            current = await self._fetch(session, tenant_id, owner_id, series_id)
            if current is None:
                raise CalendarNotFoundError("Calendar event not found")
            if not current.recurrence_rule:
                zone = ZoneInfo(viewer_timezone)
                effective = self._effective_start(current, zone)
                return [current] if window_start <= effective < window_end else []
            exception_rows = (await session.execute(text("""
                SELECT occurrence_key, action, override_snapshot
                FROM public.personal_calendar_event_exceptions
                WHERE tenant_id = :tenant AND owner_id = :owner
                  AND series_id = :series
            """), {
                "tenant": tenant_id, "owner": owner_id, "series": series_id,
            })).mappings().all()
            exception_map = {row["occurrence_key"]: row for row in exception_rows}
        occurrences = expand_series(
            series_id=current.id, rule=current.recurrence_rule,
            starts_at=current.starts_at, ends_at=current.ends_at,
            start_date=current.start_date, end_date=current.end_date,
            timezone_name=current.timezone,
            window_start=window_start, window_end=window_end,
            viewer_timezone=viewer_timezone, include_cancelled=include_cancelled,
        )
        result: list[CalendarEvent] = []
        for occurrence in occurrences:
            key = occurrence["occurrence_key"]
            exception = exception_map.get(key)
            cancelled = exception is not None and exception["action"] == "cancelled"
            if cancelled and not include_cancelled:
                continue
            data = current.model_dump()
            if current.starts_at is not None:
                data.update(
                    starts_at=occurrence["starts_at"], ends_at=occurrence["ends_at"],
                    start_date=None, end_date=None,
                )
            else:
                data.update(
                    start_date=occurrence["start_date"], end_date=occurrence["end_date"],
                    starts_at=None, ends_at=None,
                )
            if exception is not None and exception["action"] == "overridden":
                snapshot = exception["override_snapshot"] or {}
                for field in (
                    "title", "description", "location",
                    "starts_at", "ends_at", "start_date", "end_date",
                ):
                    if field in snapshot:
                        data[field] = snapshot[field]
            data.update(
                id=occurrence_id(current.id, key),
                series_id=current.id, occurrence_key=key,
                status="cancelled" if cancelled else "scheduled",
                occurrence_override=bool(
                    exception is not None and exception["action"] == "overridden"
                ),
            )
            result.append(CalendarEvent.model_validate(data))
        return result

    async def cancel_occurrence(
        self, *, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        occurrence_key: str, payload: OccurrenceCancel, correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarOccurrenceReceipt]:
        self._require_correlation(correlation_id)
        fingerprint = _fingerprint(
            "occurrence_cancel", series_id, payload.expected_series_revision,
            {"occurrence_key": occurrence_key},
        )
        now = datetime.now(dt_timezone.utc)
        async with async_transaction_scope(str(tenant_id)) as session:
            await self._lock_series(session, series_id)
            replay = await self._read_occurrence_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                fingerprint=fingerprint, operation="cancel", series_id=series_id,
            )
            if replay is not None:
                occurrence, receipt = replay
                return CalendarEvent.model_validate(occurrence), receipt
            current = await self._fetch_for_update(session, tenant_id, owner_id, series_id)
            if current is None:
                raise CalendarNotFoundError("Calendar event not found")
            if current.status != "scheduled":
                raise CalendarConflictError("Cancelled calendar events are immutable")
            if current.revision != payload.expected_series_revision:
                raise CalendarConflictError("Calendar revision conflict: stale expected revision")
            if not current.recurrence_rule:
                raise ValueError("Calendar event is not a recurring series")
            series_occurrence_index(
                current.recurrence_rule,
                starts_at=current.starts_at, start_date=current.start_date,
                timezone_name=current.timezone, key=occurrence_key,
            )
            await self._upsert_exception(
                session, tenant_id, owner_id, series_id, occurrence_key,
                action="cancelled", snapshot=None, now=now,
            )
            updated = await self._bump_series(
                session, tenant_id, owner_id, series_id,
                expected=payload.expected_series_revision, now=now,
            )
            projection = self._occurrence_projection(
                updated, occurrence_key, cancelled=True, revision=updated.revision,
            )
            receipt = PersistedCalendarOccurrenceReceipt(
                series_id=series_id, occurrence_key=occurrence_key,
                operation="cancel", revision=updated.revision,
                idempotency_key=payload.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
            await self._write_occurrence_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                "cancel", fingerprint, series_id, occurrence_key,
                json.dumps(projection.model_dump(mode="json")), updated.revision,
                correlation_id, now,
            )
        return projection, receipt

    async def override_occurrence(
        self, *, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        occurrence_key: str, payload: OccurrenceOverride, correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarOccurrenceReceipt]:
        self._require_correlation(correlation_id)
        provided = payload.model_dump(
            exclude_unset=True,
            exclude={"idempotency_key", "expected_series_revision"},
        )
        if not provided:
            raise ValueError("At least one occurrence field must change")
        fingerprint = _fingerprint(
            "occurrence_override", series_id, payload.expected_series_revision,
            {"occurrence_key": occurrence_key, **provided},
        )
        now = datetime.now(dt_timezone.utc)
        async with async_transaction_scope(str(tenant_id)) as session:
            await self._lock_series(session, series_id)
            replay = await self._read_occurrence_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                fingerprint=fingerprint, operation="override", series_id=series_id,
            )
            if replay is not None:
                occurrence, receipt = replay
                return CalendarEvent.model_validate(occurrence), receipt
            current = await self._fetch_for_update(session, tenant_id, owner_id, series_id)
            if current is None:
                raise CalendarNotFoundError("Calendar event not found")
            if current.status != "scheduled":
                raise CalendarConflictError("Cancelled calendar events are immutable")
            if current.revision != payload.expected_series_revision:
                raise CalendarConflictError("Calendar revision conflict: stale expected revision")
            if not current.recurrence_rule:
                raise ValueError("Calendar event is not a recurring series")
            series_occurrence_index(
                current.recurrence_rule,
                starts_at=current.starts_at, start_date=current.start_date,
                timezone_name=current.timezone, key=occurrence_key,
            )
            base = self._occurrence_projection(
                current, occurrence_key, revision=current.revision + 1,
            )
            data = base.model_dump()
            for field, value in provided.items():
                data[field] = value
            data.update(
                id=occurrence_id(series_id, occurrence_key), series_id=series_id,
                occurrence_key=occurrence_key, occurrence_override=True,
                status="scheduled",
            )
            candidate = CalendarEvent.model_validate(data)
            snapshot = {
                "title": candidate.title,
                "description": candidate.description,
                "location": candidate.location,
                "starts_at": candidate.starts_at,
                "ends_at": candidate.ends_at,
                "start_date": candidate.start_date,
                "end_date": candidate.end_date,
            }
            await self._upsert_exception(
                session, tenant_id, owner_id, series_id, occurrence_key,
                action="overridden",
                snapshot=json.dumps(_canonical(snapshot)), now=now,
            )
            updated = await self._bump_series(
                session, tenant_id, owner_id, series_id,
                expected=payload.expected_series_revision, now=now,
            )
            projection = self._occurrence_projection(
                updated, occurrence_key, snapshot=snapshot,
                revision=updated.revision,
            )
            receipt = PersistedCalendarOccurrenceReceipt(
                series_id=series_id, occurrence_key=occurrence_key,
                operation="override", revision=updated.revision,
                idempotency_key=payload.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
            await self._write_occurrence_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                "override", fingerprint, series_id, occurrence_key,
                json.dumps(projection.model_dump(mode="json")), updated.revision,
                correlation_id, now,
            )
        return projection, receipt

    async def split_series(
        self, *, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        payload: SeriesSplit, correlation_id: str,
    ) -> tuple[CalendarEvent, CalendarEvent, PersistedCalendarOccurrenceReceipt]:
        self._require_correlation(correlation_id)
        key = payload.occurrence_key
        fingerprint = _fingerprint(
            "split", series_id, payload.expected_revision, {"key": key},
        )
        now = datetime.now(dt_timezone.utc)
        async with async_transaction_scope(str(tenant_id)) as session:
            await self._lock_series(session, series_id)
            replay = await self._read_occurrence_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                fingerprint=fingerprint, operation="split", series_id=series_id,
            )
            if replay is not None:
                snapshot, receipt = replay
                return (
                    CalendarEvent.model_validate(snapshot["original"]),
                    CalendarEvent.model_validate(snapshot["new"]),
                    receipt,
                )
            current = await self._fetch_for_update(session, tenant_id, owner_id, series_id)
            if current is None:
                raise CalendarNotFoundError("Calendar event not found")
            if current.status != "scheduled":
                raise CalendarConflictError("Cancelled calendar events are immutable")
            if current.revision != payload.expected_revision:
                raise CalendarConflictError("Calendar revision conflict: stale expected revision")
            if not current.recurrence_rule:
                raise ValueError("Calendar event is not a recurring series")
            index = series_occurrence_index(
                current.recurrence_rule,
                starts_at=current.starts_at, start_date=current.start_date,
                timezone_name=current.timezone, key=key,
            )
            all_day = current.starts_at is None
            occurrence_start = (
                date.fromisoformat(key) if all_day
                else self._parse_instant(key)
            )
            original_rule, continuation_rule = split_rules(
                current.recurrence_rule, occurrence_start=occurrence_start,
                occurrence_index=index, all_day=all_day,
            )
            updated = await self._update_rule(
                session, tenant_id, owner_id, series_id,
                expected=payload.expected_revision, rule=original_rule, now=now,
            )
            new_id = uuid4()
            changes = payload.model_dump(
                exclude_unset=True,
                exclude={"idempotency_key", "expected_revision", "occurrence_key"},
            )
            if all_day:
                days = (current.end_date - current.start_date).days
                new_start_date = occurrence_start
                new_end_date = occurrence_start + timedelta(days=days)
                new_starts_at = None
                new_ends_at = None
            else:
                duration = current.ends_at - current.starts_at
                new_starts_at = occurrence_start
                new_ends_at = occurrence_start + duration
                new_start_date = None
                new_end_date = None
            await session.execute(text("""
                INSERT INTO public.personal_calendar_events
                (id, tenant_id, owner_id, title, description, location, status,
                 starts_at, ends_at, start_date, end_date, timezone,
                 recurrence_rule, revision, created_at, updated_at)
                VALUES (:id, :tenant, :owner, :title, :description, :location,
                        'scheduled', :starts_at, :ends_at, :start_date, :end_date,
                        :timezone, :rule, 1, :created, :updated)
            """), {
                "id": new_id, "tenant": tenant_id, "owner": owner_id,
                "title": changes.get("title", current.title),
                "description": changes.get("description", current.description),
                "location": changes.get("location", current.location),
                "starts_at": new_starts_at, "ends_at": new_ends_at,
                "start_date": new_start_date, "end_date": new_end_date,
                "timezone": current.timezone, "rule": continuation_rule,
                "created": now, "updated": now,
            })
            await session.execute(text("""
                UPDATE public.personal_calendar_event_exceptions
                SET series_id = :new, updated_at = :updated
                WHERE tenant_id = :tenant AND owner_id = :owner
                  AND series_id = :old AND occurrence_key >= :key
            """), {
                "new": new_id, "tenant": tenant_id, "owner": owner_id,
                "old": series_id, "key": key, "updated": now,
            })
            new_event = CalendarEvent(
                id=new_id, tenant_id=tenant_id, owner_id=owner_id,
                title=changes.get("title", current.title),
                description=changes.get("description", current.description),
                location=changes.get("location", current.location),
                status="scheduled", starts_at=new_starts_at, ends_at=new_ends_at,
                start_date=new_start_date, end_date=new_end_date,
                timezone=current.timezone, recurrence_rule=continuation_rule,
                revision=1, created_at=now, updated_at=now,
            )
            receipt = PersistedCalendarOccurrenceReceipt(
                series_id=series_id, occurrence_key=key,
                operation="split", revision=updated.revision,
                idempotency_key=payload.idempotency_key, persisted_at=now,
                correlation_id=correlation_id,
            )
            await self._write_occurrence_receipt(
                session, tenant_id, owner_id, payload.idempotency_key,
                "split", fingerprint, series_id, key,
                json.dumps({
                    "original": updated.model_dump(mode="json"),
                    "new": new_event.model_dump(mode="json"),
                }), updated.revision,
                correlation_id, now,
            )
        return updated, new_event, receipt

    def _occurrence_projection(
        self, series: CalendarEvent, key: str, *,
        cancelled: bool = False, snapshot: dict | None = None,
        revision: int | None = None,
    ) -> CalendarEvent:
        data = series.model_dump()
        if series.starts_at is None:
            assert series.start_date is not None and series.end_date is not None
            occ_start = date.fromisoformat(key)
            duration = (series.end_date - series.start_date).days
            data.update(
                start_date=occ_start, end_date=occ_start + timedelta(days=duration),
                starts_at=None, ends_at=None,
            )
        else:
            assert series.ends_at is not None
            occ_start = self._parse_instant(key)
            duration = series.ends_at - series.starts_at
            data.update(
                starts_at=occ_start, ends_at=occ_start + duration,
                start_date=None, end_date=None,
            )
        if snapshot:
            for field in (
                "title", "description", "location",
                "starts_at", "ends_at", "start_date", "end_date",
            ):
                if field in snapshot:
                    data[field] = snapshot[field]
        data.update(
            id=occurrence_id(series.id, key), series_id=series.id,
            occurrence_key=key, status="cancelled" if cancelled else "scheduled",
            occurrence_override=bool(snapshot),
            revision=revision if revision is not None else series.revision,
        )
        return CalendarEvent.model_validate(data)

    @staticmethod
    def _parse_instant(key: str) -> datetime:
        try:
            return datetime.strptime(key, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=dt_timezone.utc,
            )
        except ValueError as exc:
            raise RecurrenceError("Invalid occurrence key") from exc

    @staticmethod
    async def _lock_series(session: Any, series_id: UUID) -> None:
        await session.execute(text("""
            SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))
        """), {"scope": f"calendar-series:{series_id}"})

    @staticmethod
    async def _fetch_for_update(session: Any, tenant_id: UUID, owner_id: UUID,
                                series_id: UUID) -> CalendarEvent | None:
        row = (await session.execute(text(f"""
            SELECT {_COLUMNS} FROM public.personal_calendar_events
            WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
            FOR UPDATE
        """), {
            "id": series_id, "tenant": tenant_id, "owner": owner_id,
        })).mappings().first()
        return _event_from_row(row) if row is not None else None

    @staticmethod
    async def _upsert_exception(
        session: Any, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        occurrence_key: str, *, action: str, snapshot: str | None,
        now: datetime,
    ) -> None:
        await session.execute(text("""
            INSERT INTO public.personal_calendar_event_exceptions
            (id, tenant_id, owner_id, series_id, occurrence_key, action,
             override_snapshot, revision, created_at, updated_at)
            VALUES (:id, :tenant, :owner, :series, :key, :action,
                    CAST(:snapshot AS jsonb), 1, :now, :now)
            ON CONFLICT (series_id, occurrence_key) DO UPDATE
            SET action = EXCLUDED.action,
                override_snapshot = EXCLUDED.override_snapshot,
                revision = personal_calendar_event_exceptions.revision + 1,
                updated_at = EXCLUDED.updated_at
        """), {
            "id": uuid4(), "tenant": tenant_id, "owner": owner_id,
            "series": series_id, "key": occurrence_key, "action": action,
            "snapshot": snapshot, "now": now,
        })

    @staticmethod
    async def _bump_series(
        session: Any, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        *, expected: int, now: datetime,
    ) -> CalendarEvent:
        row = (await session.execute(text(f"""
            UPDATE public.personal_calendar_events
            SET revision = revision + 1, updated_at = :updated
            WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
              AND revision = :expected AND status = 'scheduled'
            RETURNING {_COLUMNS}
        """), {
            "id": series_id, "tenant": tenant_id, "owner": owner_id,
            "expected": expected, "updated": now,
        })).mappings().first()
        if row is None:
            raise CalendarConflictError("Calendar revision conflict; reload and retry")
        return _event_from_row(row)

    @staticmethod
    async def _update_rule(
        session: Any, tenant_id: UUID, owner_id: UUID, series_id: UUID,
        *, expected: int, rule: str, now: datetime,
    ) -> CalendarEvent:
        row = (await session.execute(text(f"""
            UPDATE public.personal_calendar_events
            SET recurrence_rule = :rule, revision = revision + 1, updated_at = :updated
            WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
              AND revision = :expected AND status = 'scheduled'
            RETURNING {_COLUMNS}
        """), {
            "id": series_id, "tenant": tenant_id, "owner": owner_id,
            "expected": expected, "rule": rule, "updated": now,
        })).mappings().first()
        if row is None:
            raise CalendarConflictError("Calendar revision conflict; reload and retry")
        return _event_from_row(row)

    @staticmethod
    async def _read_occurrence_receipt(
        session: Any, tenant_id: UUID, owner_id: UUID, idempotency_key: UUID,
        *, fingerprint: str, operation: str, series_id: UUID,
    ) -> tuple[Any, PersistedCalendarOccurrenceReceipt] | None:
        row = (await session.execute(text("""
            SELECT series_id, occurrence_key, operation, request_fingerprint,
                   result_snapshot, revision, idempotency_key, persisted_at,
                   correlation_id
            FROM public.personal_calendar_exception_receipts
            WHERE tenant_id = :tenant AND owner_id = :owner
              AND idempotency_key = :key
        """), {
            "tenant": tenant_id, "owner": owner_id, "key": idempotency_key,
        })).mappings().first()
        if row is None:
            return None
        if row["request_fingerprint"] != fingerprint or row["operation"] != operation:
            raise CalendarConflictError(
                "Idempotency key reused with a different occurrence mutation"
            )
        if UUID(str(row["series_id"])) != series_id:
            raise CalendarConflictError(
                "Idempotency key reused for a different calendar series"
            )
        receipt = PersistedCalendarOccurrenceReceipt(
            series_id=UUID(str(row["series_id"])),
            occurrence_key=row["occurrence_key"],
            operation=row["operation"], revision=int(row["revision"]),
            idempotency_key=UUID(str(row["idempotency_key"])),
            persisted_at=row["persisted_at"], correlation_id=row["correlation_id"],
        )
        return row["result_snapshot"], receipt

    @staticmethod
    async def _write_occurrence_receipt(
        session: Any, tenant_id: UUID, owner_id: UUID, idempotency_key: UUID,
        operation: str, fingerprint: str, series_id: UUID,
        occurrence_key: str, snapshot: str, revision: int,
        correlation_id: str, persisted_at: datetime,
    ) -> None:
        await session.execute(text("""
            INSERT INTO public.personal_calendar_exception_receipts
            (tenant_id, owner_id, idempotency_key, operation, request_fingerprint,
             series_id, occurrence_key, result_snapshot, revision,
             correlation_id, persisted_at)
            VALUES (:tenant, :owner, :key, :operation, :fingerprint, :series,
                    :occurrence, CAST(:snapshot AS jsonb), :revision,
                    :correlation, :persisted_at)
        """), {
            "tenant": tenant_id, "owner": owner_id, "key": idempotency_key,
            "operation": operation, "fingerprint": fingerprint,
            "series": series_id, "occurrence": occurrence_key,
            "snapshot": snapshot, "revision": revision,
            "correlation": correlation_id, "persisted_at": persisted_at,
        })

    @staticmethod
    def _require_correlation(correlation_id: str) -> None:
        if not correlation_id or len(correlation_id) > 128:
            raise ValueError("Valid correlation_id required")

    @staticmethod
    async def _lock(session: Any, tenant_id: UUID, owner_id: UUID,
                    idempotency_key: UUID) -> None:
        await session.execute(text("""
            SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))
        """), {"scope": f"calendar:{tenant_id}:{owner_id}:{idempotency_key}"})

    @staticmethod
    async def _replay(
        session: Any, tenant_id: UUID, owner_id: UUID, idempotency_key: UUID,
        *, fingerprint: str, event_id: UUID | None,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt] | None:
        row = (await session.execute(text("""
            SELECT idempotency_key, tenant_id, owner_id, event_id,
                   request_fingerprint, result_snapshot, revision,
                   persisted_at, correlation_id
            FROM public.personal_calendar_mutation_receipts
            WHERE tenant_id = :tenant AND owner_id = :owner
              AND idempotency_key = :key
        """), {
            "tenant": tenant_id, "owner": owner_id, "key": idempotency_key,
        })).mappings().first()
        if row is None:
            return None
        if row["request_fingerprint"] != fingerprint:
            raise CalendarConflictError(
                "Idempotency key reused with a different calendar mutation"
            )
        if event_id is not None and UUID(str(row["event_id"])) != event_id:
            raise CalendarConflictError(
                "Idempotency key reused for a different calendar event"
            )
        return CalendarEvent.model_validate(row["result_snapshot"]), _receipt_from_row(row)

    @staticmethod
    async def _fetch(session: Any, tenant_id: UUID, owner_id: UUID,
                     event_id: UUID) -> CalendarEvent | None:
        row = (await session.execute(text(f"""
            SELECT {_COLUMNS} FROM public.personal_calendar_events
            WHERE id = :id AND tenant_id = :tenant AND owner_id = :owner
        """), {
            "id": event_id, "tenant": tenant_id, "owner": owner_id,
        })).mappings().first()
        return _event_from_row(row) if row is not None else None

    @staticmethod
    async def _write_receipt(
        session: Any, tenant_id: UUID, owner_id: UUID, idempotency_key: UUID,
        operation: str, fingerprint: str, event: CalendarEvent,
        correlation_id: str, persisted_at: datetime,
    ) -> None:
        await session.execute(text("""
            INSERT INTO public.personal_calendar_mutation_receipts
            (tenant_id, owner_id, idempotency_key, operation, request_fingerprint,
             event_id, result_snapshot, revision, correlation_id, persisted_at)
            VALUES (:tenant, :owner, :key, :operation, :fingerprint, :event_id,
                    CAST(:snapshot AS jsonb), :revision, :correlation, :persisted_at)
        """), {
            "tenant": tenant_id, "owner": owner_id, "key": idempotency_key,
            "operation": operation, "fingerprint": fingerprint,
            "event_id": event.id, "snapshot": event.model_dump_json(),
            "revision": event.revision, "correlation": correlation_id,
            "persisted_at": persisted_at,
        })
