"""Thin API ingress plus durable scheduler workers for automation cron jobs."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.persistence.repositories.automation_repository import (
    get_automation_repository,
)
from ai_karen_engine.services.automation.cron_lease import (
    run_with_cron_claim_heartbeat,
)
from ai_karen_engine.services.automation.cron_outcomes import (
    CronEnqueueUnavailableError,
    build_cron_outcome,
    classify_cron_dispatch_exception,
    format_sanitized_last_error,
    new_cron_error_correlation_id,
)
from ai_karen_engine.services.automation.definitions import (
    AutomationDefinitionError,
    AutomationNotFoundError,
    get_automation_definition_service,
    next_cron_run,
)
from ai_karen_engine.services.automation.execution import (
    AutomationTaskAwaitingReview,
    execute_automation_target,
    legacy_queue_occurrence_key,
    resolve_scheduled_principal,
    scheduled_occurrence_key,
    ScheduledSourceClaim,
    enqueue_claimed_cron_occurrence,
)
from ai_karen_engine.services.automation.queue_lease import (
    run_with_queue_claim_heartbeat,
)
from ai_karen_engine.services.database.repositories.queue_accessor import (
    get_queue_client,
)
from ai_karen_engine.services.database.repositories.queue_client import QueueItem

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/automation/cron", tags=["automation-cron"])

_AUTOMATION_QUEUE = "automation"
_CRON_POLL_SECONDS = 10
_QUEUE_POLL_SECONDS = 5

_cron_executor_task: Optional[asyncio.Task] = None
_queue_worker_task: Optional[asyncio.Task] = None


class CronJobRequest(BaseModel):
    taskName: str = Field(..., description="Task or Sequence Name")
    schedule: str = Field(..., description="Cron expression interpreted in timezone_id")
    timezone_id: str = Field("UTC", description="IANA timezone for recurring wall-clock evaluation; not a location")
    type: str = Field(..., description="'Task', 'Job', or 'Sequence'")
    targetId: str = Field(..., description="The ID of the Task or Job to trigger")
    enabled: bool = Field(True, description="Whether this cron job is active")
    action: str = Field("execute", description="'execute' or 'enqueue'")


class CronOutcomeResponse(BaseModel):
    status: str
    reason_code: str
    summary: str
    correlation_id: Optional[str] = None
    target_status: Optional[str] = None
    recorded_at: Optional[str] = None


class CronBlockerResponse(BaseModel):
    code: str
    title: str
    summary: str
    recommended_action: str
    correlation_id: Optional[str] = None


class CronJobResponse(CronJobRequest):
    id: str
    nextRun: str
    timestamp_utc: Optional[str] = None
    local_datetime: Optional[str] = None
    local_time: Optional[str] = None
    last_scheduled_occurrence_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    last_successful_delivery_at: Optional[datetime] = None
    last_execution_id: Optional[str] = None
    last_error: Optional[str] = None
    last_outcome: Optional[CronOutcomeResponse] = None
    current_blocker: Optional[CronBlockerResponse] = None
    created_at: datetime


class _DispatchReceipt(str):
    """Terminal status string carrying the originating execution UUID when available."""

    execution_id: Optional[str]

    def __new__(cls, status: str, *, execution_id: Optional[str] = None):
        obj = super().__new__(cls, status)
        obj.execution_id = execution_id if isinstance(execution_id, str) and execution_id.strip() else None
        return obj


class _QueuedTargetTerminalFailure(RuntimeError):
    """Raised when a queued target completes with terminal status Failed."""

    def __init__(self, *, execution_id: Optional[str] = None) -> None:
        super().__init__("Scheduled target recorded terminal failure")
        self.execution_id = execution_id


async def get_cron_summary(*, user: UserData) -> Dict[str, Any]:
    """Delegate authenticated, owner-scoped schedule statistics."""
    return await get_automation_definition_service().cron_summary(user=user)


@router.post("", response_model=CronJobResponse)
async def create_cron_job(
    request: CronJobRequest,
    user: UserData = Depends(get_current_user),
):
    try:
        record = await get_automation_definition_service().create_cron(
            request.dict(),
            user=user,
        )
        return CronJobResponse(**record)
    except AutomationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AutomationDefinitionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "automation.cron.create.failed",
            extra={"user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to create cron job") from exc


@router.get("", response_model=List[CronJobResponse])
async def list_cron_jobs(
    user: UserData = Depends(get_current_user),
):
    try:
        records = await get_automation_definition_service().list_cron(user=user)
        return [CronJobResponse(**record) for record in records]
    except Exception as exc:
        logger.exception(
            "automation.cron.list.failed",
            extra={"user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to list cron jobs") from exc


@router.delete("/{cron_id}")
async def delete_cron_job(
    cron_id: str,
    user: UserData = Depends(get_current_user),
):
    try:
        await get_automation_definition_service().delete_cron(cron_id, user=user)
        return {"message": f"Cron job {cron_id} deleted successfully"}
    except AutomationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Cron job not found") from exc


@router.put("/{cron_id}/toggle", response_model=CronJobResponse)
async def toggle_cron_job(
    cron_id: str,
    user: UserData = Depends(get_current_user),
):
    try:
        record = await get_automation_definition_service().toggle_cron(cron_id, user=user)
        return CronJobResponse(**record)
    except AutomationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Cron job not found") from exc


def _terminal_dispatch_status(result: Any, *, job_type: str, target_id: str) -> str:
    target_type = "Job" if job_type in ("Job", "Sequence") else job_type
    statuses = (
        {"ReviewRequired", "Success", "Rejected", "Failed"} if target_type == "Task"
        else {"Success", "Failed"} if target_type == "Job" else set()
    )
    if (
        not isinstance(result, dict)
        or result.get("target_type") != target_type
        or result.get("target_id") != target_id
        or not isinstance(result.get("status"), str)
        or result["status"] not in statuses
    ):
        raise RuntimeError("Scheduled target lacks terminal execution evidence")
    return result["status"]


async def _dispatch_claimed_cron(job: Dict[str, Any]) -> str:
    """Execute or durably enqueue one claimed cron occurrence."""
    tenant_id = str(job["tenant_id"])
    created_by = str(job["created_by"])
    cron_id = str(job["id"])
    job_type = str(job["type"])
    target_id = str(job["targetId"])
    due_at = job["next_run_at"]
    occurrence_key = scheduled_occurrence_key(
        tenant_id=tenant_id, owner_id=created_by, source_id=cron_id, due_at=due_at,
    )

    principal = await resolve_scheduled_principal(
        user_id=created_by, tenant_id=tenant_id,
    )
    if job["action"] == "enqueue":
        item_id = await enqueue_claimed_cron_occurrence(
            source_claim=ScheduledSourceClaim("cron", cron_id, str(job.get("claim_token") or "")),
            user=principal, occurrence_key=occurrence_key,
        )
        if not item_id:
            raise CronEnqueueUnavailableError("Durable queue enqueue failed")
        logger.info(
            "automation.cron.enqueued",
            extra={
                "cron_id": cron_id,
                "queue_item_id": item_id,
                "tenant_id": tenant_id,
            },
        )
        return item_id

    result = await execute_automation_target(
        job_type=job_type,
        target_id=target_id,
        user=principal,
        source_id=cron_id,
        occurrence_key=occurrence_key,
        source_claim=ScheduledSourceClaim("cron", cron_id, str(job.get("claim_token") or "")),
    )
    status = _terminal_dispatch_status(result, job_type=job_type, target_id=target_id)
    return _DispatchReceipt(status, execution_id=result.get("execution_id"))


def _occurrence_correlation_id(job: Dict[str, Any]) -> str:
    """Return a bounded correlation reference for a claimed cron occurrence."""
    due_at = job.get("next_run_at")
    if isinstance(due_at, datetime) and due_at.tzinfo is not None and job.get("created_by"):
        try:
            key = scheduled_occurrence_key(
                tenant_id=str(job["tenant_id"]),
                owner_id=str(job["created_by"]),
                source_id=str(job["id"]),
                due_at=due_at,
            )
            return f"automation:{key}"
        except Exception:
            pass
    return new_cron_error_correlation_id()


async def _handle_claimed_cron_job(
    repository, job: Dict[str, Any], worker_id: str,
) -> None:
    """Execute one claimed cron occurrence and durably record its outcome."""
    cron_id = str(job["id"])
    claim_token = str(job.get("claim_token") or "")
    correlation_id = _occurrence_correlation_id(job)
    try:
        receipt = await run_with_cron_claim_heartbeat(
            repository,
            job,
            _dispatch_claimed_cron(job),
        )
    except asyncio.CancelledError:
        # An interrupted occurrence was not completed. Retain its fenced lease
        # so recovery can reclaim it after expiry.
        raise
    except AutomationTaskAwaitingReview:
        # The previous deliverable is terminal but acceptance is a separate
        # act. The schedule must not stall silently: advance to the next
        # occurrence, record the blocked outcome, and preserve `last_run_at`
        # because no execution ran for this occurrence.
        outcome = build_cron_outcome(
            "blocked_awaiting_review",
            correlation_id=correlation_id,
            target_status="ReviewRequired",
        )
        sanitized_error = format_sanitized_last_error(outcome)
        next_run_at = next_cron_run(
            str(job["schedule"]),
            now=datetime.now(timezone.utc),
            timezone_id=str(job.get("timezone_id") or "UTC"),
        )
        advanced = await repository.complete_cron_claim(
            cron_id,
            claim_token,
            next_run_at=next_run_at,
            last_error=sanitized_error,
            executed=False,
            delivered=False,
            last_outcome=outcome,
        )
        logger.warning(
            "automation.cron.occurrence.blocked",
            extra={
                "cron_id": cron_id,
                "tenant_id": job["tenant_id"],
                "worker_id": worker_id,
                "correlation_id": correlation_id,
                "reason_code": outcome["reason_code"],
                "advanced": advanced,
            },
        )
        return
    except Exception as exc:
        # Unknown or failed admission is not a terminal receipt. Preserve the
        # occurrence for lease-expiry recovery and record only a sanitized
        # reason code + correlation reference (never raw exception text).
        error_ref = new_cron_error_correlation_id()
        outcome, sanitized_error = classify_cron_dispatch_exception(
            exc,
            correlation_id=error_ref,
        )
        logger.exception(
            "automation.cron.dispatch.failed",
            extra={
                "cron_id": cron_id,
                "tenant_id": job["tenant_id"],
                "worker_id": worker_id,
                "correlation_id": error_ref,
                "reason_code": outcome["reason_code"],
            },
        )
        try:
            await repository.record_cron_claim_error(
                cron_id,
                claim_token,
                error=sanitized_error,
                last_outcome=outcome,
            )
        except Exception:
            logger.exception(
                "automation.cron.error_record.failed",
                extra={"cron_id": cron_id, "correlation_id": error_ref},
            )
        return

    if job["action"] == "enqueue":
        if not isinstance(receipt, str) or not receipt:
            return
        executed = False
        delivered = False
        outcome = build_cron_outcome(
            "occurrence_enqueued",
            correlation_id=correlation_id,
        )
        error = format_sanitized_last_error(outcome)
    else:
        if not isinstance(receipt, str) or receipt not in {
            "ReviewRequired", "Success", "Rejected", "Failed",
        }:
            return
        executed = True
        delivered = receipt == "Success"
        reason_by_receipt = {
            "Success": "scheduled_execution_succeeded",
            "ReviewRequired": "deliverable_awaiting_review",
            "Failed": "scheduled_target_failed",
            "Rejected": "scheduled_target_rejected",
        }
        outcome = build_cron_outcome(
            reason_by_receipt[receipt],
            correlation_id=correlation_id,
            target_status=receipt,
        )
        error = format_sanitized_last_error(outcome)

    # Durable enqueue or terminal execution evidence permits advancing
    # recurrence. Neither is independent proof of goal attainment.
    next_run_at = next_cron_run(
        str(job["schedule"]),
        now=datetime.now(timezone.utc),
        timezone_id=str(job.get("timezone_id") or "UTC"),
    )
    execution_id = getattr(receipt, "execution_id", None) if executed else None
    completed = await repository.complete_cron_claim(
        cron_id,
        claim_token,
        next_run_at=next_run_at,
        last_error=error,
        executed=executed,
        delivered=delivered,
        execution_id=execution_id,
        last_outcome=outcome,
    )
    if not completed:
        logger.error(
            "automation.cron.claim_completion_failed",
            extra={
                "cron_id": cron_id,
                "claim_token": claim_token,
                "worker_id": worker_id,
                "correlation_id": correlation_id,
            },
        )


async def _cron_executor_loop() -> None:
    """Claim one due schedule at a time and heartbeat through dispatch."""
    worker_id = f"cron-scheduler-{uuid.uuid4().hex[:12]}"
    repository = get_automation_repository()
    logger.info("automation.cron.worker.started", extra={"worker_id": worker_id})
    while True:
        try:
            claimed = await repository.claim_due_cron_jobs(worker_id, limit=1)
            if not claimed:
                await asyncio.sleep(_CRON_POLL_SECONDS)
                continue
            await _handle_claimed_cron_job(repository, claimed[0], worker_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("automation.cron.worker.failed", extra={"worker_id": worker_id})
            await asyncio.sleep(_CRON_POLL_SECONDS)


async def _reconcile_queued_cron_outcome(
    item: QueueItem,
    *,
    reason_code: str,
    executed: bool,
    delivered: bool,
    target_status: Optional[str] = None,
    execution_id: Optional[str] = None,
) -> None:
    """Reconcile a queued cron occurrence back onto its originating schedule.

    Only cron-originated queue items carrying `cron_id` and `occurrence_key`
    are reconciled; updates are occurrence-bound by `correlation_id` so a late
    worker never overwrites a newer occurrence's outcome.
    """
    payload = dict(item.payload or {})
    cron_id = str(payload.get("cron_id") or "").strip()
    occurrence_key = str(payload.get("occurrence_key") or "").strip()
    tenant_id = str(payload.get("tenant_id") or "").strip()
    created_by = str(payload.get("created_by") or "").strip()
    if not (cron_id and occurrence_key and tenant_id and created_by):
        return
    correlation_id = f"automation:{occurrence_key}"
    outcome = build_cron_outcome(
        reason_code,
        correlation_id=correlation_id,
        target_status=target_status,
    )
    sanitized_error = format_sanitized_last_error(outcome)
    try:
        repo = get_automation_repository()
        reconcile = getattr(repo, "reconcile_queued_cron_outcome", None)
        if not callable(reconcile):
            return
        await reconcile(
            cron_id,
            tenant_id,
            created_by=created_by,
            correlation_id=correlation_id,
            executed=executed,
            delivered=delivered,
            execution_id=execution_id,
            last_outcome=outcome,
            last_error=sanitized_error,
        )
    except Exception:
        logger.warning(
            "automation.queue.cron_reconciliation_failed",
            extra={
                "queue_item_id": item.id,
                "cron_id": cron_id,
                "correlation_id": correlation_id,
                "reason_code": reason_code,
            },
            exc_info=True,
        )


async def _execute_claimed_queue_item(item: QueueItem) -> tuple[str, str]:
    """Execute one claimed queue item while preserving persisted identity."""
    payload = dict(item.payload or {})
    tenant_id = str(payload["tenant_id"])
    created_by = str(payload["created_by"])
    if not item.tenant_id or str(item.tenant_id) != tenant_id:
        raise RuntimeError("Queue tenant metadata mismatch")
    source_id = str(payload.get("cron_id") or item.id)
    if "due_at" in payload or "occurrence_key" in payload:
        # Both fields are required; never degrade malformed current work to
        # the legacy identity. Queue claim tokens rotate on redelivery.
        try:
            due_at = datetime.fromisoformat(payload["due_at"])
            occurrence_key = scheduled_occurrence_key(
                tenant_id=tenant_id, owner_id=created_by, source_id=source_id,
                due_at=due_at,
            )
            if str(occurrence_key) != payload["occurrence_key"]:
                raise ValueError("mismatched occurrence")
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Invalid persisted queue occurrence identity") from exc
    else:
        # Historical queue rows predate the due-instant contract. Only their
        # own persisted item identity can be recovered, not a guessed due time.
        occurrence_key = legacy_queue_occurrence_key(
            tenant_id=tenant_id, owner_id=created_by, item_id=item.id,
        )

    principal = await resolve_scheduled_principal(
        user_id=created_by,
        tenant_id=tenant_id,
    )
    result = await execute_automation_target(
        job_type=str(payload["job_type"]),
        target_id=str(payload["target_id"]),
        user=principal,
        source_id=source_id,
        occurrence_key=occurrence_key,
        source_claim=ScheduledSourceClaim("queue", item.id, str(item.claim_token or "")),
    )
    status = _terminal_dispatch_status(
        result, job_type=str(payload["job_type"]), target_id=str(payload["target_id"]),
    )
    execution_id = result.get("execution_id")
    if status == "Failed":
        raise _QueuedTargetTerminalFailure(execution_id=execution_id)
    return tenant_id, _DispatchReceipt(status, execution_id=execution_id)


async def _queue_worker_loop() -> None:
    """Process the one canonical durable automation queue."""
    worker_id = f"automation-worker-{uuid.uuid4().hex[:12]}"
    client = get_queue_client()
    logger.info(
        "automation.queue.worker.started",
        extra={"worker_id": worker_id, "queue": _AUTOMATION_QUEUE},
    )
    # A queue outage is a transient condition: back off instead of logging one
    # ERROR per poll against a database that is restarting.
    from ai_karen_engine.core.runtime.resilience.connection_health_manager import (
        RetryConfig,
        is_transient_database_error,
        retry_delay_seconds,
    )

    retry_config = RetryConfig()
    consecutive_failures = 0
    while True:
        try:
            result = await client.dequeue(_AUTOMATION_QUEUE, worker_id)
            if not result.success:
                consecutive_failures += 1
                error_text = str(result.error or "")
                if is_transient_database_error(RuntimeError(error_text)):
                    logger.warning(
                        "automation.queue.dequeue.paused reason=transient_queue_error "
                        "error=%s consecutive_failures=%s",
                        type(result.error).__name__ if result.error else "unknown",
                        consecutive_failures,
                    )
                    await asyncio.sleep(
                        retry_delay_seconds(
                            retry_config,
                            consecutive_failures,
                            minimum=_QUEUE_POLL_SECONDS,
                        )
                    )
                    continue
                logger.error(
                    "automation.queue.dequeue.failed",
                    extra={"worker_id": worker_id, "error": result.error},
                )
                await asyncio.sleep(_QUEUE_POLL_SECONDS)
                continue
            if consecutive_failures:
                logger.info(
                    "automation.queue.dequeue.resumed consecutive_failures=%s",
                    consecutive_failures,
                )
                consecutive_failures = 0
            item = result.data
            if item is None:
                await asyncio.sleep(_QUEUE_POLL_SECONDS)
                continue

            try:
                tenant_id, target_status = await run_with_queue_claim_heartbeat(
                    client,
                    item,
                    _execute_claimed_queue_item(item),
                )
                ack = await client.ack(
                    item.queue,
                    item.id,
                    claim_token=item.claim_token,
                )
                if not ack.success or not ack.data:
                    raise RuntimeError(ack.error or "Queue acknowledgement claim was lost")
                reason_by_status = {
                    "Success": "scheduled_execution_succeeded",
                    "ReviewRequired": "deliverable_awaiting_review",
                    "Rejected": "scheduled_target_rejected",
                }
                reason_code = reason_by_status.get(str(target_status))
                if reason_code:
                    await _reconcile_queued_cron_outcome(
                        item,
                        reason_code=reason_code,
                        executed=True,
                        delivered=str(target_status) == "Success",
                        target_status=str(target_status),
                        execution_id=getattr(target_status, "execution_id", None),
                    )
                logger.info(
                    "automation.queue.delivery_acknowledged",
                    extra={
                        "queue_item_id": item.id,
                        "tenant_id": tenant_id,
                        "worker_id": worker_id,
                        "target_status": str(target_status),
                        "independently_verified": False,
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                nack = await client.nack(
                    item.queue,
                    item.id,
                    str(exc),
                    claim_token=item.claim_token,
                )
                if isinstance(exc, _QueuedTargetTerminalFailure):
                    await _reconcile_queued_cron_outcome(
                        item,
                        reason_code="scheduled_target_failed",
                        executed=True,
                        delivered=False,
                        target_status="Failed",
                        execution_id=exc.execution_id,
                    )
                elif isinstance(exc, AutomationTaskAwaitingReview):
                    await _reconcile_queued_cron_outcome(
                        item,
                        reason_code="blocked_awaiting_review",
                        executed=False,
                        delivered=False,
                        target_status="ReviewRequired",
                    )
                logger.exception(
                    "automation.queue.processing.failed",
                    extra={
                        "queue_item_id": item.id,
                        "worker_id": worker_id,
                        "nack_success": bool(nack.success and nack.data),
                    },
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("automation.queue.worker.failed", extra={"worker_id": worker_id})
            await asyncio.sleep(_QUEUE_POLL_SECONDS)


@router.on_event("startup")
async def _start_cron_executor() -> None:
    global _cron_executor_task
    if _cron_executor_task and not _cron_executor_task.done():
        return
    _cron_executor_task = asyncio.create_task(_cron_executor_loop())


@router.on_event("shutdown")
async def _stop_cron_executor() -> None:
    global _cron_executor_task
    if not _cron_executor_task:
        return
    _cron_executor_task.cancel()
    try:
        await _cron_executor_task
    except asyncio.CancelledError:
        pass
    finally:
        _cron_executor_task = None


@router.on_event("startup")
async def _start_queue_worker() -> None:
    global _queue_worker_task
    if _queue_worker_task and not _queue_worker_task.done():
        return
    _queue_worker_task = asyncio.create_task(_queue_worker_loop())


@router.on_event("shutdown")
async def _stop_queue_worker() -> None:
    global _queue_worker_task
    if not _queue_worker_task:
        return
    _queue_worker_task.cancel()
    try:
        await _queue_worker_task
    except asyncio.CancelledError:
        pass
    finally:
        _queue_worker_task = None
