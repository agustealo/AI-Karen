"""Focused contracts for the #1630 decisions (user timezone preference, overdue/undated)."""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.direct_capability_executor import DirectCapabilityExecutor
import ai_karen_engine.persistence.repositories.personal_planner_repository as repo_module
import ai_karen_engine.services.personal_planner as planner_module
from ai_karen_engine.services.personal_planner import PersonalPlannerService


# ---------------------------------------------------------------------------
# Decision 1: explicit user timezone declarations
# ---------------------------------------------------------------------------

def test_timezone_declaration_emits_validated_profile_fact():
    from ai_karen_engine.core.memory.signals.general_fact_classifier import (
        classify_general_user_facts,
    )

    signals = classify_general_user_facts("My timezone is America/New_York")
    matches = [
        s for s in signals
        if str((s.metadata or {}).get("attribute")) == "timezone"
    ]
    assert len(matches) == 1
    assert matches[0].metadata.get("normalized_value") == "America/New_York"


def test_timezone_declaration_rejects_unknown_zone_and_negation():
    from ai_karen_engine.core.memory.signals.general_fact_classifier import (
        classify_general_user_facts,
    )

    for text in ("My timezone is Mars/Olympus", "My timezone is not set"):
        signals = classify_general_user_facts(text)
        assert not [
            s for s in signals
            if str((s.metadata or {}).get("attribute")) == "timezone"
        ], text


def test_timezone_question_maps_to_attribute():
    from ai_karen_engine.core.intelligence.profile_attribute import (
        requested_profile_attribute,
    )

    assert requested_profile_attribute("what timezone am i in") == "timezone"
    assert requested_profile_attribute("what's my time zone") == "timezone"


@pytest.mark.asyncio
async def test_declared_timezone_preference_reads_profile_owner(monkeypatch):
    import ai_karen_engine.platform.personalization.repository as personalization_module
    from ai_karen_engine.core.runtime.chat_runtime import (
        _declared_timezone_preference,
    )

    class FakeRepository:
        async def declared_timezone(self, user_id, tenant_id):
            assert user_id == "user-a"
            assert tenant_id == "tenant-a"
            return "America/New_York"

    monkeypatch.setattr(
        personalization_module, "PostgresPersonalizationRepository", FakeRepository,
    )
    ctx = SimpleNamespace(user_id="user-a", tenant_id="tenant-a")
    assert await _declared_timezone_preference(ctx) == "America/New_York"


@pytest.mark.asyncio
async def test_declared_timezone_preference_fails_silent(monkeypatch):
    import ai_karen_engine.platform.personalization.repository as personalization_module
    from ai_karen_engine.core.runtime.chat_runtime import (
        _declared_timezone_preference,
    )

    class ExplodingRepository:
        async def declared_timezone(self, user_id, tenant_id):
            raise RuntimeError("storage down")

    monkeypatch.setattr(
        personalization_module, "PostgresPersonalizationRepository", ExplodingRepository,
    )
    ctx = SimpleNamespace(user_id="user-a", tenant_id="tenant-a")
    assert await _declared_timezone_preference(ctx) is None


# ---------------------------------------------------------------------------
# Decision 2: overdue / unscheduled
# ---------------------------------------------------------------------------

class RecordingRepository:
    def __init__(self):
        self.calls = []

    async def list_owned(self, **kwargs):
        self.calls.append(kwargs)
        return []


@pytest.mark.asyncio
async def test_list_overdue_and_undated_scopes_and_predicates(monkeypatch):
    monkeypatch.setattr(planner_module, "_authorize", lambda *a, **k: None)
    tenant, owner = uuid4(), uuid4()
    principal = SimpleNamespace(tenant_id=str(tenant), user_id=str(owner), is_active=True)
    repository = RecordingRepository()
    service = PersonalPlannerService(repository=repository)

    await service.list_overdue(user=principal, timezone="America/New_York", limit=5)
    await service.list_undated(user=principal, limit=5)

    overdue_call, undated_call = repository.calls
    assert overdue_call["tenant_id"] == tenant and overdue_call["owner_id"] == owner
    assert overdue_call["statuses"] == ["todo", "in_progress"]
    start = overdue_call["due_before"]
    today = datetime.now(ZoneInfo("America/New_York")).date()
    assert start.date() == today and start.utcoffset() is not None
    assert "due_range" not in overdue_call or overdue_call["due_range"] is None
    assert undated_call["undated"] is True
    assert undated_call["statuses"] == ["todo", "in_progress"]


@pytest.mark.asyncio
async def test_repository_rejects_conflicting_predicates_and_bad_statuses(monkeypatch):
    exploding = type("X", (), {
        "__call__": lambda self, t: self,
        "__aenter__": AsyncMock(side_effect=AssertionError("storage touched")),
    })()
    monkeypatch.setattr(repo_module, "async_transaction_scope", exploding)
    repository = repo_module.PersonalPlannerRepository()
    tenant, owner = uuid4(), uuid4()
    aware = datetime(2026, 6, 15, tzinfo=dt_timezone.utc)
    with pytest.raises(ValueError, match="mutually exclusive"):
        await repository.list_owned(
            tenant_id=tenant, owner_id=owner,
            due_range=(aware, aware), undated=True,
        )
    with pytest.raises(ValueError, match="Invalid planner status"):
        await repository.list_owned(
            tenant_id=tenant, owner_id=owner, statuses=["weird"],
        )
    with pytest.raises(ValueError, match="Invalid planner status"):
        await repository.list_owned(
            tenant_id=tenant, owner_id=owner, statuses=[],
        )


def _planner_request_today():
    user_id, tenant_id = str(uuid4()), str(uuid4())
    principal = UserData(
        user_id=user_id, tenant_id=tenant_id, roles=["user"],
        is_active=True, is_verified=True,
    )
    return ChatExecutionRequest(
        messages=[{"role": "user", "content": "do i have anything planned today?"}],
        context=ChatExecutionContext(
            user_id=user_id, tenant_id=tenant_id,
            request_id="request-ou", correlation_id="corr-ou",
            authenticated_user=principal,
        ),
        metadata={"timezone": "UTC", "timezone_source": "user_selected"},
    )


def _group_task(title, due=None, item_id=None):
    return SimpleNamespace(id=item_id or uuid4(), title=title, due_at=due)


@pytest.mark.asyncio
async def test_executor_surfaces_overdue_and_unscheduled_sections(monkeypatch):
    import ai_karen_engine.server.config as settings_module

    due = datetime(2026, 12, 20, 12, 0, tzinfo=ZoneInfo("UTC"))
    service = SimpleNamespace(
        list_presentation=AsyncMock(return_value={
            "presentation": {"data": {"tasks": [{"id": "1", "title": "Today task", "status": "todo"}]}},
            "empty": False,
        }),
        list_overdue=AsyncMock(return_value=[_group_task("Late task", due=due)]),
        list_undated=AsyncMock(return_value=[_group_task("Someday task")]),
    )
    monkeypatch.setattr(
        settings_module, "settings",
        SimpleNamespace(enable_personal_planner_read_api=True),
    )
    monkeypatch.setattr(planner_module, "PersonalPlannerService", lambda: service)
    result = await DirectCapabilityExecutor().execute(
        request=_planner_request_today(),
        decision=SimpleNamespace(intent="planner.read"),
        plan=SimpleNamespace(allowed_capabilities=["planner.read"]),
        meter=SimpleNamespace(consume_tool_call=AsyncMock(return_value=True)),
    )
    assert result.success
    assert "Found 1 planner commitments due today in UTC: Today task." in result.text
    assert "Overdue: Late task (due 2026-12-20T12:00:00+00:00)." in result.text
    assert "Unscheduled: Someday task." in result.text
    assert result.payload["overdue"][0]["title"] == "Late task"
    assert result.payload["unscheduled"][0]["title"] == "Someday task"
    assert result.payload["overdue_truncated"] is False


@pytest.mark.asyncio
async def test_executor_discloses_truncated_group_limits(monkeypatch):
    import ai_karen_engine.server.config as settings_module

    five = [_group_task(f"Old {i}") for i in range(5)]
    service = SimpleNamespace(
        list_presentation=AsyncMock(return_value={"presentation": None, "empty": True}),
        list_overdue=AsyncMock(return_value=five),
        list_undated=AsyncMock(return_value=five),
    )
    monkeypatch.setattr(
        settings_module, "settings",
        SimpleNamespace(enable_personal_planner_read_api=True),
    )
    monkeypatch.setattr(planner_module, "PersonalPlannerService", lambda: service)
    result = await DirectCapabilityExecutor().execute(
        request=_planner_request_today(),
        decision=SimpleNamespace(intent="planner.read"),
        plan=SimpleNamespace(allowed_capabilities=["planner.read"]),
        meter=SimpleNamespace(consume_tool_call=AsyncMock(return_value=True)),
    )
    assert "No planner commitments are due today in UTC." in result.text
    assert "There may be more." in result.text
    assert result.payload["overdue_truncated"] is True
    assert result.payload["unscheduled_truncated"] is True
