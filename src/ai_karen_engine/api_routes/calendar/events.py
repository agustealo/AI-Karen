"""Feature-gated personal calendar HTTP ingress.

Registration is gated behind the calendar read/write feature flags. Never
accepts tenant or owner identity from the request payload, and never executes
tasks or scheduler entries.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager
from ai_karen_engine.auth.session import get_current_user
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
    SeriesSplit,
)
from ai_karen_engine.core.calendar.agenda import AgendaPage, AgendaSourceType, TemporalAgendaService
from ai_karen_engine.middleware.correlation_middleware import get_request_correlation_id
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarConflictError,
    CalendarNotFoundError,
)
from ai_karen_engine.services.calendar_events import (
    CalendarAuthorizationError,
    CalendarEventService,
)

router = APIRouter(prefix="/api/calendar", tags=["personal-calendar"])
write_router = APIRouter(prefix="/api/calendar", tags=["personal-calendar"])


class CalendarMutationResponse(BaseModel):
    event: CalendarEvent
    receipt: PersistedCalendarEventReceipt


def _calendar_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CalendarAuthorizationError):
        return HTTPException(status_code=403, detail="Calendar permission denied")
    if isinstance(exc, CalendarNotFoundError):
        return HTTPException(status_code=404, detail="Calendar event not found")
    if isinstance(exc, CalendarConflictError):
        return HTTPException(
            status_code=409,
            detail="Calendar revision, terminal state or idempotency conflict",
        )
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail="Invalid calendar mutation")
    raise exc


@router.get("/capabilities")
async def calendar_capabilities(
    request: Request,
    user: UserData = Depends(get_current_user),
) -> dict[str, bool]:
    """Report what this authenticated principal may actually do."""
    manager = get_rbac_manager()
    can_read = manager.has_permission(user, Permission.CALENDAR_READ)
    can_write = (
        can_read
        and bool(getattr(request.app.state, "calendar_write_enabled", False))
        and manager.has_permission(user, Permission.CALENDAR_WRITE)
    )
    return {"read": can_read, "write": can_write}


@router.get("/agenda", response_model=AgendaPage)
async def unified_agenda(
    request: Request,
    from_: datetime = Query(alias="from", description="Window start, tz-aware ISO"),
    to: datetime = Query(description="Window end, tz-aware ISO"),
    timezone: str = Query(description="Viewer IANA zone"),
    sources: list[str] | None = Query(
        default=None, description="calendar, planner, scheduler, execution",
    ),
    limit: int = Query(default=200, ge=1, le=500),
    user: UserData = Depends(get_current_user),
) -> AgendaPage:
    """Read-only unified projection; mutations route back to each authority.

    Advertised actions follow this principal's real write authority, including
    the calendar write feature gate that controls the write router.
    """
    try:
        requested = (
            [AgendaSourceType(value) for value in sources]
            if sources is not None else None
        )
        return await TemporalAgendaService().agenda(
            user=user, window_start=from_, window_end=to, timezone=timezone,
            sources=requested, limit=limit,
            calendar_write_enabled=bool(
                getattr(request.app.state, "calendar_write_enabled", False)
            ),
        )
    except (CalendarAuthorizationError, ValueError) as exc:
        raise _calendar_http_error(exc) from exc


@router.get("/events", response_model=CalendarEventPage)
async def list_calendar_events(
    from_: datetime = Query(alias="from", description="Window start, tz-aware ISO"),
    to: datetime = Query(description="Window end, tz-aware ISO"),
    timezone: str = Query(description="Viewer IANA zone for civil-date all-day retrieval"),
    include_cancelled: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    user: UserData = Depends(get_current_user),
) -> CalendarEventPage:
    """List owned events overlapping the requested window, in effective order."""
    try:
        return await CalendarEventService().list_owned(
            user=user, window_start=from_, window_end=to, timezone=timezone,
            include_cancelled=include_cancelled, limit=limit, cursor=cursor,
        )
    except (CalendarAuthorizationError, ValueError) as exc:
        raise _calendar_http_error(exc) from exc


@router.get("/events/{event_id}", response_model=CalendarEvent)
async def get_calendar_event(
    event_id: UUID,
    user: UserData = Depends(get_current_user),
) -> CalendarEvent:
    """Fetch one owned event, including cancelled events."""
    try:
        return await CalendarEventService().get(user=user, event_id=event_id)
    except (CalendarAuthorizationError, CalendarNotFoundError) as exc:
        raise _calendar_http_error(exc) from exc


@write_router.post("/events", response_model=CalendarMutationResponse)
async def create_calendar_event(
    payload: CalendarEventCreate,
    request: Request,
    user: UserData = Depends(get_current_user),
) -> CalendarMutationResponse:
    correlation_id = get_request_correlation_id(request)
    try:
        event, receipt = await CalendarEventService().create(
            user=user, payload=payload, correlation_id=correlation_id,
        )
        return CalendarMutationResponse(event=event, receipt=receipt)
    except (
        CalendarAuthorizationError, CalendarConflictError,
        CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc


@write_router.patch("/events/{event_id}", response_model=CalendarMutationResponse)
async def update_calendar_event(
    event_id: UUID,
    payload: CalendarEventUpdate,
    request: Request,
    user: UserData = Depends(get_current_user),
) -> CalendarMutationResponse:
    correlation_id = get_request_correlation_id(request)
    try:
        event, receipt = await CalendarEventService().update(
            user=user, event_id=event_id, payload=payload,
            correlation_id=correlation_id,
        )
        return CalendarMutationResponse(event=event, receipt=receipt)
    except (
        CalendarAuthorizationError, CalendarConflictError,
        CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc


@write_router.post("/events/{event_id}/cancel", response_model=CalendarMutationResponse)
async def cancel_calendar_event(
    event_id: UUID,
    payload: CalendarEventCancel,
    request: Request,
    user: UserData = Depends(get_current_user),
) -> CalendarMutationResponse:
    correlation_id = get_request_correlation_id(request)
    try:
        event, receipt = await CalendarEventService().cancel(
            user=user, event_id=event_id, payload=payload,
            correlation_id=correlation_id,
        )
        return CalendarMutationResponse(event=event, receipt=receipt)
    except (
        CalendarAuthorizationError, CalendarConflictError,
        CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc


@router.get(
    "/events/{event_id}/occurrences", response_model=CalendarEventPage,
)
async def list_calendar_occurrences(
    event_id: UUID,
    from_: datetime = Query(alias="from", description="Window start, tz-aware ISO"),
    to: datetime = Query(description="Window end, tz-aware ISO"),
    timezone: str = Query(description="Viewer IANA zone"),
    include_cancelled: bool = False,
    user: UserData = Depends(get_current_user),
) -> CalendarEventPage:
    """Bounded occurrence projection for one recurring series."""
    try:
        return await CalendarEventService().list_occurrences(
            user=user, series_id=event_id, window_start=from_, window_end=to,
            timezone=timezone, include_cancelled=include_cancelled,
        )
    except (
        CalendarAuthorizationError, CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc


@write_router.post(
    "/events/{event_id}/occurrences/{occurrence_key}/cancel",
    response_model=CalendarOccurrenceMutation,
)
async def cancel_calendar_occurrence(
    event_id: UUID,
    occurrence_key: str,
    payload: OccurrenceCancel,
    request: Request,
    user: UserData = Depends(get_current_user),
) -> CalendarOccurrenceMutation:
    correlation_id = get_request_correlation_id(request)
    try:
        return await CalendarEventService().cancel_occurrence(
            user=user, series_id=event_id, occurrence_key=occurrence_key,
            payload=payload, correlation_id=correlation_id,
        )
    except (
        CalendarAuthorizationError, CalendarConflictError,
        CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc


@write_router.post(
    "/events/{event_id}/occurrences/{occurrence_key}/override",
    response_model=CalendarOccurrenceMutation,
)
async def override_calendar_occurrence(
    event_id: UUID,
    occurrence_key: str,
    payload: OccurrenceOverride,
    request: Request,
    user: UserData = Depends(get_current_user),
) -> CalendarOccurrenceMutation:
    correlation_id = get_request_correlation_id(request)
    try:
        return await CalendarEventService().override_occurrence(
            user=user, series_id=event_id, occurrence_key=occurrence_key,
            payload=payload, correlation_id=correlation_id,
        )
    except (
        CalendarAuthorizationError, CalendarConflictError,
        CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc


@write_router.post(
    "/events/{event_id}/split", response_model=CalendarSeriesSplitMutation,
)
async def split_calendar_series(
    event_id: UUID,
    payload: SeriesSplit,
    request: Request,
    user: UserData = Depends(get_current_user),
) -> CalendarSeriesSplitMutation:
    correlation_id = get_request_correlation_id(request)
    try:
        return await CalendarEventService().split_series(
            user=user, series_id=event_id, payload=payload,
            correlation_id=correlation_id,
        )
    except (
        CalendarAuthorizationError, CalendarConflictError,
        CalendarNotFoundError, ValueError,
    ) as exc:
        raise _calendar_http_error(exc) from exc
