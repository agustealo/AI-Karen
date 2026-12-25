"""KAS-UX-02: Revision-protected in-place job editing & schedule continuity."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.automation.jobs import router as jobs_router
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.extensions.automation.native_providers import KarenNativeWorkflowProvider
from ai_karen_engine.persistence.repositories.automation_repository import (
    JobRevisionConflictError,
    compute_job_revision,
)
from ai_karen_engine.services.job_service import JobNotFoundError, JobService, get_job_service


def _user() -> UserData:
    return UserData(
        user_id="11111111-1111-1111-1111-111111111111",
        username="klocal",
        email="klocal@example.invalid",
        roles=["admin", "user"],
        tenant_id="22222222-2222-2222-2222-222222222222",
        is_active=True,
        is_verified=True,
    )


def test_compute_job_revision_is_deterministic_and_sensitive_to_edits():
    base = {
        "updated_at": datetime(2026, 12, 25, 1, 0, 0, tzinfo=timezone.utc),
        "name": "Briefing",
        "description": "Daily",
        "tasks": [{"task_id": "t1", "instructions": ""}],
        "trigger": "Manual Run",
    }
    rev1 = compute_job_revision(base)
    rev2 = compute_job_revision({**base, "name": "Briefing v2"})
    assert rev1 == compute_job_revision(base)
    assert rev1 != rev2


@pytest.mark.asyncio
async def test_job_service_update_job_enforces_revision_and_preserves_id():
    repo = MagicMock()
    repo.get_task = AsyncMock(
        return_value={
            "id": "t1",
            "name": "Research",
            "primaryAgent": "research",
            "requiresHumanReview": False,
        }
    )
    now = datetime(2026, 12, 25, 2, 0, 0, tzinfo=timezone.utc)
    updated_row = {
        "id": "job_abc123",
        "name": "Updated Briefing",
        "description": "Updated desc",
        "tasks": [{"task_id": "t1", "instructions": "Be concise"}],
        "trigger": "Manual Run",
        "status": "Pending",
        "created_at": now,
        "updated_at": now,
        "revision": "newrev999",
        "last_results": [],
    }
    repo.update_job = AsyncMock(return_value=updated_row)

    service = JobService(repository=repo)
    service._assert_legacy_cutover = MagicMock()
    result = await service.update_job(
        "job_abc123",
        {
            "name": "Updated Briefing",
            "description": "Updated desc",
            "tasks": [{"task_id": "t1", "instructions": "Be concise"}],
        },
        expected_revision="oldrev111",
        user_context=_user(),
    )
    assert result["id"] == "job_abc123"
    assert result["revision"] == "newrev999"
    repo.update_job.assert_awaited_once()

    provider = KarenNativeWorkflowProvider(job_service=service, task_service=MagicMock())
    assert provider.capabilities().supports_edit is True


def test_put_job_route_returns_409_on_conflict_and_404_when_missing():
    app = FastAPI()
    app.include_router(jobs_router, prefix="/api")
    app.dependency_overrides[get_current_user] = _user

    mock_service = MagicMock()
    mock_service.update_job = AsyncMock(
        side_effect=JobRevisionConflictError("Job was modified elsewhere; reload before saving")
    )
    app.dependency_overrides[get_job_service] = lambda: mock_service

    client = TestClient(app)
    conflict = client.put(
        "/api/automation/jobs/job-1",
        json={
            "name": "Updated",
            "description": "Desc",
            "tasks": [{"task_id": "t1"}],
            "expected_revision": "stale-rev",
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "job_revision_conflict"

    mock_service.update_job = AsyncMock(side_effect=JobNotFoundError("Job not found"))
    missing = client.put(
        "/api/automation/jobs/job-missing",
        json={
            "name": "Updated",
            "description": "Desc",
            "tasks": [{"task_id": "t1"}],
            "expected_revision": "rev-1",
        },
    )
    assert missing.status_code == 404
