"""Focused daily-planning contracts for PR #1630.

Covers the handoff's required checks:
- local-day windows including DST transitions (23h/25h days)
- timezone-aware filtering applied before the row limit
- window validation before touching storage
- executor honesty: missing/invalid timezone, storage failure vs empty, truncation
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.direct_capability_executor import DirectCapabilityExecutor
import ai_karen_engine.persistence.repositories.personal_planner_repository as repo_module
import ai_karen_engine.services.personal_planner as planner_module
from ai_karen_engine.services.personal_planner import PersonalPlannerService


# ---------------------------------------------------------------------------
# Local day windows (DST)
# ---------------------------------------------------------------------------

def test_local_day_window_spring_forward_is_23_hours():
    start, end = PersonalPlannerService.local_day_window(
        "America/New_York", date(2026, 3, 8),
    )
    assert start.isoformat() == "2026-03-08T00:00:00-05:00"
    assert end.isoformat() == "2026-03-09T00:00:00-04:00"
    # Absolute duration: comparing aware datetimes that share a ZoneInfo is
    # wall-clock subtraction, so convert to UTC for the elapsed measure.
    assert end.astimezone(dt_timezone.utc) - start.astimezone(dt_timezone.utc) == timedelta(hours=23)


def test_local_day_window_fall_back_is_25_hours():
    start, end = PersonalPlannerService.local_day_window(
        "America/New_York", date(2026, 11, 1),
    )
    assert start.isoformat() == "2026-11-01T00:00:00-04:00"
    assert end.isoformat() == "2026-11-02T00:00:00-05:00"
    assert end.astimezone(dt_timezone.utc) - start.astimezone(dt_timezone.utc) == timedelta(hours=25)


def test_local_day_window_utc_is_24_hours():
    start, end = PersonalPlannerService.local_day_window("UTC", date(2026, 6, 15))
    assert end.astimezone(dt_timezone.utc) - start.astimezone(dt_timezone.utc) == timedelta(hours=24)
    assert start.utcoffset() == timedelta(0)


def test_local_day_window_rejects_unknown_zone():
    with pytest.raises(ZoneInfoNotFoundError):
        PersonalPlannerService.local_day_window("Not/AZone", date(2026, 6, 15))


# ---------------------------------------------------------------------------
# Service scope + window propagation
# ---------------------------------------------------------------------------

class RecordingRepository:
    def __init__(self):
        self.calls = []

    async def list_owned(self, **kwargs):
        self.calls.append(kwargs)
        return []


@pytest.mark.asyncio
async def test_list_today_uses_principal_scope_and_aware_window(monkeypatch):
    monkeypatch.setattr(planner_module, "_authorize", lambda *a, **k: None)
    tenant, owner = uuid4(), uuid4()
    principal = SimpleNamespace(tenant_id=str(tenant), user_id=str(owner), is_active=True)
    repository = RecordingRepository()
    service = PersonalPlannerService(repository=repository)

    await service.list_today(user=principal, timezone="America/New_York")

    assert len(repository.calls) == 1
    kwargs = repository.calls[0]
    assert kwargs["tenant_id"] == tenant
    assert kwargs["owner_id"] == owner
    start, end = kwargs["due_range"]
    today = datetime.now(ZoneInfo("America/New_York")).date()
    assert start.date() == today
    assert end.date() == today + timedelta(days=1)
    assert start.utcoffset() is not None and end.utcoffset() is not None


# ---------------------------------------------------------------------------
# Repository: validation before storage; filter before limit
# ---------------------------------------------------------------------------

class _ExplodingScope:
    def __init__(self):
        self.entered = False

    def __call__(self, tenant_id):
        return self

    async def __aenter__(self):
        self.entered = True
        raise AssertionError("storage must not be touched")

    async def __aexit__(self, *exc):
        return False


@pytest.mark.asyncio
async def test_naive_or_backwards_window_rejected_before_storage(monkeypatch):
    exploding = _ExplodingScope()
    monkeypatch.setattr(repo_module, "async_transaction_scope", exploding)
    repository = repo_module.PersonalPlannerRepository()
    tenant, owner = uuid4(), uuid4()
    naive = datetime(2026, 6, 15, 0, 0)
    aware = datetime(2026, 6, 15, 0, 0, tzinfo=dt_timezone.utc)

    with pytest.raises(ValueError, match="Invalid planner date range"):
        await repository.list_owned(
            tenant_id=tenant, owner_id=owner, due_range=(naive, aware),
        )
    with pytest.raises(ValueError, match="Invalid planner date range"):
        await repository.list_owned(
            tenant_id=tenant, owner_id=owner,
            due_range=(aware, aware - timedelta(hours=1)),
        )
    assert exploding.entered is False


class _CapturingResult:
    def mappings(self):
        return self

    def all(self):
        return []


class _CapturingSession:
    def __init__(self):
        self.sql = ""
        self.params = {}

    async def execute(self, statement, params):
        self.sql = str(statement)
        self.params = dict(params)
        return _CapturingResult()


class _CapturingScope:
    def __init__(self, session):
        self.session = session

    def __call__(self, tenant_id):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


@pytest.mark.asyncio
async def test_date_filter_is_applied_before_order_and_limit(monkeypatch):
    session = _CapturingSession()
    monkeypatch.setattr(
        repo_module, "async_transaction_scope", _CapturingScope(session),
    )
    repository = repo_module.PersonalPlannerRepository()
    tenant, owner = uuid4(), uuid4()
    start = datetime(2026, 6, 15, 0, 0, tzinfo=ZoneInfo("America/New_York"))
    end = datetime(2026, 6, 16, 0, 0, tzinfo=ZoneInfo("America/New_York"))

    await repository.list_owned(
        tenant_id=tenant, owner_id=owner, due_range=(start, end),
    )

    assert "due_at >= :start" in session.sql
    assert "due_at < :end" in session.sql
    assert session.sql.index("due_at >= :start") < session.sql.index("ORDER BY")
    assert session.sql.index("ORDER BY") < session.sql.index("LIMIT :limit")
    assert session.params["tenant"] == tenant
    assert session.params["owner"] == owner
    assert session.params["start"].utcoffset() is not None


# ---------------------------------------------------------------------------
# Direct executor honesty
# ---------------------------------------------------------------------------

def _planner_request(*, timezone_value: str | None = "UTC", authenticated=True):
    user_id, tenant_id = str(uuid4()), str(uuid4())
    principal = (
        UserData(
            user_id=user_id, tenant_id=tenant_id, roles=["user"],
            is_active=True, is_verified=True,
        )
        if authenticated else None
    )
    metadata = {}
    if timezone_value is not None:
        metadata = {"timezone": timezone_value, "timezone_source": "user_selected"}
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "do i have anything planned today?"}],
        context=ChatExecutionContext(
            user_id=user_id, tenant_id=tenant_id,
            request_id="request-day", correlation_id="corr-day",
            authenticated_user=principal,
        ),
        metadata=metadata,
    )


def _executor_plan():
    return SimpleNamespace(allowed_capabilities=["planner.read"])


async def _execute(monkeypatch, request, service):
    import ai_karen_engine.server.config as settings_module

    monkeypatch.setattr(
        settings_module, "settings",
        SimpleNamespace(enable_personal_planner_read_api=True),
    )
    monkeypatch.setattr(planner_module, "PersonalPlannerService", lambda: service)
    return await DirectCapabilityExecutor().execute(
        request=request,
        decision=SimpleNamespace(intent="planner.read"),
        plan=_executor_plan(),
        meter=SimpleNamespace(consume_tool_call=AsyncMock(return_value=True)),
    )


@pytest.mark.asyncio
async def test_missing_timezone_asks_instead_of_reading(monkeypatch):
    service = SimpleNamespace(list_presentation=AsyncMock())
    result = await _execute(monkeypatch, _planner_request(timezone_value=None), service)
    assert result.error == "planner_timezone_required"
    assert "timezone" in result.text.lower()
    service.list_presentation.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_timezone_gets_clarification(monkeypatch):
    async def explode(**kwargs):
        raise ZoneInfoNotFoundError("Not/AZone")

    service = SimpleNamespace(list_presentation=AsyncMock(side_effect=explode))
    result = await _execute(monkeypatch, _planner_request(timezone_value="Not/AZone"), service)
    assert result.error == "planner_timezone_invalid"
    assert "Not/AZone" in result.text
    assert "America/New_York" in result.text


@pytest.mark.asyncio
async def test_storage_failure_is_unavailable_not_empty(monkeypatch):
    async def explode(**kwargs):
        raise RuntimeError("connection reset")

    service = SimpleNamespace(list_presentation=AsyncMock(side_effect=explode))
    result = await _execute(monkeypatch, _planner_request(), service)
    assert not result.success
    assert str(result.error).startswith("planner_storage_unavailable")
    assert "unavailable" in result.text.lower()


@pytest.mark.asyncio
async def test_empty_day_reports_no_commitments(monkeypatch):
    service = SimpleNamespace(
        list_presentation=AsyncMock(return_value={"presentation": None, "empty": True}),
        list_overdue=AsyncMock(return_value=[]),
        list_undated=AsyncMock(return_value=[]),
    )
    result = await _execute(monkeypatch, _planner_request(), service)
    assert result.success
    assert result.text == "No planner commitments are due today in UTC."


@pytest.mark.asyncio
async def test_twenty_item_limit_is_disclosed(monkeypatch):
    tasks = [{"id": f"id-{i}", "title": f"Task {i}", "status": "todo"} for i in range(20)]
    service = SimpleNamespace(
        list_presentation=AsyncMock(return_value={
            "presentation": {"data": {"tasks": tasks}}, "empty": False,
        }),
        list_overdue=AsyncMock(return_value=[]),
        list_undated=AsyncMock(return_value=[]),
    )
    result = await _execute(monkeypatch, _planner_request(), service)
    assert result.success
    assert result.text.startswith("Showing the first 20 planner commitments due today in UTC")
    assert "there may be more" in result.text
    assert result.payload["truncated"] is True
