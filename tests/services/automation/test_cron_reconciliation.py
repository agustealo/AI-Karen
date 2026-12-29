"""Scheduled-occurrence reconciliation, truthful timestamps, and sanitized errors.

The schedule must never stall silently on a deliverable that is waiting for
review, a skipped/blocked occurrence must never overwrite `last_run_at`, raw
internal exceptions must never be persisted to or exposed through consumer
schedule surfaces, and explicit human acceptance stays required on existing
tasks.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from ai_karen_engine.api_routes.automation import cron as cron_routes
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.persistence.repositories.automation_repository import _cron_row
from ai_karen_engine.services.automation.cron_lease import CronClaimLost
from ai_karen_engine.services.automation.cron_outcomes import (
    CronEnqueueUnavailableError,
    build_cron_outcome,
    classify_cron_dispatch_exception,
)
from ai_karen_engine.services.automation.execution import (
    AutomationPrincipalUnavailable,
    AutomationTargetNotFound,
    AutomationTaskAwaitingReview,
    AutomationTaskBusy,
    review_saved_task,
)


class FakeCronRepository:
    def __init__(self) -> None:
        self.completed: list[dict] = []
        self.errors: list[dict] = []
        self.renewals = 0

    async def renew_cron_claim(self, cron_id, claim_token):
        self.renewals += 1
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
        self.completed.append({
            "cron_id": cron_id,
            "claim_token": claim_token,
            "next_run_at": next_run_at,
            "last_error": last_error,
            "executed": executed,
            "delivered": delivered,
            "execution_id": execution_id,
            "last_outcome": last_outcome,
        })
        return True

    async def record_cron_claim_error(
        self,
        cron_id,
        claim_token,
        *,
        error,
        last_outcome=None,
    ):
        self.errors.append({
            "cron_id": cron_id,
            "claim_token": claim_token,
            "error": error,
            "last_outcome": last_outcome,
        })
        return True


def _job(*, action: str = "execute", due_at: datetime | None = None):
    return {
        "id": "cron-jamaica-briefing",
        "tenant_id": str(uuid.uuid4()),
        "created_by": str(uuid.uuid4()),
        "claim_token": str(uuid.uuid4()),
        "schedule": "0 7 * * *",
        "timezone_id": "UTC",
        "action": action,
        "next_run_at": due_at or datetime(2026, 3, 2, 7, 0, tzinfo=timezone.utc),
    }


def _patch_dispatch(monkeypatch, behaviour):
    monkeypatch.setattr(cron_routes, "_dispatch_claimed_cron", lambda job: behaviour(job))


@pytest.mark.asyncio
async def test_awaiting_review_advances_schedule_without_recording_execution(monkeypatch):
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
    assert record["executed"] is False
    assert record["delivered"] is False
    assert record["last_outcome"]["status"] == "blocked"
    assert record["last_outcome"]["reason_code"] == "blocked_awaiting_review"
    assert record["last_outcome"]["target_status"] == "ReviewRequired"
    assert record["last_error"].startswith("blocked_awaiting_review:")
    assert record["next_run_at"] > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_transient_failure_is_sanitized_without_disclosing_raw_exception(monkeypatch):
    repo = FakeCronRepository()
    sensitive_secret = "psycopg2: password authentication failed for host 10.0.1.5 key=sk-secret-999"

    async def boom(job):
        raise RuntimeError(sensitive_secret)

    _patch_dispatch(monkeypatch, boom)
    await cron_routes._handle_claimed_cron_job(repo, _job(), "worker")

    assert repo.completed == []
    assert len(repo.errors) == 1
    entry = repo.errors[0]
    outcome = entry["last_outcome"]
    assert outcome["status"] == "error"
    assert outcome["reason_code"] == "scheduled_dispatch_failed"
    assert outcome["correlation_id"].startswith("cronerr_")
    for forbidden in ("RuntimeError", "psycopg2", "password", "10.0.1.5", "sk-secret-999"):
        assert forbidden not in entry["error"]
        assert forbidden not in outcome["summary"]
    assert outcome["correlation_id"] in entry["error"]


@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (AutomationTaskBusy("internal claim token abc-123"), "target_execution_in_progress"),
        (AutomationTargetNotFound("task_secret_id missing"), "target_not_found"),
        (AutomationPrincipalUnavailable("revoked user@private.internal"), "owner_authorization_unavailable"),
        (CronClaimLost("lease uuid-999 expired"), "scheduler_claim_lost"),
        (CronEnqueueUnavailableError("redis://secret:pass@10.0.0.2"), "queue_enqueue_unavailable"),
        (ValueError("unexpected SQL syntax near secret_table"), "scheduled_dispatch_failed"),
    ],
)
def test_exception_classifier_never_interpolates_exception_details(exc, expected_code):
    outcome, sanitized_error = classify_cron_dispatch_exception(exc, correlation_id="cronerr_abc123def456")
    assert outcome["reason_code"] == expected_code
    assert outcome["correlation_id"] == "cronerr_abc123def456"
    assert str(exc) not in outcome["summary"]
    assert str(exc) not in sanitized_error
    assert type(exc).__name__ not in outcome["summary"]
    assert type(exc).__name__ not in sanitized_error


@pytest.mark.asyncio
async def test_review_required_deliverable_records_execution_but_not_delivery(monkeypatch):
    repo = FakeCronRepository()

    async def delivered(job):
        return "ReviewRequired"

    _patch_dispatch(monkeypatch, delivered)
    await cron_routes._handle_claimed_cron_job(repo, _job(), "worker")

    assert len(repo.completed) == 1
    record = repo.completed[0]
    assert record["executed"] is True
    assert record["delivered"] is False
    assert record["last_error"] is None
    assert record["last_outcome"]["status"] == "awaiting_review"
    assert record["last_outcome"]["reason_code"] == "deliverable_awaiting_review"
    assert record["next_run_at"] > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_success_execution_records_both_execution_and_delivery(monkeypatch):
    repo = FakeCronRepository()

    async def succeeded(job):
        return "Success"

    _patch_dispatch(monkeypatch, succeeded)
    await cron_routes._handle_claimed_cron_job(repo, _job(), "worker")

    assert len(repo.completed) == 1
    record = repo.completed[0]
    assert record["executed"] is True
    assert record["delivered"] is True
    assert record["last_error"] is None
    assert record["last_outcome"]["status"] == "delivered"
    assert record["last_outcome"]["reason_code"] == "scheduled_execution_succeeded"


@pytest.mark.asyncio
async def test_enqueue_action_does_not_claim_execution_or_delivery(monkeypatch):
    repo = FakeCronRepository()

    async def enqueued(job):
        return "queue-item-1"

    _patch_dispatch(monkeypatch, enqueued)
    await cron_routes._handle_claimed_cron_job(repo, _job(action="enqueue"), "worker")

    assert len(repo.completed) == 1
    record = repo.completed[0]
    assert record["executed"] is False
    assert record["delivered"] is False
    assert record["last_error"] is None
    assert record["last_outcome"]["status"] == "enqueued"
    assert record["last_outcome"]["reason_code"] == "occurrence_enqueued"


def test_legacy_raw_last_error_row_is_sanitized_in_cron_row_projection():
    now = datetime(2026, 3, 2, 7, 5, tzinfo=timezone.utc)
    raw_row = {
        "cron_id": "cron-legacy-1",
        "tenant_id": str(uuid.uuid4()),
        "created_by": str(uuid.uuid4()),
        "task_name": "Daily Jamaica News Briefing",
        "schedule": "0 7 * * *",
        "timezone_id": "America/Jamaica",
        "local_time": None,
        "job_type": "Task",
        "target_id": "task-jamaica",
        "enabled": True,
        "action": "execute",
        "next_run_at": now + timedelta(days=1),
        "last_scheduled_occurrence_at": None,
        "last_run_at": now - timedelta(days=1),
        "last_successful_delivery_at": None,
        "last_error": "OperationalError: password authentication failed for host db.internal",
        "last_outcome": None,
        "claim_token": None,
        "created_at": now - timedelta(days=2),
        "updated_at": now,
    }
    projected = _cron_row(raw_row)
    for forbidden in ("OperationalError", "password", "db.internal"):
        assert forbidden not in (projected["last_error"] or "")
        assert forbidden not in projected["last_outcome"]["summary"]
        assert forbidden not in projected["current_blocker"]["summary"]
    assert projected["last_outcome"]["reason_code"] == "scheduled_dispatch_failed"
    assert projected["current_blocker"]["code"] == "scheduled_dispatch_failed"
    response = cron_routes.CronJobResponse(**projected)
    assert response.current_blocker is not None
    assert response.current_blocker.title == "Dispatch error"


@pytest.mark.asyncio
async def test_jamaica_briefing_recurring_lifecycle_preserves_timestamps_and_review(monkeypatch):
    """Verify March-style recurring lifecycle:
    1. Day 1 executes -> ReviewRequired (sets last_run_at & last_scheduled_occurrence_at, not delivery).
    2. Day 2 fires while Day 1 awaits review -> blocked, advances schedule, updates
       last_scheduled_occurrence_at ONLY, preserves Day 1 last_run_at, never auto-accepts.
    3. Owner explicitly approves Day 1 -> sets last_successful_delivery_at & clears blocker.
    """
    tenant_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())
    task_id = "task-jamaica-briefing"
    cron_id = "cron-jamaica-briefing"
    execution_id = str(uuid.uuid4())
    day1 = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 3, 2, 12, 0, tzinfo=timezone.utc)
    day3 = datetime(2026, 3, 3, 12, 0, tzinfo=timezone.utc)
    clock = [day1]

    class InMemoryLifecycleRepo:
        def __init__(self) -> None:
            self.task = {
                "id": task_id,
                "name": "Daily Jamaica News Briefing",
                "status": "Pending",
                "executionId": None,
                "created_by": owner_id,
                "tenant_id": tenant_id,
                "verificationContract": {},
                "resultReceipt": {},
            }
            self.cron = {
                "cron_id": cron_id,
                "tenant_id": tenant_id,
                "created_by": owner_id,
                "task_name": "Daily Jamaica News Briefing",
                "schedule": "0 7 * * *",
                "timezone_id": "America/Jamaica",
                "local_time": None,
                "job_type": "Task",
                "target_id": task_id,
                "enabled": True,
                "action": "execute",
                "next_run_at": day1,
                "last_scheduled_occurrence_at": None,
                "last_run_at": None,
                "last_successful_delivery_at": None,
                "last_execution_id": None,
                "last_error": None,
                "last_outcome": None,
                "claim_token": str(uuid.uuid4()),
                "created_at": day1 - timedelta(hours=1),
                "updated_at": day1 - timedelta(hours=1),
            }
            self.paused_sibling = {
                **self.cron,
                "cron_id": "cron-jamaica-paused-sibling",
                "enabled": False,
                "claim_token": None,
            }

        async def renew_cron_claim(self, cid, token):
            return cid == cron_id and token == self.cron["claim_token"]

        async def complete_cron_claim(
            self,
            cid,
            token,
            *,
            next_run_at,
            last_error=None,
            executed=True,
            delivered=False,
            execution_id=None,
            last_outcome=None,
        ):
            assert cid == cron_id and token == self.cron["claim_token"]
            self.cron["next_run_at"] = next_run_at
            self.cron["last_scheduled_occurrence_at"] = clock[0]
            if executed:
                self.cron["last_run_at"] = clock[0]
                if execution_id:
                    self.cron["last_execution_id"] = execution_id
            if delivered:
                self.cron["last_successful_delivery_at"] = clock[0]
            self.cron["last_error"] = last_error
            self.cron["last_outcome"] = last_outcome
            self.cron["claim_token"] = None
            self.cron["updated_at"] = clock[0]
            return True

        async def get_task(self, tid, ten_id, *, created_by):
            if tid == task_id and ten_id == tenant_id and created_by == owner_id:
                return dict(self.task)
            return None

        async def review_task(self, tid, ten_id, *, user_id, execution_id, decision, note):
            assert tid == task_id and decision == "approve"
            self.task["status"] = "Success"
            self.task["reviewedAt"] = clock[0].isoformat()
            return dict(self.task)

        async def sync_cron_after_task_review(
            self, tid, ten_id, *, created_by, cron_id: str, execution_id: str, decision: str,
        ):
            assert tid == task_id and ten_id == tenant_id and created_by == owner_id
            updated = 0
            for row in (self.cron, self.paused_sibling):
                if row["cron_id"] == cron_id and row["last_execution_id"] == execution_id:
                    if decision == "approve":
                        row["last_successful_delivery_at"] = clock[0]
                        row["last_outcome"] = build_cron_outcome(
                            "deliverable_reviewed_and_approved",
                            target_status="Success",
                            recorded_at=clock[0],
                        )
                        row["last_error"] = None
                    updated += 1
            return updated

    repo = InMemoryLifecycleRepo()

    async def dispatch(job):
        if repo.task["status"] == "ReviewRequired":
            raise AutomationTaskAwaitingReview(
                "The previous deliverable is awaiting review; no new occurrence was started"
            )
        repo.task["status"] = "ReviewRequired"
        repo.task["executionId"] = execution_id
        repo.task["resultReceipt"] = {
            "answer_text": "Jamaica daily news briefing summary for March 1.",
            "answer_truncated": False,
            "source_refs_truncated": False,
            "artifact_count": 0,
            "attachment_count": 0,
            "source_count": 0,
            "sources": [],
            "scheduled_cron_id": cron_id,
        }
        return cron_routes._DispatchReceipt("ReviewRequired", execution_id=execution_id)

    next_runs = iter([day2, day3])
    monkeypatch.setattr(cron_routes, "_dispatch_claimed_cron", dispatch)
    monkeypatch.setattr(cron_routes, "next_cron_run", lambda *args, **kwargs: next(next_runs))

    # Day 1 occurrence executes -> ReviewRequired
    await cron_routes._handle_claimed_cron_job(repo, _cron_row(repo.cron), "worker-1")
    after_day1 = cron_routes.CronJobResponse(**_cron_row(repo.cron))
    assert after_day1.last_scheduled_occurrence_at == day1
    assert after_day1.last_run_at == day1
    assert after_day1.last_execution_id == execution_id
    assert after_day1.last_successful_delivery_at is None
    assert after_day1.current_blocker is not None
    assert after_day1.current_blocker.code == "deliverable_awaiting_review"
    assert after_day1.current_blocker.recommended_action == "review_deliverable"
    assert repo.task["status"] == "ReviewRequired"

    # Day 2 occurrence fires while Day 1 is still awaiting review -> blocked & skipped
    clock[0] = day2
    repo.cron["claim_token"] = str(uuid.uuid4())
    await cron_routes._handle_claimed_cron_job(repo, _cron_row(repo.cron), "worker-1")
    after_day2 = cron_routes.CronJobResponse(**_cron_row(repo.cron))
    assert after_day2.last_scheduled_occurrence_at == day2
    assert after_day2.last_run_at == day1  # CRITICAL: NOT overwritten by Day 2 skip!
    assert after_day2.last_execution_id == execution_id  # Preserved across skip!
    assert after_day2.last_successful_delivery_at is None
    assert after_day2.nextRun == day3.isoformat()
    assert after_day2.current_blocker is not None
    assert after_day2.current_blocker.code == "blocked_awaiting_review"
    assert after_day2.current_blocker.title == "Awaiting your review"
    assert after_day2.current_blocker.recommended_action == "review_deliverable"
    assert repo.task["status"] == "ReviewRequired"  # Explicit human acceptance preserved!

    # Owner reviews and approves Day 1 briefing -> delivery timestamp set ONLY on originating schedule
    approval_time = day2 + timedelta(hours=2)
    clock[0] = approval_time
    owner = UserData(
        user_id=owner_id,
        tenant_id=tenant_id,
        email="owner@example.com",
        roles=["user"],
        is_active=True,
        is_verified=True,
    )
    reviewed = await review_saved_task(
        task_id,
        user=owner,
        execution_id=execution_id,
        decision="approve",
        repository=repo,
    )
    assert reviewed["status"] == "Success"

    after_review = cron_routes.CronJobResponse(**_cron_row(repo.cron))
    assert after_review.last_run_at == day1
    assert after_review.last_scheduled_occurrence_at == day2
    assert after_review.last_successful_delivery_at == approval_time
    assert after_review.current_blocker is None
    assert after_review.last_error is None
    assert after_review.last_outcome is not None
    assert after_review.last_outcome.reason_code == "deliverable_reviewed_and_approved"

    # Paused / never-run sibling schedule targeting the same task must NEVER receive delivery evidence.
    sibling_after_review = cron_routes.CronJobResponse(**_cron_row(repo.paused_sibling))
    assert sibling_after_review.last_run_at is None
    assert sibling_after_review.last_successful_delivery_at is None
    assert sibling_after_review.last_execution_id is None


@pytest.mark.asyncio
async def test_manual_task_review_never_stamps_schedule_delivery():
    """Approving a manually executed task must never call sync_cron_after_task_review."""
    tenant_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())
    execution_id = str(uuid.uuid4())
    sync_calls: list[dict] = []

    class ManualReviewRepo:
        async def get_task(self, tid, ten_id, *, created_by):
            return {
                "id": tid,
                "created_by": owner_id,
                "tenant_id": tenant_id,
                "status": "ReviewRequired",
                "executionId": execution_id,
                "verificationContract": {},
                "resultReceipt": {
                    "answer_text": "Manual task execution result.",
                    "answer_truncated": False,
                    "source_refs_truncated": False,
                    "artifact_count": 0,
                    "attachment_count": 0,
                    "source_count": 0,
                    "sources": [],
                },
            }

        async def review_task(self, tid, ten_id, *, user_id, execution_id, decision, note):
            return {"id": tid, "status": "Success"}

        async def sync_cron_after_task_review(self, *args, **kwargs):
            sync_calls.append({"args": args, "kwargs": kwargs})
            return 1

    owner = UserData(
        user_id=owner_id,
        tenant_id=tenant_id,
        email="owner@example.com",
        roles=["user"],
        is_active=True,
        is_verified=True,
    )
    reviewed = await review_saved_task(
        "task-manual-1",
        user=owner,
        execution_id=execution_id,
        decision="approve",
        repository=ManualReviewRepo(),
    )
    assert reviewed["status"] == "Success"
    assert sync_calls == []


@pytest.mark.asyncio
async def test_queued_cron_execution_reconciles_without_overwriting_newer_occurrence(monkeypatch):
    """Queued schedules reconcile execution & delivery when the worker finishes,
    and a late worker for an older occurrence cannot overwrite a newer occurrence's outcome."""
    import asyncio
    from ai_karen_engine.services.automation.execution import scheduled_occurrence_key
    from ai_karen_engine.services.database.repositories.base import RepositoryResult
    from ai_karen_engine.services.database.repositories.queue_client import QueueItem

    tenant_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())
    cron_id = "cron-queued-1"
    due_1 = datetime(2026, 3, 1, 7, 0, tzinfo=timezone.utc)
    due_2 = datetime(2026, 3, 2, 7, 0, tzinfo=timezone.utc)
    occ_1 = scheduled_occurrence_key(tenant_id=tenant_id, owner_id=owner_id, source_id=cron_id, due_at=due_1)
    occ_2 = scheduled_occurrence_key(tenant_id=tenant_id, owner_id=owner_id, source_id=cron_id, due_at=due_2)
    exec_1 = str(uuid.uuid4())

    cron_row = {
        "cron_id": cron_id,
        "tenant_id": tenant_id,
        "created_by": owner_id,
        "task_name": "Queued Job",
        "schedule": "0 7 * * *",
        "timezone_id": "UTC",
        "local_time": None,
        "job_type": "Job",
        "target_id": "job-1",
        "enabled": True,
        "action": "enqueue",
        "next_run_at": due_2,
        "last_scheduled_occurrence_at": due_1,
        "last_run_at": None,
        "last_successful_delivery_at": None,
        "last_execution_id": None,
        "last_error": None,
        "last_outcome": build_cron_outcome("occurrence_enqueued", correlation_id=f"automation:{occ_1}"),
        "claim_token": None,
        "created_at": due_1,
        "updated_at": due_1,
    }

    class QueuedReconcileRepo:
        async def reconcile_queued_cron_outcome(
            self,
            cid,
            ten_id,
            *,
            created_by,
            correlation_id,
            executed,
            delivered,
            execution_id=None,
            last_outcome=None,
            last_error=None,
        ):
            assert (cid, ten_id, created_by) == (cron_id, tenant_id, owner_id)
            matches_current = (cron_row["last_outcome"] or {}).get("correlation_id") == correlation_id
            now = datetime.now(timezone.utc)
            if executed:
                cron_row["last_run_at"] = max(cron_row["last_run_at"], now) if cron_row["last_run_at"] else now
                if execution_id:
                    cron_row["last_execution_id"] = execution_id
            if delivered:
                cron_row["last_successful_delivery_at"] = (
                    max(cron_row["last_successful_delivery_at"], now)
                    if cron_row["last_successful_delivery_at"]
                    else now
                )
            if matches_current:
                cron_row["last_outcome"] = last_outcome
                cron_row["last_error"] = last_error
            return bool(executed or delivered or matches_current)

    item_1 = QueueItem(
        id=f"cron-occurrence:{occ_1}",
        queue="automation",
        tenant_id=tenant_id,
        claim_token=str(uuid.uuid4()),
        created_at=due_1,
        available_at=due_1,
        payload={
            "cron_id": cron_id,
            "tenant_id": tenant_id,
            "created_by": owner_id,
            "job_type": "Job",
            "target_id": "job-1",
            "due_at": due_1.isoformat(),
            "occurrence_key": str(occ_1),
        },
    )

    class OneShotQueue:
        def __init__(self, items):
            self._items = list(items)

        async def dequeue(self, queue, worker_id):
            if not self._items:
                raise asyncio.CancelledError()
            return RepositoryResult(success=True, data=self._items.pop(0))

        async def renew_claim(self, queue, item_id, claim_token=None):
            return RepositoryResult(success=True, data=True)

        async def ack(self, queue, item_id, claim_token=None):
            return RepositoryResult(success=True, data=True)

        async def nack(self, queue, item_id, error, claim_token=None):
            return RepositoryResult(success=True, data=True)

    repo = QueuedReconcileRepo()
    monkeypatch.setattr(cron_routes, "get_automation_repository", lambda: repo)
    monkeypatch.setattr(cron_routes, "get_queue_client", lambda: OneShotQueue([item_1]))

    async def resolve(*, user_id, tenant_id):
        return UserData(user_id=user_id, tenant_id=tenant_id, roles=["user"])

    async def execute_success(**kwargs):
        return {"target_type": "Job", "target_id": "job-1", "status": "Success", "execution_id": exec_1}

    monkeypatch.setattr(cron_routes, "resolve_scheduled_principal", resolve)
    monkeypatch.setattr(cron_routes, "execute_automation_target", execute_success)

    with pytest.raises(asyncio.CancelledError):
        await cron_routes._queue_worker_loop()

    # Normal queued completion updates execution, delivery, execution_id, and outcome.
    assert cron_row["last_run_at"] is not None
    assert cron_row["last_successful_delivery_at"] is not None
    assert cron_row["last_execution_id"] == exec_1
    assert cron_row["last_outcome"]["reason_code"] == "scheduled_execution_succeeded"

    # Under continuous backlog: occurrence 2 was enqueued while an earlier run had
    # already recorded older non-null execution/delivery timestamps, then a
    # subsequent queued run for occurrence 1 completes successfully.
    earlier = due_1 - timedelta(hours=1)
    cron_row["last_run_at"] = earlier
    cron_row["last_successful_delivery_at"] = earlier
    newer_outcome = build_cron_outcome("occurrence_enqueued", correlation_id=f"automation:{occ_2}")
    cron_row["last_outcome"] = newer_outcome
    cron_row["last_error"] = None

    await cron_routes._reconcile_queued_cron_outcome(
        item_1,
        reason_code="scheduled_execution_succeeded",
        executed=True,
        delivered=True,
        target_status="Success",
        execution_id=exec_1,
    )
    # Execution and delivery timestamps advance even though occurrence 2 was already enqueued,
    # while occurrence 2's newer outcome & error remain untouched!
    assert cron_row["last_run_at"] > earlier
    assert cron_row["last_successful_delivery_at"] > earlier
    assert cron_row["last_outcome"] == newer_outcome
    assert cron_row["last_error"] is None


@pytest.mark.asyncio
async def test_early_review_before_cron_completion_is_preserved(monkeypatch):
    """If an owner approves a scheduled task after complete_task commits but
    before complete_cron_claim records last_execution_id, the committed approval
    and delivery timestamp must survive complete_cron_claim."""
    tenant_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())
    task_id = "task-early-review"
    cron_id = "cron-early-review"
    execution_id = str(uuid.uuid4())
    day1 = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 3, 2, 12, 0, tzinfo=timezone.utc)

    task_row = {
        "id": task_id,
        "created_by": owner_id,
        "tenant_id": tenant_id,
        "status": "ReviewRequired",
        "executionId": execution_id,
        "verificationContract": {},
        "resultReceipt": {
            "answer_text": "Early reviewed deliverable.",
            "answer_truncated": False,
            "source_refs_truncated": False,
            "artifact_count": 0,
            "attachment_count": 0,
            "source_count": 0,
            "sources": [],
            "scheduled_cron_id": cron_id,
        },
    }
    cron_row = {
        "cron_id": cron_id,
        "tenant_id": tenant_id,
        "created_by": owner_id,
        "task_name": "Early Review Schedule",
        "schedule": "0 7 * * *",
        "timezone_id": "UTC",
        "local_time": None,
        "job_type": "Task",
        "target_id": task_id,
        "enabled": True,
        "action": "execute",
        "next_run_at": day1,
        "last_scheduled_occurrence_at": None,
        "last_run_at": None,
        "last_successful_delivery_at": None,
        "last_execution_id": None,
        "last_error": None,
        "last_outcome": None,
        "claim_token": str(uuid.uuid4()),
        "created_at": day1,
        "updated_at": day1,
    }

    class RaceRepo:
        async def renew_cron_claim(self, cid, token):
            return True

        async def get_task(self, tid, ten_id, *, created_by):
            return dict(task_row)

        async def review_task(self, tid, ten_id, *, user_id, execution_id, decision, note):
            task_row["status"] = "Success"
            return dict(task_row)

        async def sync_cron_after_task_review(
            self, tid, ten_id, *, created_by, cron_id: str, execution_id: str, decision: str,
        ):
            # Matches via durable automation_tasks provenance even while cron_row["last_execution_id"] is None!
            provenance_ok = (
                task_row["executionId"] == execution_id
                and task_row["resultReceipt"].get("scheduled_cron_id") == cron_id
            )
            if cron_row["cron_id"] == cron_id and (
                cron_row["last_execution_id"] == execution_id or provenance_ok
            ):
                cron_row["last_run_at"] = cron_row["last_run_at"] or day1
                cron_row["last_execution_id"] = execution_id
                cron_row["last_successful_delivery_at"] = day1 + timedelta(seconds=5)
                cron_row["last_outcome"] = build_cron_outcome(
                    "deliverable_reviewed_and_approved",
                    target_status="Success",
                )
                cron_row["last_error"] = None
                return 1
            return 0

        async def complete_cron_claim(
            self,
            cid,
            token,
            *,
            next_run_at,
            last_error=None,
            executed=True,
            delivered=False,
            execution_id=None,
            last_outcome=None,
        ):
            cron_row["next_run_at"] = next_run_at
            cron_row["last_scheduled_occurrence_at"] = day1 + timedelta(seconds=6)
            if executed:
                cron_row["last_run_at"] = day1 + timedelta(seconds=6)
                if execution_id:
                    cron_row["last_execution_id"] = execution_id
            preserve_reviewed = (
                executed
                and execution_id
                and cron_row["last_execution_id"] == execution_id
                and (last_outcome or {}).get("reason_code") == "deliverable_awaiting_review"
                and (cron_row["last_outcome"] or {}).get("reason_code")
                in {"deliverable_reviewed_and_approved", "deliverable_reviewed_and_rejected"}
            )
            if not preserve_reviewed:
                cron_row["last_outcome"] = last_outcome
                cron_row["last_error"] = last_error
            cron_row["claim_token"] = None
            return True

    repo = RaceRepo()
    owner = UserData(
        user_id=owner_id,
        tenant_id=tenant_id,
        email="owner@example.com",
        roles=["user"],
        is_active=True,
        is_verified=True,
    )

    async def dispatch_with_interleaved_review(job):
        # Owner reviews immediately after complete_task commits, before complete_cron_claim runs!
        await review_saved_task(
            task_id, user=owner, execution_id=execution_id, decision="approve", repository=repo,
        )
        return cron_routes._DispatchReceipt("ReviewRequired", execution_id=execution_id)

    monkeypatch.setattr(cron_routes, "_dispatch_claimed_cron", dispatch_with_interleaved_review)
    monkeypatch.setattr(cron_routes, "next_cron_run", lambda *args, **kwargs: day2)

    await cron_routes._handle_claimed_cron_job(repo, _cron_row(cron_row), "worker-1")
    final_view = cron_routes.CronJobResponse(**_cron_row(cron_row))
    assert final_view.last_execution_id == execution_id
    assert final_view.last_successful_delivery_at is not None
    assert final_view.last_outcome is not None
    assert final_view.last_outcome.reason_code == "deliverable_reviewed_and_approved"
    assert final_view.current_blocker is None
