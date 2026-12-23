"""Single governed service boundary for personal-calendar operations.

HTTP ingress and, in CAL-05, ChatRuntime may call this service only with
authenticated UserData. Durable writes go to the canonical repository. It never
executes tasks, schedules jobs, forms memories or accepts caller-supplied scope.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.core.calendar.contracts import (
    CalendarEvent,
    CalendarEventCancel,
    CalendarEventCreate,
    CalendarEventPage,
    CalendarEventUpdate,
    CalendarOccurrenceMutation,
    CalendarSeriesSplitMutation,
    OccurrenceCancel,
    OccurrenceOverride,
    PersistedCalendarEventReceipt,
    PersistedCalendarOccurrenceReceipt,
    SeriesSplit,
)
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarEventRepository,
)
from ai_karen_engine.services.audit.audit_logging import (
    AuditEvent,
    AuditEventType,
    AuditSeverity,
    get_audit_logger,
)

MAX_WINDOW = timedelta(days=366)
MAX_LIMIT = 200
DEFAULT_LIMIT = 50


class CalendarAuthorizationError(PermissionError):
    """An authenticated, active principal with valid tenant scope is required."""


@dataclass(frozen=True)
class CalendarPrincipal:
    tenant_id: UUID
    owner_id: UUID

    @classmethod
    def from_authenticated_user(cls, user: UserData) -> "CalendarPrincipal":
        if not user or getattr(user, "is_active", False) is not True:
            raise CalendarAuthorizationError("Active authenticated user required")
        if str(user.tenant_id or "").strip() in ("", "default"):
            raise CalendarAuthorizationError("Verified tenant identity required")
        try:
            tenant_id = UUID(str(user.tenant_id))
            owner_id = UUID(str(user.user_id))
        except (TypeError, ValueError) as exc:
            raise CalendarAuthorizationError(
                "Valid tenant and user identities required"
            ) from exc
        return cls(tenant_id=tenant_id, owner_id=owner_id)


def _authorize(user: UserData, permission: Permission, *,
               correlation_id: str | None = None) -> None:
    allowed = get_rbac_manager().has_permission(user, permission)
    get_audit_logger().log_audit_event(AuditEvent(
        event_type=AuditEventType.ACCESS_GRANTED if allowed else AuditEventType.ACCESS_DENIED,
        severity=AuditSeverity.INFO if allowed else AuditSeverity.WARNING,
        message="personal_calendar_permission_check",
        user_id=str(user.user_id),
        tenant_id=str(user.tenant_id),
        correlation_id=correlation_id,
        metadata={"permission": permission.value, "resource": "personal_calendar"},
    ))
    if not allowed:
        raise CalendarAuthorizationError("Calendar permission denied")


class CalendarEventService:
    def __init__(self, repository: CalendarEventRepository | None = None) -> None:
        self._repository = repository or CalendarEventRepository()

    async def create(
        self, *, user: UserData, payload: CalendarEventCreate, correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_WRITE, correlation_id=correlation_id)
        return await self._repository.create(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            payload=payload, correlation_id=correlation_id,
        )

    async def update(
        self, *, user: UserData, event_id: UUID, payload: CalendarEventUpdate,
        correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_WRITE, correlation_id=correlation_id)
        return await self._repository.update(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            event_id=event_id, payload=payload, correlation_id=correlation_id,
        )

    async def cancel(
        self, *, user: UserData, event_id: UUID, payload: CalendarEventCancel,
        correlation_id: str,
    ) -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_WRITE, correlation_id=correlation_id)
        return await self._repository.cancel(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            event_id=event_id, payload=payload, correlation_id=correlation_id,
        )

    async def get(self, *, user: UserData, event_id: UUID) -> CalendarEvent:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_READ)
        return await self._repository.get(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            event_id=event_id,
        )

    async def list_owned(
        self, *, user: UserData, window_start: datetime, window_end: datetime,
        timezone: str, include_cancelled: bool = False,
        limit: int = DEFAULT_LIMIT, cursor: str | None = None,
    ) -> CalendarEventPage:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_READ)
        if window_start.tzinfo is None or window_start.utcoffset() is None:
            raise ValueError("Calendar window start must be timezone-aware")
        if window_end.tzinfo is None or window_end.utcoffset() is None:
            raise ValueError("Calendar window end must be timezone-aware")
        if window_start >= window_end:
            raise ValueError("Calendar window must end after it starts")
        if window_end - window_start > MAX_WINDOW:
            raise ValueError("Calendar window exceeds 366 days")
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown calendar viewer timezone") from exc
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
            raise ValueError("Calendar limit must be between 1 and 200")
        events, next_cursor, has_more = await self._repository.list_owned(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            window_start=window_start, window_end=window_end,
            viewer_timezone=timezone, include_cancelled=include_cancelled,
            limit=limit, cursor=cursor,
        )
        return CalendarEventPage(
            items=events, next_cursor=next_cursor, has_more=has_more,
        )

    async def list_occurrences(
        self, *, user: UserData, series_id: UUID,
        window_start: datetime, window_end: datetime, timezone: str,
        include_cancelled: bool = False,
    ) -> CalendarEventPage:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_READ)
        if window_start.tzinfo is None or window_start.utcoffset() is None:
            raise ValueError("Calendar window start must be timezone-aware")
        if window_end.tzinfo is None or window_end.utcoffset() is None:
            raise ValueError("Calendar window end must be timezone-aware")
        if window_start >= window_end:
            raise ValueError("Calendar window must end after it starts")
        if window_end - window_start > MAX_WINDOW:
            raise ValueError("Calendar window exceeds 366 days")
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown calendar viewer timezone") from exc
        items = await self._repository.list_occurrences(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            series_id=series_id, window_start=window_start, window_end=window_end,
            viewer_timezone=timezone, include_cancelled=include_cancelled,
        )
        return CalendarEventPage(items=items, next_cursor=None, has_more=False)

    async def cancel_occurrence(
        self, *, user: UserData, series_id: UUID, occurrence_key: str,
        payload: OccurrenceCancel, correlation_id: str,
    ) -> CalendarOccurrenceMutation:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_WRITE, correlation_id=correlation_id)
        occurrence, receipt = await self._repository.cancel_occurrence(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            series_id=series_id, occurrence_key=occurrence_key,
            payload=payload, correlation_id=correlation_id,
        )
        return CalendarOccurrenceMutation(occurrence=occurrence, receipt=receipt)

    async def override_occurrence(
        self, *, user: UserData, series_id: UUID, occurrence_key: str,
        payload: OccurrenceOverride, correlation_id: str,
    ) -> CalendarOccurrenceMutation:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_WRITE, correlation_id=correlation_id)
        occurrence, receipt = await self._repository.override_occurrence(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            series_id=series_id, occurrence_key=occurrence_key,
            payload=payload, correlation_id=correlation_id,
        )
        return CalendarOccurrenceMutation(occurrence=occurrence, receipt=receipt)

    async def split_series(
        self, *, user: UserData, series_id: UUID, payload: SeriesSplit,
        correlation_id: str,
    ) -> CalendarSeriesSplitMutation:
        identity = CalendarPrincipal.from_authenticated_user(user)
        _authorize(user, Permission.CALENDAR_WRITE, correlation_id=correlation_id)
        original, new_event, receipt = await self._repository.split_series(
            tenant_id=identity.tenant_id, owner_id=identity.owner_id,
            series_id=series_id, payload=payload, correlation_id=correlation_id,
        )
        return CalendarSeriesSplitMutation(
            original=original, new_event=new_event, receipt=receipt,
        )
