from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta
from ai_karen_engine.services.automation.execution import scheduled_occurrence_key

import pytest

from ai_karen_engine.services.automation.cron_lease import (
    CronClaimLost,
    run_with_cron_claim_heartbeat,
)


class FakeCronRepository:
    def __init__(self, renewals: list[bool]) -> None:
        self.renewals = list(renewals)
        self.calls = 0

    async def renew_cron_claim(self, cron_id, claim_token):
        self.calls += 1
        assert cron_id == "cron-a"
        assert claim_token == "claim-a"
        if self.renewals:
            return self.renewals.pop(0)
        return True


def _job():
    return {"id": "cron-a", "claim_token": "claim-a"}


@pytest.mark.asyncio
async def test_long_cron_dispatch_renews_claim_until_completion():
    repo = FakeCronRepository([True])

    async def work():
        await asyncio.sleep(0.02)
        return "done"

    result = await run_with_cron_claim_heartbeat(
        repo,
        _job(),
        work(),
        heartbeat_seconds=0.005,
    )

    assert result == "done"
    assert repo.calls >= 1


@pytest.mark.asyncio
async def test_lost_cron_claim_cancels_dispatch():
    repo = FakeCronRepository([False])
    cancelled = asyncio.Event()

    async def work():
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.set()

    with pytest.raises(CronClaimLost):
        await run_with_cron_claim_heartbeat(
            repo,
            _job(),
            work(),
            heartbeat_seconds=0.001,
        )

    assert repo.calls == 1
    assert cancelled.is_set()


def _claimed_task(*, action: str = "execute") -> dict:
    return {
        "id": "cron-a",
        "claim_token": "claim-a",
        "tenant_id": "tenant-a",
        "created_by": "owner-a",
        "type": "Task",
        "targetId": "task-a",
        "action": action,
        "next_run_at": datetime(2026, 12, 3, 12, tzinfo=timezone.utc),
    }


@pytest.mark.asyncio
async def test_claimed_cron_dispatch_uses_fresh_owner_principal(monkeypatch):
    """A claimed schedule cannot execute under an inferred or client principal."""
    from ai_karen_engine.api_routes.automation import cron

    calls = []

    async def resolve(*, user_id, tenant_id):
        calls.append(("principal", user_id, tenant_id))
        return {"user_id": user_id, "tenant_id": tenant_id}

    async def execute(*, job_type, target_id, user, source_id, occurrence_key, source_claim):
        assert (source_claim.kind, source_claim.row_id, source_claim.claim_token) == ("cron", "cron-a", "claim-a")
        calls.append(("execute", job_type, target_id, user, source_id, occurrence_key))
        return {"target_type": "Task", "target_id": target_id, "status": "ReviewRequired"}

    monkeypatch.setattr(cron, "resolve_scheduled_principal", resolve)
    monkeypatch.setattr(cron, "execute_automation_target", execute)

    result = await cron._dispatch_claimed_cron(_claimed_task())

    assert result == "ReviewRequired"
    assert calls == [
        ("principal", "owner-a", "tenant-a"),
        (
            "execute",
            "Task",
            "task-a",
            {"user_id": "owner-a", "tenant_id": "tenant-a"},
            "cron-a",
            scheduled_occurrence_key(tenant_id="tenant-a", owner_id="owner-a",
                source_id="cron-a", due_at=_claimed_task()["next_run_at"]),
        ),
    ]


@pytest.mark.asyncio
async def test_claimed_cron_fails_closed_when_fresh_owner_is_unavailable(monkeypatch):
    """A revoked or missing user cannot be replaced with a fabricated principal."""
    from ai_karen_engine.api_routes.automation import cron

    attempted = []

    async def unavailable(*, user_id, tenant_id):
        attempted.append(("principal", user_id, tenant_id))
        raise PermissionError("principal unavailable")

    async def forbidden_execution(**kwargs):
        attempted.append(("execute", kwargs))
        raise AssertionError("Task must not execute without a principal")

    monkeypatch.setattr(cron, "resolve_scheduled_principal", unavailable)
    monkeypatch.setattr(cron, "execute_automation_target", forbidden_execution)

    with pytest.raises(PermissionError, match="principal unavailable"):
        await cron._dispatch_claimed_cron(_claimed_task())

    assert attempted == [("principal", "owner-a", "tenant-a")]


@pytest.mark.asyncio
async def test_claimed_cron_enqueue_requires_durable_queue_receipt(monkeypatch):
    """A rejected enqueue is not a successful scheduled execution."""
    from ai_karen_engine.api_routes.automation import cron

    queued = []
    principal = object()

    async def resolve(**kwargs):
        assert kwargs == {"user_id": "owner-a", "tenant_id": "tenant-a"}
        return principal

    async def unavailable_queue(*, source_claim, user, occurrence_key):
        assert user is principal
        assert (source_claim.kind, source_claim.row_id, source_claim.claim_token) == ("cron", "cron-a", "claim-a")
        queued.append(occurrence_key)
        return None

    monkeypatch.setattr(cron, "enqueue_claimed_cron_occurrence", unavailable_queue)
    monkeypatch.setattr(cron, "resolve_scheduled_principal", resolve)
    with pytest.raises(RuntimeError, match="Durable queue enqueue failed"):
        await cron._dispatch_claimed_cron(_claimed_task(action="enqueue"))
    assert queued == [scheduled_occurrence_key(
        tenant_id="tenant-a", owner_id="owner-a", source_id="cron-a",
        due_at=_claimed_task()["next_run_at"],
    )]


@pytest.mark.asyncio
async def test_claimed_cron_enqueue_returns_only_provider_receipt(monkeypatch):
    from ai_karen_engine.api_routes.automation import cron

    principal = object()
    async def resolve(**kwargs):
        return principal

    async def durable_queue(*, source_claim, user, occurrence_key):
        assert user is principal
        assert source_claim.row_id == "cron-a"
        assert occurrence_key.version == 5
        return "queue-receipt-1"

    monkeypatch.setattr(cron, "resolve_scheduled_principal", resolve)
    monkeypatch.setattr(cron, "enqueue_claimed_cron_occurrence", durable_queue)
    assert await cron._dispatch_claimed_cron(_claimed_task(action="enqueue")) == "queue-receipt-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [
    "cancelled", "failure", "success", "enqueue_failure", "terminal_failure",
    "terminal_rejection", "unproven_result", "missing_enqueue_receipt",
])
async def test_cron_worker_interruption_preserves_due_occurrence(monkeypatch, outcome):
    """Cancellation leaves a fenced due claim for lease-expiry recovery."""
    from datetime import datetime, timezone

    from ai_karen_engine.api_routes.automation import cron

    due = {
        **_claimed_task(action="enqueue" if outcome in {"enqueue_failure", "missing_enqueue_receipt"} else "execute"),
        "schedule": "0 7 * * *",
        "timezone_id": "America/Detroit",
    }
    next_instant = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
    calls = []

    class OneShotRepository:
        async def claim_due_cron_jobs(self, worker_id, *, limit):
            assert limit == 1
            calls.append("claim")
            if calls.count("claim") > 1:
                raise asyncio.CancelledError()
            return [due]

        async def renew_cron_claim(self, cron_id, claim_token):
            assert (cron_id, claim_token) == ("cron-a", "claim-a")
            return True

        async def complete_cron_claim(
            self,
            cron_id,
            claim_token,
            *,
            next_run_at,
            last_error=None,
            executed=True,
            delivered=False,
            execution_id=None,
            last_outcome=None,
        ):
            calls.append((
                "complete", cron_id, claim_token, next_run_at, last_error,
                executed, delivered, last_outcome,
            ))
            return True

        async def record_cron_claim_error(
            self, cron_id, claim_token, *, error, last_outcome=None,
        ):
            calls.append(("error", cron_id, claim_token, error, last_outcome))
            return True

    async def dispatch(job):
        assert job is due
        calls.append("dispatch")
        if outcome == "cancelled":
            raise asyncio.CancelledError()
        if outcome in ("failure", "enqueue_failure"):
            raise RuntimeError("dispatch failed")
        return {
            "success": "ReviewRequired",
            "terminal_failure": "Failed",
            "terminal_rejection": "Rejected",
            "unproven_result": "Running",
            "missing_enqueue_receipt": None,
        }[outcome]

    def resolve_next(schedule, *, now, timezone_id):
        assert schedule == "0 7 * * *"
        assert timezone_id == "America/Detroit"
        assert now.tzinfo is not None
        calls.append("next_run")
        return next_instant

    monkeypatch.setattr(cron, "get_automation_repository", OneShotRepository)
    monkeypatch.setattr(cron, "_dispatch_claimed_cron", dispatch)
    monkeypatch.setattr(cron, "next_cron_run", resolve_next)

    with pytest.raises(asyncio.CancelledError):
        await cron._cron_executor_loop()

    assert calls[:2] == ["claim", "dispatch"]
    completions = [
        entry for entry in calls if isinstance(entry, tuple) and entry[0] == "complete"
    ]
    recorded_errors = [
        entry for entry in calls if isinstance(entry, tuple) and entry[0] == "error"
    ]
    if outcome == "cancelled":
        # The existing lease expires; the original due timestamp stays due.
        assert calls == ["claim", "dispatch"]
        assert completions == []
    elif outcome in {"enqueue_failure", "failure"}:
        assert completions == []
        assert len(recorded_errors) == 1
        assert "dispatch failed" not in recorded_errors[0][3]
        assert recorded_errors[0][4]["reason_code"] == "scheduled_dispatch_failed"
    elif outcome in {"unproven_result", "missing_enqueue_receipt"}:
        assert calls == ["claim", "dispatch", "claim"]
        assert completions == []
    else:
        assert len(completions) == 1
        receipt = completions[0]
        assert receipt[1:4] == ("cron-a", "claim-a", next_instant)
        assert receipt[5] is True  # executed
        assert receipt[6] is False  # delivered (none of these outcomes is Success)
        if outcome == "terminal_failure":
            assert receipt[4] == "scheduled_target_failed"
        elif outcome == "terminal_rejection":
            assert receipt[4] == "scheduled_target_rejected"
        else:
            assert receipt[4] is None
        assert calls[-1] == "claim"



def test_occurrence_identity_ignores_lease_rotation_and_timezone_rendering():
    job = _claimed_task()
    def key(row):
        return scheduled_occurrence_key(
            tenant_id=row["tenant_id"], owner_id=row["created_by"],
            source_id=row["id"], due_at=row["next_run_at"],
        )
    original = key(job)
    assert original.version == 5
    assert original == key({**job, "claim_token": "another-worker"})
    assert original == key({**job, "next_run_at": job["next_run_at"].astimezone(
        timezone(timedelta(hours=-5)),
    )})
    assert original != key({**job, "next_run_at": job["next_run_at"] + timedelta(days=1)})
    assert original != key({**job, "created_by": "other-owner"})
    assert original != key({**job, "tenant_id": "other-tenant"})
    with pytest.raises(ValueError, match="timezone-aware"):
        key({**job, "next_run_at": job["next_run_at"].replace(tzinfo=None)})
