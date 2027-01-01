"""Thin HTTP ingress for durable automation jobs."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, UUID4, StrictBool, StrictInt, model_validator

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user, get_current_user_with_session_witness
from ai_karen_engine.services.automation.execution import (
    AutomationTaskExecutionForbidden, TaskExecutionRequestConflict,
)
from ai_karen_engine.services.automation.workflow_capabilities import (
    WorkflowCapabilityUnavailable,
)
from ai_karen_engine.services.job_service import (
    JobExecutionError,
    JobBusyError,
    JobClaimLost,
    JobConditionsNotQualified,
    JobNotFoundError,
    JobReviewRequired,
    JobRevisionConflictError,
    JobReferenceRecoveryRequired,
    JobVerificationFailed,
    JobVerificationContractInvalid,
    JobService,
    JobTemplateError,
    JobTemplateExportUnavailable,
    JobTemplateReferenceUnresolved,
    JobTemplateUnsupportedVersion,
    JobTemplateUnsafeContent,
    LegacyAutomationMigrationRequired,
    get_job_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/automation/jobs", tags=["automation-jobs"])


class JobExecutionRequest(BaseModel):
    idempotency_key: UUID4
    expected_revision: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{16}$")


class JobTemplateImportRequest(BaseModel):
    template: Dict[str, Any] = Field(
        ..., description="Portable job template document (karen.job-template, apiVersion 1 or 2)",
    )
    task_map: Dict[str, str] = Field(
        ..., min_length=1,
        description="Template task name to saved task definition id resolution",
    )
    name: Optional[str] = Field(None, min_length=1, max_length=200, description="Optional job name override")
    description: Optional[str] = Field(None, min_length=1, max_length=4000, description="Optional job description override")


class JobCondition(BaseModel):
    source_step: StrictInt = Field(..., ge=0, description="Zero-based unconditional source step")
    field: str = Field(..., min_length=1, max_length=128, description="Required boolean output property")
    equals: StrictBool


class JobTaskInputSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: int = Field(..., ge=0)
    field: str = Field(..., min_length=1, max_length=32)
    path: Optional[str] = Field(None, max_length=256)


class JobTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=64)
    type: str = Field(..., min_length=1, max_length=16)
    source: JobTaskInputSource
    required: bool = True


class JobTask(BaseModel):
    # Saved-task steps reference an owner-scoped Task Definition; capability
    # steps reference an explicit first-party capability ID without inventing a
    # synthetic task_id. Omitted step_kind defaults to "task" for compatibility.
    step_kind: Literal["task", "capability"] = Field(
        "task",
        description="Discriminator for saved task vs native executable capability step",
    )
    task_id: Optional[str] = Field(
        None, min_length=1, max_length=128,
        description="Saved Task Definition ID selected for a saved-task step",
    )
    capability_id: Optional[str] = Field(
        None, min_length=1, max_length=128,
        description="Canonical capability ID for a capability step",
    )
    provider_id: Optional[str] = Field(
        None, min_length=1, max_length=64,
        description="Workflow provider ID owning the capability step",
    )
    config: Optional[Dict[str, Any]] = Field(
        None,
        description="Schema-validated step configuration for a capability step",
    )
    instructions: Optional[str] = Field(
        None, max_length=4000,
        description="Optional step-local instruction override",
    )
    name: Optional[str] = Field(
        None, description="Server-populated step name; ignored on create",
    )
    primaryAgent: Optional[str] = Field(
        None, description="Server-populated registered primary agent",
    )
    review_required: Optional[bool] = Field(None, description="Server-populated human review requirement")
    else_task_id: Optional[str] = Field(None, min_length=1, max_length=128, description="Alternate saved task when the condition is false")
    when: Optional[JobCondition] = Field(None, description="Run only when a verified earlier boolean matches")
    inputs: List[JobTaskInput] = Field(default_factory=list, description="Typed values bound from earlier steps")

    @model_validator(mode="after")
    def _validate_step_kind_exclusivity(self) -> "JobTask":
        if self.step_kind == "capability":
            if self.task_id is not None:
                raise ValueError("Capability steps cannot specify task_id")
            if not self.capability_id:
                raise ValueError("Capability steps require capability_id")
            if self.when is not None or self.else_task_id is not None:
                raise ValueError("Capability steps do not support conditional alternate tasks")
        else:
            if self.capability_id is not None or self.config is not None:
                raise ValueError("Saved-task steps cannot specify capability_id or config")
        return self


class JobDefinitionRequest(BaseModel):
    name: str = Field(..., description="Job name")
    description: str = Field(..., description="Description of the job")
    tasks: List[JobTask] = Field(
        default_factory=list, description="Chain of tasks"
    )
    trigger: str = Field("Manual Run", description="How this job is triggered")


class JobMachineVerificationResponse(BaseModel):
    status: Literal["not_configured", "passed", "failed"]
    independently_verified: Literal[False]
    reason: Optional[str] = None
    contract_version: Optional[Literal["structured-output.v1"]] = None
    contract_sha256: Optional[str] = None
    scope: Optional[Literal["runtime_structured_content_only"]] = None
    output_sha256: Optional[str] = None


class JobBindingReceiptResponse(BaseModel):
    """Typed provenance receipt for one resolved step input binding (KAS-02D).

    Mirrors exactly what ``job_bindings.resolve_step_inputs`` persists: hashes
    and sizes only, never raw bound values. Unknown keys are rejected so
    contract drift fails loudly at the response boundary instead of surfacing
    as a generic dictionary in the consumer UI.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    source_step: int = Field(..., ge=0)
    field: str = Field(..., min_length=1, max_length=32)
    path: Optional[str] = Field(None, max_length=256)
    type: str = Field(..., min_length=1, max_length=16)
    sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(..., ge=0)
    required: bool


class JobStepSourceRefResponse(BaseModel):
    """One inspectable source reference, shaped like the canonical task receipt."""

    title: Optional[str] = None
    url: Optional[str] = None


class JobStepResultResponse(BaseModel):
    """One recorded step outcome of the most recent run (KAS-02D).

    Surfaces what JobService already persisted in ``last_results``: whether the
    step was accepted as a deliverable, its degradation and provider/model
    provenance, bounded source references, and the binding receipts (hashes and
    sizes only; raw values never persist).
    """

    step: Optional[str] = None
    step_kind: Optional[Literal["task", "capability"]] = None
    task_definition_id: Optional[str] = None
    capability_id: Optional[str] = None
    success: Optional[StrictBool] = None
    accepted: Optional[StrictBool] = None
    runtime_task_id: Optional[str] = None
    status: Optional[str] = None
    response: Optional[str] = None
    degraded: Optional[StrictBool] = None
    degradation_reason: Optional[str] = None
    actual_provider: Optional[str] = Field(
        None, max_length=160,
        description="Provider that actually served this step, when recorded",
    )
    actual_model: Optional[str] = Field(
        None, max_length=160,
        description="Model that actually served this step, when recorded",
    )
    source_count: Optional[int] = None
    citation_count: Optional[int] = None
    sources: List[JobStepSourceRefResponse] = Field(
        default_factory=list,
        description="Bounded inspectable source references recorded for this step",
    )
    machine_verification: Optional[JobMachineVerificationResponse] = None
    input_bindings: List[JobBindingReceiptResponse] = Field(
        default_factory=list,
        description="Provenance receipts for the step's resolved input bindings",
    )


class JobUpdateRequest(JobDefinitionRequest):
    expected_revision: str = Field(..., min_length=1, max_length=128)


class JobDefinitionResponse(JobDefinitionRequest):
    id: str
    created_at: datetime
    status: str = "Pending"
    revision: Optional[str] = None
    last_acceptance_failure: Optional[Literal[
        "JobReviewRequired", "JobVerificationFailed", "JobVerificationContractInvalid",
    ]] = None
    last_results: List[JobStepResultResponse] = Field(
        default_factory=list,
        description="Recorded outcomes of the most recent run, including provenance, receipts and verification status",
    )


class JobStepEvidenceResponse(BaseModel):
    step_index: int
    task_definition_id: Optional[str] = None
    state: Literal["runtime_completed", "runtime_unsuccessful", "dispatch_without_result", "no_recorded_dispatch"]
    runtime_status: Optional[Literal["ok", "degraded", "error", "gate"]] = None
    step_accepted: Optional[bool] = None
    machine_verification: Optional[JobMachineVerificationResponse] = None


class JobInterruptionEvidenceResponse(BaseModel):
    job_id: str
    state: Literal["not_running", "legacy_unreconciled", "expired_unreconciled", "lease_active", "abandoned"]
    observed_at: datetime
    claim_expires_at: Optional[datetime] = None
    coverage: Literal["current_claim_only", "unavailable", "abandoned_attempt"]
    reconciliation_revision: Optional[str] = None
    steps: List[JobStepEvidenceResponse]
    independently_verified: Literal[False]


def _migration_required(exc: LegacyAutomationMigrationRequired) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


def _acceptance_error(exc: JobExecutionError) -> HTTPException:
    code = {
        JobReviewRequired: "job_review_required",
        JobConditionsNotQualified: "job_conditions_not_qualified",
        JobVerificationFailed: "job_verification_failed",
        JobVerificationContractInvalid: "job_verification_contract_invalid",
    }[type(exc)]
    return HTTPException(status_code=409, detail={"code": code, "message": str(exc)})


def _capability_unavailable_error(exc: WorkflowCapabilityUnavailable) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "workflow_capability_unavailable",
            "reason": exc.reason_code,
            "message": str(exc),
        },
    )


@router.post("/", response_model=JobDefinitionResponse)
async def create_job(
    request: JobDefinitionRequest,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        record = await job_service.create_job(request.dict(), user_context=user)
        return JobDefinitionResponse(**record)
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except WorkflowCapabilityUnavailable as exc:
        raise _capability_unavailable_error(exc) from exc
    except (JobReviewRequired, JobConditionsNotQualified, JobVerificationContractInvalid) as exc:
        raise _acceptance_error(exc) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Job creation not authorized") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "automation.jobs.create.failed",
            extra={"user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to create job") from exc


@router.put("/{job_id}", response_model=JobDefinitionResponse)
async def update_job(
    job_id: str,
    request: JobUpdateRequest,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        payload = request.dict(exclude={"expected_revision"})
        record = await job_service.update_job(
            job_id,
            payload,
            expected_revision=request.expected_revision,
            user_context=user,
        )
        return JobDefinitionResponse(**record)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    except JobRevisionConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "job_revision_conflict", "message": str(exc)},
        ) from exc
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except WorkflowCapabilityUnavailable as exc:
        raise _capability_unavailable_error(exc) from exc
    except (JobReviewRequired, JobConditionsNotQualified, JobVerificationContractInvalid) as exc:
        raise _acceptance_error(exc) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Job update not authorized") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "automation.jobs.update.failed",
            extra={"job_id": job_id, "user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to update job") from exc


@router.get("/", response_model=List[JobDefinitionResponse])
async def list_jobs(
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        records = await job_service.list_jobs(user)
        return [JobDefinitionResponse(**record) for record in records]
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except Exception as exc:
        logger.exception(
            "automation.jobs.list.failed",
            extra={"user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to list jobs") from exc


@router.post("/import-template", response_model=JobDefinitionResponse)
async def import_job_template(
    request: JobTemplateImportRequest,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        record = await job_service.import_job_template(
            request.template,
            task_map=request.task_map,
            name=request.name,
            description=request.description,
            user_context=user,
        )
        return JobDefinitionResponse(**record)
    except JobTemplateUnsupportedVersion as exc:
        raise HTTPException(status_code=400, detail={
            "code": "job_template_unsupported_version", "message": str(exc),
        }) from exc
    except JobTemplateUnsafeContent as exc:
        raise HTTPException(status_code=400, detail={
            "code": "job_template_unsafe_content", "message": str(exc),
        }) from exc
    except JobTemplateReferenceUnresolved as exc:
        raise HTTPException(status_code=400, detail={
            "code": "job_template_task_unresolved", "message": str(exc),
        }) from exc
    except JobTemplateError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "job_template_invalid", "message": str(exc),
        }) from exc
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except (JobReviewRequired, JobConditionsNotQualified, JobVerificationContractInvalid) as exc:
        raise _acceptance_error(exc) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Job creation not authorized") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "automation.jobs.import_template.failed",
            extra={"user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to import job template") from exc


@router.get("/{job_id}/template")
async def export_job_template(
    job_id: str,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        return await job_service.export_job_template(job_id, user_context=user)
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    except JobTemplateExportUnavailable as exc:
        raise HTTPException(status_code=409, detail={
            "code": "job_template_export_unavailable", "message": str(exc),
        }) from exc
    except JobTemplateError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "job_template_invalid", "message": str(exc),
        }) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            "automation.jobs.export_template.failed",
            extra={"job_id": job_id, "user_id": user.user_id, "tenant_id": user.tenant_id},
        )
        raise HTTPException(status_code=500, detail="Failed to export job template") from exc


@router.get("/{job_id}", response_model=JobDefinitionResponse)
async def get_job(
    job_id: str,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        record = await job_service.get_job(job_id, user)
        if record is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return JobDefinitionResponse(**record)
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            "automation.jobs.get.failed",
            extra={
                "job_id": job_id,
                "user_id": user.user_id,
                "tenant_id": user.tenant_id,
            },
        )
        raise HTTPException(status_code=500, detail="Failed to get job") from exc


@router.get("/{job_id}/interruption-evidence", response_model=JobInterruptionEvidenceResponse)
async def get_job_interruption_evidence(
    job_id: str,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        return await job_service.get_job_interruption_evidence(job_id, user=user)
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    except AutomationTaskExecutionForbidden as exc:
        raise HTTPException(status_code=403, detail="Job evidence not authorized") from exc
    except Exception as exc:
        logger.exception("automation.jobs.evidence.unavailable",
                         extra={"job_id": job_id, "tenant_id": user.tenant_id})
        raise HTTPException(status_code=503, detail="Job execution evidence unavailable") from exc


class JobAbandonmentRequest(BaseModel):
    expected_revision: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    acknowledge_unknown_effects: Literal[True]


@router.post("/{job_id}/abandon-interruption", response_model=JobDefinitionResponse)
async def abandon_interrupted_job(
    job_id: str,
    request: JobAbandonmentRequest,
    user: UserData = Depends(get_current_user_with_session_witness),
    job_service: JobService = Depends(get_job_service),
):
    try:
        record = await job_service.abandon_interrupted_job(
            job_id, user=user, expected_revision=request.expected_revision,
            acknowledge_unknown_effects=request.acknowledge_unknown_effects,
        )
        return JobDefinitionResponse(**record)
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    except AutomationTaskExecutionForbidden as exc:
        raise HTTPException(status_code=403, detail="Job reconciliation not authorized") from exc
    except JobBusyError as exc:
        raise HTTPException(status_code=409, detail="Claim changed or is not eligible for abandonment") from exc
    except Exception as exc:
        logger.exception("automation.jobs.abandon.failed",
                         extra={"job_id": job_id, "tenant_id": user.tenant_id})
        raise HTTPException(status_code=503, detail="Job abandonment outcome unavailable; refresh evidence") from exc


@router.delete("/{job_id}")
async def delete_job(
    job_id: str,
    user: UserData = Depends(get_current_user),
    job_service: JobService = Depends(get_job_service),
):
    try:
        if not await job_service.delete_job(job_id, user_context=user):
            raise HTTPException(status_code=404, detail="Job not found or unavailable for deletion")
        return {"message": f"Job {job_id} deleted successfully"}
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            "automation.jobs.delete.failed",
            extra={
                "job_id": job_id,
                "user_id": user.user_id,
                "tenant_id": user.tenant_id,
            },
        )
        raise HTTPException(status_code=500, detail="Failed to delete job") from exc


@router.post("/{job_id}/execute")
async def execute_job(
    job_id: str,
    execution_request: JobExecutionRequest,
    user: UserData = Depends(get_current_user_with_session_witness),
    job_service: JobService = Depends(get_job_service),
):
    try:
        return await job_service.execute_job(
            job_id, user_context=user, idempotency_key=execution_request.idempotency_key,
            **execution_request.model_dump(include={"expected_revision"}, exclude_none=True),
        )
    except JobRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "job_revision_conflict"}) from exc
    except LegacyAutomationMigrationRequired as exc:
        raise _migration_required(exc) from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    except AutomationTaskExecutionForbidden as exc:
        raise HTTPException(status_code=403, detail="Job execution not authorized") from exc
    except TaskExecutionRequestConflict as exc:
        detail = {"code": "execution_request_consumed", "message": str(exc)}
        if exc.execution_id is not None:
            detail["execution_id"] = exc.execution_id
        raise HTTPException(status_code=409, detail=detail) from exc
    except JobReferenceRecoveryRequired as exc:
        raise HTTPException(status_code=409, detail={
            "code": "job_reference_recovery_required", "message": str(exc),
        }) from exc
    except (JobBusyError, JobClaimLost) as exc:
        raise HTTPException(status_code=409, detail="Job has an active or unreconciled execution") from exc
    except WorkflowCapabilityUnavailable as exc:
        raise _capability_unavailable_error(exc) from exc
    except (JobReviewRequired, JobVerificationFailed, JobVerificationContractInvalid) as exc:
        raise _acceptance_error(exc) from exc
    except JobExecutionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "automation.jobs.execute.failed",
            extra={
                "job_id": job_id,
                "user_id": user.user_id,
                "tenant_id": user.tenant_id,
            },
        )
        raise HTTPException(status_code=500, detail="Failed to execute job") from exc
