"""Service boundary tests: principal, permission recheck, window validation."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.calendar.contracts import (
    CalendarEventCreate,
    CalendarEventPage,
    CalendarEventUpdate,
)
from ai_karen_engine.services.calendar_events import (
    CalendarAuthorizationError,
    CalendarEventService,
    CalendarPrincipal,
)


def _user(**overrides):
    values = dict(tenant_id=str(uuid4()), user_id=str(uuid4()), is_active=True)
    values.update(overrides)
    return SimpleNamespace(**values)


class _RecordingRepository:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return None, None

    async def update(self, **kwargs):
        self.calls.append(("update", kwargs))
        return None, None

    async def list_owned(self, **kwargs):
        self.calls.append(("list_owned", kwargs))
        return [], None, False


class _Permissions:
    def __init__(self, allowed: bool):
        self._allowed = allowed

    def has_permission(self, user, permission) -> bool:
        return self._allowed


def test_principal_requires_active_verified_identity():
    assert CalendarPrincipal.from_authenticated_user(_user())
    for user in (
        _user(is_active=False),
        _user(tenant_id="default"),
        _user(tenant_id=""),
        _user(user_id="not-a-uuid"),
    ):
        with pytest.raises(CalendarAuthorizationError):
            CalendarPrincipal.from_authenticated_user(user)


def test_revoked_write_permission_blocks_receipt_replay(monkeypatch):
    repository = _RecordingRepository()
    service = CalendarEventService(repository=repository)
    monkeypatch.setattr(
        "ai_karen_engine.services.calendar_events.get_rbac_manager",
        lambda: _Permissions(False),
    )
    payload = CalendarEventUpdate(
        idempotency_key=uuid4(), expected_revision=1, title="Moved",
    )
    with pytest.raises(CalendarAuthorizationError):
        asyncio.run(service.update(
            user=_user(), event_id=uuid4(), payload=payload, correlation_id="test",
        ))
    assert repository.calls == [], "a denied principal must never reach storage"


def test_authorized_user_reaches_storage_through_shipped_rbac_config():
    """No RBAC mock: the canonical config file is what authorizes this write."""
    repository = _RecordingRepository()
    service = CalendarEventService(repository=repository)
    user = UserData(
        user_id=str(uuid4()), tenant_id=str(uuid4()),
        roles=["user"], is_active=True,
    )
    payload = CalendarEventCreate(
        idempotency_key=uuid4(), title="Standup", timezone="UTC",
        start_date=date(2027, 1, 1), end_date=date(2027, 1, 2),
    )
    asyncio.run(service.create(
        user=user, payload=payload, correlation_id="real-config",
    ))
    assert [call[0] for call in repository.calls] == ["create"]


def test_window_and_limit_bounds_are_enforced(monkeypatch):
    repository = _RecordingRepository()
    service = CalendarEventService(repository=repository)
    monkeypatch.setattr(
        "ai_karen_engine.services.calendar_events.get_rbac_manager",
        lambda: _Permissions(True),
    )
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        asyncio.run(service.list_owned(
            user=_user(), window_start=start, window_end=start + timedelta(days=367),
            timezone="UTC",
        ))
    with pytest.raises(ValueError):
        asyncio.run(service.list_owned(
            user=_user(), window_start=start, window_end=start + timedelta(days=1),
            timezone="UTC", limit=0,
        ))
    with pytest.raises(ValueError):
        asyncio.run(service.list_owned(
            user=_user(), window_start=start.replace(tzinfo=None),
            window_end=start + timedelta(days=1), timezone="UTC",
        ))
    with pytest.raises(ValueError):
        asyncio.run(service.list_owned(
            user=_user(), window_start=start, window_end=start + timedelta(days=1),
            timezone="Mars/Olympus_Mons",
        ))
    page = asyncio.run(service.list_owned(
        user=_user(), window_start=start, window_end=start + timedelta(days=1),
        timezone="UTC", limit=2,
    ))
    assert isinstance(page, CalendarEventPage)
    assert page.items == [] and page.has_more is False and page.next_cursor is None
