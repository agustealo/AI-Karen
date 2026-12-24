"""Duplicate ACTIVE schedule prevention (service guard + canonical errors)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.automation.definitions import (
    AutomationDefinitionError,
    AutomationDefinitionService,
)


class FakeDefinitionsRepository:
    def __init__(self, existing: str | None = None) -> None:
        self.existing = existing
        self.created: list[dict] = []

    async def get_task(self, task_id, tenant_id, *, created_by=None):
        return {"id": task_id, "status": "Pending"}

    async def find_equivalent_cron(
        self, tenant_id, *, created_by, job_type, target_id, action, schedule, timezone_id,
    ):
        return self.existing

    async def create_cron(self, *, tenant_id, created_by, record, next_run_at):
        self.created.append(dict(record))
        return {
            **record,
            "nextRun": next_run_at.isoformat(),
            "next_run_at": next_run_at,
            "last_run_at": None,
            "last_error": None,
            "created_at": datetime.now(timezone.utc),
        }


def _user() -> UserData:
    return UserData(user_id=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), roles=["user"])


def _payload() -> dict:
    return {
        "taskName": "Daily Jamaica briefing",
        "schedule": "0 7 * * *",
        "timezone_id": "UTC",
        "type": "Task",
        "targetId": "task-a",
        "action": "execute",
    }


@pytest.mark.asyncio
async def test_equivalent_active_schedule_is_refused():
    repo = FakeDefinitionsRepository(existing="cron-existing")
    service = AutomationDefinitionService(repository=repo)

    with pytest.raises(AutomationDefinitionError, match="equivalent active schedule"):
        await service.create_cron(_payload(), user=_user())
    assert repo.created == []


@pytest.mark.asyncio
async def test_distinct_schedule_is_registered():
    repo = FakeDefinitionsRepository(existing=None)
    service = AutomationDefinitionService(repository=repo)

    created = await service.create_cron(_payload(), user=_user())
    assert created["taskName"] == "Daily Jamaica briefing"
    assert len(repo.created) == 1
    assert repo.created[0]["schedule"] == "0 7 * * *"
