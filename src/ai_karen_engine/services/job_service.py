"""Durable multi-step automation job service.

Job definitions live in PostgreSQL and every AI-bearing step delegates to the
canonical ChatRuntime task adapter. The one-time legacy JSON cutover is guarded
explicitly so pre-existing definitions never disappear silently or leak across
tenants.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Dict, List, Optional

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionStatus
from ai_karen_engine.core.runtime.task_execution import (
    build_task_execution_context, execute_task_definition,
)
from ai_karen_engine.services.automation.execution import (
    AutomationTaskExecutionForbidden, owned_execution_authorizer,
    owned_execution_claim_settings, ScheduledSourceClaim, scheduled_source_authorizer,
)
from ai_karen_engine.services.automation.claim_lease import (
    ClaimLeaseLost, run_with_claim_heartbeat,
)
from ai_karen_engine.persistence.repositories.automation_repository import (
    SqlAutomationRepository,
    get_automation_repository,
)
from ai_karen_engine.services.automation.legacy_job_migration import (
    LegacyAutomationMigrationRequired,
    assert_legacy_job_cutover_complete,
)


class JobNotFoundError(LookupError):
    """Tenant-scoped job definition does not exist."""


class JobExecutionError(RuntimeError):
    """Job execution failed."""


class JobBusyError(JobExecutionError):
    """The job has a running or unreconciled claim."""


class JobClaimLost(ClaimLeaseLost, JobExecutionError):
    """A job no longer owns the execution under which it started."""


logger = logging.getLogger(__name__)


class JobService:
    """Canonical product-level owner for durable multi-step automation jobs."""

    def __init__(self, repository: Optional[SqlAutomationRepository] = None) -> None:
        self._repository = repository or get_automation_repository()

    @staticmethod
    def _user(user_context: Any) -> UserData:
        user = UserData.ensure(user_context)
        if not str(user.user_id or "").strip():
            raise ValueError("Authenticated user_id is required")
        if not str(user.tenant_id or "").strip() or str(user.tenant_id) == "default":
            raise ValueError("Explicit tenant_id is required")
        return user

    @staticmethod
    def _assert_legacy_cutover() -> None:
        assert_legacy_job_cutover_complete()

    async def list_jobs(self, user_context: Any) -> List[Dict[str, Any]]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        return await self._repository.list_jobs(
            str(user.tenant_id), created_by=str(user.user_id)
        )

    async def get_job(
        self, job_id: str, user_context: Any
    ) -> Optional[Dict[str, Any]]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        return await self._repository.get_job(
            job_id, str(user.tenant_id), created_by=str(user.user_id)
        )

    async def get_job_interruption_evidence(
        self, job_id: str, *, user: UserData,
    ) -> Dict[str, Any]:
        """Owner-scoped current-claim evidence, not a recovery mutation."""
        self._assert_legacy_cutover()
        if not isinstance(user, UserData) or user.is_active is not True or user.is_verified is not True:
            raise AutomationTaskExecutionForbidden("job_evidence_not_authorized")
        user = self._user(user)
        result = await self._repository.get_job_interruption_evidence(
            job_id, str(user.tenant_id), created_by=str(user.user_id),
        )
        if result is None:
            raise JobNotFoundError("Job not found")
        return result

    async def abandon_interrupted_job(
        self, job_id: str, *, user: UserData, expected_revision: str,
        acknowledge_unknown_effects: bool,
    ) -> Dict[str, Any]:
        """One explicit owner decision; never call runtime or schedule execution."""
        self._assert_legacy_cutover()
        if not isinstance(user, UserData) or acknowledge_unknown_effects is not True:
            raise AutomationTaskExecutionForbidden("job_reconciliation_not_authorized")
        user = self._user(user)
        owned = await self._repository.get_job(job_id, str(user.tenant_id), created_by=str(user.user_id))
        if owned is None:
            raise JobNotFoundError("Job not found")
        request_id = f"job-reconciliation:{uuid.uuid4()}"
        context = build_task_execution_context(
            job_id, user=user, request_id=request_id, correlation_id=request_id,
        )
        authorize = owned_execution_authorizer(user, context=context)
        result = await self._repository.abandon_interrupted_job(
            job_id, str(user.tenant_id), created_by=str(user.user_id),
            expected_revision=expected_revision, authorize_reconciliation=authorize,
        )
        if result is None:
            raise JobBusyError("Interrupted claim changed or is not eligible for abandonment")
        return result

    async def create_job(
        self,
        job_data: Dict[str, Any],
        *,
        user_context: Any,
    ) -> Dict[str, Any]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        name = str(job_data.get("name") or "").strip()
        description = str(job_data.get("description") or "").strip()
        if not name or not description:
            raise ValueError("Job name and description are required")
        record = {
            "id": f"job_{uuid.uuid4().hex[:12]}",
            "name": name,
            "description": description,
            "tasks": list(job_data.get("tasks") or []),
            "trigger": str(job_data.get("trigger") or "Manual Run"),
        }
        return await self._repository.create_job(
            tenant_id=str(user.tenant_id),
            created_by=str(user.user_id),
            record=record,
        )

    async def delete_job(self, job_id: str, *, user_context: Any) -> bool:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        return await self._repository.delete_job(
            job_id, str(user.tenant_id), created_by=str(user.user_id)
        )

    async def execute_job(
        self, job_id: str, user_context: Any, *, idempotency_key: uuid.UUID,
    ) -> Dict[str, Any]:
        """Manual execution requires an original authenticated session."""
        if not isinstance(user_context, UserData):
            raise AutomationTaskExecutionForbidden("job_authenticated_principal_required")
        if not isinstance(idempotency_key, uuid.UUID) or idempotency_key.version != 4:
            raise ValueError("A UUIDv4 execution request key is required")
        return await self._execute_job(
            job_id, user_context, require_session=True, idempotency_key=idempotency_key,
        )

    async def execute_scheduled_job(
        self, job_id: str, *, user: UserData, occurrence_key: uuid.UUID,
        source_claim: ScheduledSourceClaim,
    ) -> Dict[str, Any]:
        """Internal scheduled execution uses fresh account authority."""
        if not isinstance(user, UserData):
            raise AutomationTaskExecutionForbidden("job_authenticated_principal_required")
        if not isinstance(occurrence_key, uuid.UUID) or occurrence_key.version != 5:
            raise ValueError("Stable scheduled occurrence required")
        return await self._execute_job(
            job_id, user, require_session=False, idempotency_key=occurrence_key,
            source_claim=source_claim,
        )

    async def _execute_job(
        self, job_id: str, user: UserData, *, require_session: bool,
        idempotency_key: uuid.UUID,
        source_claim: Optional[ScheduledSourceClaim] = None,
    ) -> Dict[str, Any]:
        """Run serial steps through ChatRuntime under one exclusive job lease."""
        self._assert_legacy_cutover()
        user = self._user(user)
        tenant_id, owner_id = str(user.tenant_id), str(user.user_id)
        owned = await self._repository.get_job(job_id, tenant_id, created_by=owner_id)
        if owned is None:
            raise JobNotFoundError("Job not found")
        lease_seconds, heartbeat_seconds = owned_execution_claim_settings()
        claim_token = str(uuid.uuid4())
        request_id = f"job:{idempotency_key}"
        context = build_task_execution_context(
            job_id, user=user, request_id=request_id, correlation_id=request_id,
        ) if require_session else None
        authorize = owned_execution_authorizer(user, context=context)
        authorize_claim = authorize
        if not require_session:
            authorize_source = scheduled_source_authorizer(
                source_claim, user=user, job_type="Job", target_id=job_id,
                occurrence_key=idempotency_key,
            )

            async def authorize_claim(session):
                await authorize(session)
                await authorize_source(session)

        job = await self._repository.mark_job_running(
            job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
            lease_seconds=lease_seconds, authorize_claim=authorize_claim,
            idempotency_key=idempotency_key,
        )
        if job is None:
            raise JobBusyError("Job has an active or unreconciled execution claim")

        results: List[Dict[str, Any]] = []
        unresolved_step = False

        async def renew() -> bool:
            return await self._repository.renew_job_claim(
                job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                lease_seconds=lease_seconds, authorize_claim=authorize,
            )

        async def run_steps() -> None:
            nonlocal unresolved_step
            steps = job.get("tasks") or []
            if not steps:
                raise JobExecutionError("Job has no executable steps")
            for index, step in enumerate(steps):
                # Check authority again before each AI-bearing step. This is
                # not a grant of tool permissions or a new session witness.
                if not await renew():
                    raise JobClaimLost("Job execution lost its durable ownership")
                step_name = str(step.get("name") or f"Step {index + 1}")
                agent = str(step.get("agent") or "").strip()
                if not agent:
                    raise JobExecutionError(f"Job step {index + 1} has no assigned agent")
                inline_task = {
                    "id": f"{job_id}:step:{index}",
                    "name": step_name,
                    "description": str(step.get("instructions") or step_name),
                    "primaryAgent": agent,
                    "primaryAgentInstructions": str(step.get("instructions") or ""),
                    "taskType": "automation_step",
                    "subAgents": [],
                    "tenant_id": tenant_id,
                    "created_by": owner_id,
                }
                correlation_id = f"job:{claim_token}:step:{index}"
                # The dispatch marker commits before execution. If its
                # commit is uncertain, do not invoke runtime or clear the claim.
                unresolved_step = True
                try:
                    dispatched = await self._repository.record_job_step(
                        job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                        step_index=index, phase="dispatch", authorize_start=authorize,
                    )
                except AutomationTaskExecutionForbidden:
                    # The transaction guard denied before writing dispatch.
                    unresolved_step = False
                    raise
                except Exception as exc:
                    raise JobClaimLost("Job step dispatch evidence unavailable") from exc
                if not dispatched:
                    raise JobClaimLost("Job step dispatch lost its durable ownership")
                runtime_result = await execute_task_definition(
                    inline_task, user=user,
                    request_id=correlation_id, correlation_id=correlation_id,
                )
                if runtime_result.metadata.correlation_id != correlation_id:
                    raise JobClaimLost("Job step runtime identity could not be established")
                success = (
                    runtime_result.status == ChatExecutionStatus.OK
                    and not runtime_result.metadata.degraded_mode
                    and bool(runtime_result.answer and runtime_result.answer.strip())
                )
                try:
                    observed = await self._repository.record_job_step(
                        job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                        step_index=index, phase="observed",
                        runtime_status=runtime_result.status.value, runtime_completed=success,
                    )
                except Exception as exc:
                    raise JobClaimLost("Job step result evidence unavailable") from exc
                if not observed:
                    raise JobClaimLost("Job step result lost its durable ownership")
                unresolved_step = False
                results.append({
                    "step": step_name,
                    "success": success,
                    "runtime_task_id": runtime_result.metadata.correlation_id,
                    "status": runtime_result.status.value,
                    "response": runtime_result.answer if success else None,
                })
                if not success:
                    raise JobExecutionError(f"Job step {index + 1} did not complete")

        async def finish(status: str, error: Optional[str]) -> Optional[Dict[str, Any]]:
            return await self._repository.complete_job(
                job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                status=status, results=results, last_error=error,
                authorize_success=authorize if status == "Success" else None,
            )

        try:
            await run_with_claim_heartbeat(
                run_steps(), renew=renew, heartbeat_seconds=heartbeat_seconds,
                lost_error=JobClaimLost, lost_message="Job execution lost its durable ownership",
            )
            # Authorization and the live claim fence share the final transaction.
            try:
                completed = await finish("Success", None)
            except AutomationTaskExecutionForbidden:
                raise
            except Exception as exc:
                raise JobClaimLost("Job terminal evidence unavailable") from exc
            if completed is None:
                raise JobClaimLost("Job completion lost its durable ownership")
        except asyncio.CancelledError:
            if unresolved_step:
                # No terminal outcome is known. Preserve the non-reclaimable
                # Running claim and its dispatch marker for reconciliation.
                raise
            try:
                await finish("Failed", "Job execution cancelled")
            except Exception:
                logger.exception("automation.job.cancel_finalization_failed",
                                 extra={"job_id": job_id, "tenant_id": tenant_id})
            raise
        except JobClaimLost:
            # A stale owner cannot publish even a failure over another run.
            raise
        except Exception as exc:
            if unresolved_step:
                raise JobClaimLost("Job step outcome requires reconciliation") from exc
            if await finish("Failed", type(exc).__name__) is None:
                raise JobClaimLost("Job failed after ownership was lost") from exc
            raise

        return {
            "message": "Job runtime steps completed",
            "job_id": job_id,
            "status": "Success",
            "results": results,
            "independently_verified": False,
        }


_job_service: Optional[JobService] = None


def get_job_service() -> JobService:
    global _job_service
    if _job_service is None:
        _job_service = JobService()
    return _job_service


__all__ = [
    "JobExecutionError",
    "JobBusyError",
    "JobClaimLost",
    "JobNotFoundError",
    "JobService",
    "LegacyAutomationMigrationRequired",
    "get_job_service",
]
