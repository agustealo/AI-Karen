"""HTTP behavior for the feature-gated personal calendar routers."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.calendar.events import router, write_router
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.core.calendar.contracts import (
    CalendarEvent,
    PersistedCalendarEventReceipt,
)
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarConflictError,
    CalendarNotFoundError,
)
from ai_karen_engine.services.calendar_events import (
    CalendarAuthorizationError,
    CalendarEventService,
)


def _client(*, read: bool = True, write: bool = True) -> TestClient:
    app = FastAPI()
    if read:
        app.include_router(router)
    if write:
        app.include_router(write_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        tenant_id=str(uuid4()), user_id=str(uuid4()), is_active=True,
    )
    return TestClient(app)


def _timed_event() -> tuple[CalendarEvent, PersistedCalendarEventReceipt]:
    now = datetime.now(timezone.utc)
    event = CalendarEvent(
        id=uuid4(), tenant_id=uuid4(), owner_id=uuid4(), title="Dentist",
        timezone="UTC",
        starts_at=datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 12, 24, 16, 0, tzinfo=timezone.utc),
        revision=1, created_at=now, updated_at=now,
    )
    receipt = PersistedCalendarEventReceipt(
        event_id=event.id, tenant_id=event.tenant_id, revision=1,
        idempotency_key=uuid4(), persisted_at=now, correlation_id="test",
    )
    return event, receipt


def test_routes_are_absent_when_flags_are_off():
    client = _client(read=False, write=False)
    assert client.get("/api/calendar/events").status_code == 404
    assert client.post("/api/calendar/events", json={}).status_code == 404


def test_capabilities_report_read_and_write_flags():
    from ai_karen_engine.auth.models import UserData

    def user_with_roles(*roles: str) -> UserData:
        return UserData(
            user_id=str(uuid4()), tenant_id=str(uuid4()),
            roles=list(roles), is_active=True,
        )

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: user_with_roles("user")
    assert TestClient(app).get("/api/calendar/capabilities").json() == {
        "read": True, "write": False,
    }
    app.state.calendar_write_enabled = True
    assert TestClient(app).get("/api/calendar/capabilities").json() == {
        "read": True, "write": True,
    }

    app.dependency_overrides[get_current_user] = lambda: user_with_roles()
    assert TestClient(app).get("/api/calendar/capabilities").json() == {
        "read": False, "write": False,
    }


def test_read_router_does_not_expose_mutations():
    client = _client(read=True, write=False)
    # The GET path exists, so POST is refused as method-not-allowed; a path
    # that only the write router owns is absent entirely.
    assert client.post("/api/calendar/events", json={}).status_code == 405
    assert client.post(
        f"/api/calendar/events/{uuid4()}/cancel", json={},
    ).status_code == 404


def test_create_returns_event_and_committed_receipt(monkeypatch):
    event, receipt = _timed_event()

    async def create(self, **kwargs):
        assert kwargs["correlation_id"]
        return event, receipt

    monkeypatch.setattr(CalendarEventService, "create", create)
    response = _client().post("/api/calendar/events", json={
        "idempotency_key": str(uuid4()),
        "title": "Dentist",
        "timezone": "UTC",
        "starts_at": "2026-12-24T15:00:00Z",
        "ends_at": "2026-12-24T16:00:00Z",
    })
    assert response.status_code == 200
    body = response.json()
    assert body["event"]["id"] == str(event.id)
    assert body["receipt"]["event_id"] == str(event.id)
    assert body["receipt"]["correlation_id"] == "test"


def test_conflict_detail_never_echoes_stored_rows(monkeypatch):
    async def conflict(self, **kwargs):
        raise CalendarConflictError("stale revision")

    monkeypatch.setattr(CalendarEventService, "update", conflict)
    response = _client().patch(f"/api/calendar/events/{uuid4()}", json={
        "idempotency_key": str(uuid4()), "expected_revision": 1, "title": "x",
    })
    assert response.status_code == 409
    assert "stale revision" not in response.text


def test_not_found_and_authorization_mapping(monkeypatch):
    async def missing(self, **kwargs):
        raise CalendarNotFoundError("nope")

    monkeypatch.setattr(CalendarEventService, "get", missing)
    assert _client().get(f"/api/calendar/events/{uuid4()}").status_code == 404

    async def denied(self, **kwargs):
        raise CalendarAuthorizationError("denied")

    monkeypatch.setattr(CalendarEventService, "cancel", denied)
    response = _client().post(f"/api/calendar/events/{uuid4()}/cancel", json={
        "idempotency_key": str(uuid4()), "expected_revision": 1,
    })
    assert response.status_code == 403


def test_invalid_window_and_cursor_surface_as_422(monkeypatch):
    async def invalid(self, **kwargs):
        raise ValueError("bad window")

    monkeypatch.setattr(CalendarEventService, "list_owned", invalid)
    response = _client().get("/api/calendar/events", params={
        "from": "2026-12-01T00:00:00Z", "to": "2027-12-02T00:00:00Z",
        "timezone": "UTC",
    })
    assert response.status_code == 422
