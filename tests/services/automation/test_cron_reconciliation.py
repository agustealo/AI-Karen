"""Scheduled-occurrence reconciliation: blocked vs transient vs success.

The schedule must never stall silently on a deliverable that is waiting for
review, and a transient admission failure must remain visible without being
mistaken for a terminal occurrence outcome.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from ai_karen_engine.api_routes.automation import cron as cron_routes
from ai_karen_engine.services.automation.execution import AutomationTaskAwaitingReview


class FakeCronRepository:
    def __init__(self) -> None:
        self.completed: list[dict] = []
        self.errors: list[dict] = []
        self.renewals = 0

    async def renew_cron_claim(self, cron_id, claim_token):
        self.renewals += 1
        return True

    async def complete_cron_claim(self, cron_id, claim_token, *, next_run_at, last_error=None):
        self.completed.append({
            "cron_id": cron_id, "claim_token": claim_token,
            "next_run_at": next_run_at, "last_error": last_error,
        })
        return True

    async def record_cron_claim_error(self, cron_id, claim_token, *, error):
        self.errors.append({"cron_id": cron_id, "claim_token": claim_token, "error": error})
        return True


def _job():
    return {
        "id": "cron-a",
        "tenant_id": "tenant-a",
        "claim_token": str(uuid.uuid4()),
        "schedule": "0 7 * * *",
        "timezone_id": "UTC",
        "action": "execute",
    }


def _patch_dispatch(monkeypatch, behaviour):
    monkeypatch.setattr(cron_routes, "_dispatch_claimed_cron", lambda job: behaviour(job))


@pytest.mark.asyncio
async def test_awaiting_review_advances_schedule_and_records_block(monkeypatch):
    repo = FakeCronRepository()

    async def blocked(job):
        raise AutomationTaskAwaitingReview(
            "The previous deliverable is awaiting review; no new occurrence was started"
        )

    _patch_dispatch(monkeypatch, blocked)
    await cron_routes._handle_claimed_cron_job(repo, _job(), "worker")

    assert repo.errors == []
    assert len(repo.completed) == 1
    record = repo.completed[0]
    assert record["last_error"].startswith("blocked: awaiting review")
    assert record["next_run_at"] > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_transient_failure_is_recorded_without_advancing(monkeypatch):
    repo = FakeCronRepository()

    async def boom(job):
        raise RuntimeError("queue unavailable")

    _patch_dispatch(monkeypatch, boom)
    await cron_routes._handle_claimed_cron_job(repo, _job(), "worker")

    assert repo.completed == []
    assert len(repo.errors) == 1
    assert repo.errors[0]["error"].startswith("RuntimeError: queue unavailable")


@pytest.mark.asyncio
async def test_review_required_deliverable_is_not_reported_as_failure(monkeypatch):
    repo = FakeCronRepository()

    async def delivered(job):
        return "ReviewRequired"

    _patch_dispatch(monkeypatch, delivered)
    await cron_routes._handle_claimed_cron_job(repo, _job(), "worker")

    assert len(repo.completed) == 1
    assert repo.completed[0]["last_error"] is None
    assert repo.completed[0]["next_run_at"] > datetime.now(timezone.utc)
