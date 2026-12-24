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


class CronJobResponse(CronJobRequest):
    id: str
    nextRun: str
    timestamp_utc: Optional[str] = None
    local_datetime: Optional[str] = None
    local_time: Optional[str] = None
    last_run_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime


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
            raise RuntimeError("Durable queue enqueue failed")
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
    return _terminal_dispatch_status(result, job_type=job_type, target_id=target_id)


async def _handle_claimed_cron_job(
    repository, job: Dict[str, Any], worker_id: str,
) -> None:
    """Execute one claimed cron occurrence and durably record its outcome."""
    cron_id = str(job["id"])
    claim_token = str(job.get("claim_token") or "")
    error: Optional[str] = None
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
    except AutomationTaskAwaitingReview as exc:
        # The previous deliverable is terminal but acceptance is a separate
        # act. The schedule must not stall silently: advance to the next
        # occurrence and record the blocked outcome with its reason.
        blocked = f"blocked: awaiting review — {exc}"[:4000]
        next_run_at = next_cron_run(
            str(job["schedule"]),
            now=datetime.now(timezone.utc),
            timezone_id=str(job.get("timezone_id") or "UTC"),
        )
        advanced = await repository.complete_cron_claim(
            cron_id, claim_token, next_run_at=next_run_at, last_error=blocked,
        )
        logger.warning(
            "automation.cron.occurrence.blocked",
            extra={
                "cron_id": cron_id,
                "tenant_id": job["tenant_id"],
                "worker_id": worker_id,
                "advanced": advanced,
            },
        )
        return
    except Exception as exc:
        # Unknown or failed admission is not a terminal receipt. Preserve the
        # occurrence for lease-expiry recovery and record why it failed.
        error = f"{type(exc).__name__}: {exc}"[:4000]
        logger.exception(
            "automation.cron.dispatch.failed",
            extra={
                "cron_id": cron_id,
                "tenant_id": job["tenant_id"],
                "worker_id": worker_id,
            },
        )
        try:
            await repository.record_cron_claim_error(
                cron_id, claim_token, error=error,
            )
        except Exception:
            logger.exception(
                "automation.cron.error_record.failed",
                extra={"cron_id": cron_id},
            )
        return

    if job["action"] == "enqueue":
        if not isinstance(receipt, str) or not receipt:
            return
    else:
        if not isinstance(receipt, str) or receipt not in {
            "ReviewRequired", "Success", "Rejected", "Failed",
        }:
            return
        if receipt in {"Failed", "Rejected"}:
            error = f"scheduled_target_{receipt.lower()}"

    # Durable enqueue or terminal execution evidence permits advancing
    # recurrence. Neither is independent proof of goal attainment.
    next_run_at = next_cron_run(
        str(job["schedule"]),
        now=datetime.now(timezone.utc),
        timezone_id=str(job.get("timezone_id") or "UTC"),
    )
    completed = await repository.complete_cron_claim(
        cron_id,
        claim_token,
        next_run_at=next_run_at,
        last_error=error,
    )
    if not completed:
        logger.error(
            "automation.cron.claim_completion_failed",
            extra={
                "cron_id": cron_id,
                "claim_token": claim_token,
                "worker_id": worker_id,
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
    if status == "Failed":
        raise RuntimeError("Scheduled target recorded terminal failure")
    return tenant_id, status


async def _queue_worker_loop() -> None:
    """Process the one canonical durable automation queue."""
    worker_id = f"automation-worker-{uuid.uuid4().hex[:12]}"
    client = get_queue_client()
    logger.info(
        "automation.queue.worker.started",
        extra={"worker_id": worker_id, "queue": _AUTOMATION_QUEUE},
    )
    while True:
        try:
            result = await client.dequeue(_AUTOMATION_QUEUE, worker_id)
            if not result.success:
                logger.error(
                    "automation.queue.dequeue.failed",
                    extra={"worker_id": worker_id, "error": result.error},
                )
                await asyncio.sleep(_QUEUE_POLL_SECONDS)
                continue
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
                logger.info(
                    "automation.queue.delivery_acknowledged",
                    extra={
                        "queue_item_id": item.id,
                        "tenant_id": tenant_id,
                        "worker_id": worker_id,
                        "target_status": target_status,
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
