"""Durable multi-step automation job service.

Job definitions live in PostgreSQL and every AI-bearing step delegates to the
canonical ChatRuntime task adapter. The one-time legacy JSON cutover is guarded
explicitly so pre-existing definitions never disappear silently or leak across
tenants.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionStatus
from ai_karen_engine.core.runtime.task_execution import (
    build_task_execution_context, execute_task_definition,
    task_structured_output_qualified,
)
from ai_karen_engine.core.runtime.task_output_verification import (
    assess_structured_output, validate_contract, OutputVerificationContractError,
)
from ai_karen_engine.services.automation.execution import (
    AutomationTaskExecutionForbidden, bounded_evidence_ref, bounded_source_ref,
    owned_execution_authorizer, owned_execution_claim_settings, ScheduledSourceClaim,
    scheduled_source_authorizer,
)
from ai_karen_engine.services.automation.job_conditions import validate_job_condition, condition_matches
from ai_karen_engine.services.automation.claim_lease import (
    ClaimLeaseLost, run_with_claim_heartbeat,
)
from ai_karen_engine.persistence.repositories.automation_repository import (
    SqlAutomationRepository,
    JobReferenceRecoveryRequired,
    JobRevisionConflictError,
    compute_job_revision,
    get_automation_repository,
    job_machine_verification_receipt,
)
from ai_karen_engine.services.automation.job_bindings import (
    JobBindingError,
    normalize_step_inputs,
    resolve_step_inputs,
)
from ai_karen_engine.services.automation.legacy_job_migration import (
    LegacyAutomationMigrationRequired,
    assert_legacy_job_cutover_complete,
)
from ai_karen_engine.services.automation.job_templates import (
    JobTemplateDocument,
    JobTemplateError,
    JobTemplateExportUnavailable,
    JobTemplateInvalid,
    JobTemplateReferenceUnresolved,
    JobTemplateStep,
    JobTemplateUnsupportedVersion,
    JobTemplateUnsafeContent,
    build_job_template_document,
    job_record_step_to_template_step,
    parse_job_template_document,
    render_template_to_job_request,
)
from ai_karen_engine.services.automation.workflow_capabilities import (
    WORKFLOW_PROVIDER_ID,
    WorkflowCapabilityUnavailable,
    evaluate_search_capability_eligibility,
    execute_workflow_capability,
    is_known_workflow_capability,
    normalize_workflow_capability_config,
    validate_workflow_capability_bindings,
    workflow_capability_display_name,
    workflow_capability_output_contract,
)


class JobNotFoundError(LookupError):
    """Tenant-scoped job definition does not exist."""


class JobExecutionError(RuntimeError):
    """Job execution failed."""


class JobBusyError(JobExecutionError):
    """The job has a running or unreconciled claim."""


class JobReviewRequired(JobExecutionError):
    """A saved task requires standalone human review, not unattended execution."""


class JobVerificationFailed(JobExecutionError):
    """A saved task's required machine output contract did not pass."""


class JobVerificationContractInvalid(JobExecutionError):
    """A stored task verification contract cannot be safely evaluated."""


class JobConditionsNotQualified(JobExecutionError):
    """Conditional steps require a task runtime that produces verified structured output."""


class JobClaimLost(ClaimLeaseLost, JobExecutionError):
    """A job no longer owns the execution under which it started."""


logger = logging.getLogger(__name__)


class JobService:
    """Canonical product-level owner for durable multi-step automation jobs."""

    def __init__(
        self,
        repository: Optional[SqlAutomationRepository] = None,
        *,
        plugin_service: Optional[Any] = None,
    ) -> None:
        self._repository = repository or get_automation_repository()
        self._plugin_service = plugin_service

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

    @staticmethod
    def _validate_unattended_step(task: Mapping[str, Any], index: int) -> Dict[str, Any]:
        """Shared saved-step admission for execution, authoring and discovery."""
        # Explicit human acceptance criteria have a standalone governed review
        # path. Jobs do not yet have a resumable, owner-bound review state.
        if str(task.get("acceptanceCriteria") or "").strip():
            raise JobReviewRequired(
                f"Job step {index + 1} requires human review. Run it in Task Management instead."
            )
        try:
            return copy.deepcopy(validate_contract(task.get("verificationContract")))
        except OutputVerificationContractError as exc:
            raise JobVerificationContractInvalid(
                f"Job step {index + 1} has an invalid verification contract."
            ) from exc

    async def _hydrate_job(
        self, record: Dict[str, Any], *, user: UserData,
    ) -> Dict[str, Any]:
        """Attach owner-scoped display data without creating a second authority."""
        # Some internal ownership probes intentionally return a minimal identity
        # record. Preserve that contract; only hydrate real job rows that carry
        # the persisted task-step collection.
        if "tasks" not in record:
            return record
        hydrated_steps: List[Dict[str, Any]] = []
        for raw_step in record.get("tasks") or []:
            step = raw_step if isinstance(raw_step, dict) else {}
            if step.get("step_kind") == "capability":
                capability_id = str(step.get("capability_id") or "").strip()
                config = dict(step.get("config") or {}) if isinstance(step.get("config"), dict) else {}
                hydrated_steps.append({
                    "step_kind": "capability",
                    "capability_id": capability_id or None,
                    "provider_id": str(step.get("provider_id") or WORKFLOW_PROVIDER_ID),
                    "config": config,
                    "name": workflow_capability_display_name(capability_id) if capability_id else "Unavailable capability",
                    "primaryAgent": None,
                    "instructions": None,
                    **({"inputs": step.get("inputs")} if step.get("inputs") else {}),
                })
                continue
            task_id = str(step.get("task_id") or "").strip()
            task = (
                await self._repository.get_task(
                    task_id, str(user.tenant_id), created_by=str(user.user_id),
                )
                if task_id else None
            )
            if task is None:
                # A missing saved definition is a durable integrity failure;
                # never revive untrusted inline fields from an old job row.
                hydrated_steps.append({
                    "task_id": task_id or None,
                    "name": "Unavailable task",
                    "primaryAgent": None,
                    "instructions": None,
                })
                continue
            instructions = str(
                step.get("instructions")
                or task.get("primaryAgentInstructions")
                or task.get("description")
                or ""
            ).strip() or None
            hydrated_steps.append({
                "task_id": task_id or None,
                "name": task.get("name"),
                "primaryAgent": task.get("primaryAgent"),
                "instructions": instructions,
                **(
                    {"when": step.get("when"), "else_task_id": step.get("else_task_id")}
                    if step.get("when") is not None else {}
                ),
                **({"inputs": step.get("inputs")} if step.get("inputs") else {}),
                **({"review_required": True} if str(task.get("acceptanceCriteria") or "").strip() else {}),
            })
        acceptance_error = record.get("last_error")
        return {**record, "tasks": hydrated_steps, "last_acceptance_failure": (
            acceptance_error if acceptance_error in {
                "JobReviewRequired", "JobVerificationFailed", "JobVerificationContractInvalid",
            } else None
        )}

    async def list_jobs(self, user_context: Any) -> List[Dict[str, Any]]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        records = await self._repository.list_jobs(
            str(user.tenant_id), created_by=str(user.user_id)
        )
        return [
            await self._hydrate_job(record, user=user)
            for record in records
        ]

    async def get_job(
        self, job_id: str, user_context: Any
    ) -> Optional[Dict[str, Any]]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        record = await self._repository.get_job(
            job_id, str(user.tenant_id), created_by=str(user.user_id)
        )
        return (
            await self._hydrate_job(record, user=user)
            if record is not None else None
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

    async def _normalize_job_payload(
        self, job_data: Dict[str, Any], *, user: UserData
    ) -> Dict[str, Any]:
        from ai_karen_engine.auth.rbac_middleware import (
            Permission, get_rbac_manager,
        )
        if not get_rbac_manager().has_permission(
            user, Permission.TASK_DEFINITION_CREATE_OWN,
        ):
            raise PermissionError("job_definition_create_not_authorized")

        name = str(job_data.get("name") or "").strip()
        description = str(job_data.get("description") or "").strip()
        if not name or not description:
            raise ValueError("Job name and description are required")

        normalized_tasks: List[Dict[str, Any]] = []
        raw_tasks = list(job_data.get("tasks") or [])
        contracts: List[Dict[str, Any]] = []
        if not raw_tasks:
            raise ValueError("Job must contain at least one workflow step")
        for index, raw_step in enumerate(raw_tasks):
            if not isinstance(raw_step, dict):
                raise ValueError(f"Job step {index + 1} must be an object")
            step_kind = str(raw_step.get("step_kind") or "task").strip()
            if step_kind == "capability":
                if raw_step.get("task_id") is not None:
                    raise ValueError(f"Job step {index + 1} capability step cannot specify task_id")
                if raw_step.get("when") is not None or raw_step.get("else_task_id") is not None:
                    raise ValueError(f"Job step {index + 1} capability step does not support conditional alternate tasks")
                capability_id = str(raw_step.get("capability_id") or "").strip()
                if not is_known_workflow_capability(capability_id):
                    raise ValueError(f"Job step {index + 1} references an unsupported capability")
                provider_id = str(raw_step.get("provider_id") or WORKFLOW_PROVIDER_ID).strip()
                if provider_id != WORKFLOW_PROVIDER_ID:
                    raise ValueError(f"Job step {index + 1} references an unsupported workflow provider")
                normalized_config = normalize_workflow_capability_config(
                    capability_id, raw_step.get("config"),
                )
                eligibility = await evaluate_search_capability_eligibility(
                    user, plugin_service=self._plugin_service,
                )
                if not eligibility.supported:
                    raise WorkflowCapabilityUnavailable(
                        eligibility.reason_code or "capability_unavailable",
                        eligibility.reason or f"Job step {index + 1} capability is unavailable",
                    )
                contracts.append(workflow_capability_output_contract(capability_id))
                try:
                    step_inputs = normalize_step_inputs(
                        raw_step.get("inputs"), step_index=index,
                        step_contracts=contracts,
                    )
                    validate_workflow_capability_bindings(capability_id, step_inputs)
                except (JobBindingError, ValueError) as exc:
                    raise ValueError(str(exc)) from exc
                for binding in step_inputs:
                    source_step = int(binding["source"]["step"])
                    if raw_tasks[source_step].get("when") is not None:
                        raise ValueError(
                            f"Job step {index + 1} input {binding['name']!r} cannot bind "
                            "from a conditional step; its output contract depends on the branch"
                        )
                normalized_tasks.append({
                    "step_kind": "capability",
                    "provider_id": WORKFLOW_PROVIDER_ID,
                    "capability_id": capability_id,
                    "config": normalized_config,
                    **({"inputs": step_inputs} if step_inputs else {}),
                })
                continue
            if step_kind != "task":
                raise ValueError(f"Job step {index + 1} has an unsupported step_kind")
            if raw_step.get("capability_id") is not None or raw_step.get("config") is not None:
                raise ValueError(f"Job step {index + 1} saved task cannot specify capability_id or config")
            task_id = str(raw_step.get("task_id") or "").strip()
            if not task_id:
                raise ValueError(
                    f"Job step {index + 1} must reference a saved task definition"
                )
            task = await self._repository.get_task(
                task_id, str(user.tenant_id), created_by=str(user.user_id),
            )
            if task is None:
                raise ValueError(
                    f"Job step {index + 1} task is not found or unavailable"
                )
            contracts.append(self._validate_unattended_step(task, index))
            condition = validate_job_condition(raw_step.get("when"), index, raw_tasks, contracts)
            if condition is not None and not task_structured_output_qualified():
                raise JobConditionsNotQualified(
                    f"Job step {index + 1} requires a structured-output capable task runtime."
                )
            alternate = str(raw_step.get("else_task_id") or "").strip()
            if condition is not None:
                alternate_task = await self._repository.get_task(
                    alternate, str(user.tenant_id), created_by=str(user.user_id),
                ) if alternate else None
                if alternate_task is None:
                    raise ValueError(f"Job step {index + 1} requires an owned alternate task")
                self._validate_unattended_step(alternate_task, index)
            elif alternate:
                raise ValueError(f"Job step {index + 1} has an alternate without a condition")
            instructions = str(raw_step.get("instructions") or "").strip()
            if len(instructions) > 4000:
                raise ValueError(
                    f"Job step {index + 1} instructions exceed 4000 characters"
                )
            try:
                step_inputs = normalize_step_inputs(
                    raw_step.get("inputs"), step_index=index,
                    step_contracts=contracts,
                )
            except JobBindingError as exc:
                raise ValueError(str(exc)) from exc
            for binding in step_inputs:
                source_step = int(binding["source"]["step"])
                if raw_tasks[source_step].get("when") is not None:
                    raise ValueError(
                        f"Job step {index + 1} input {binding['name']!r} cannot bind "
                        "from a conditional step; its output contract depends on the branch"
                    )
            normalized_tasks.append({
                "task_id": task_id,
                "instructions": instructions,
                **({"inputs": step_inputs} if step_inputs else {}),
                **({"when": condition, "else_task_id": alternate} if condition is not None else {}),
            })
        return {
            "name": name,
            "description": description,
            "tasks": normalized_tasks,
            "trigger": str(job_data.get("trigger") or "Manual Run"),
        }

    async def create_job(
        self,
        job_data: Dict[str, Any],
        *,
        user_context: Any,
    ) -> Dict[str, Any]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        normalized = await self._normalize_job_payload(job_data, user=user)
        record = {"id": f"job_{uuid.uuid4().hex[:12]}", **normalized}
        created = await self._repository.create_job(
            tenant_id=str(user.tenant_id),
            created_by=str(user.user_id),
            record=record,
        )
        if "revision" not in created:
            created["revision"] = compute_job_revision(created)
        return await self._hydrate_job(created, user=user)

    async def update_job(
        self,
        job_id: str,
        job_data: Dict[str, Any],
        *,
        expected_revision: str,
        user_context: Any,
    ) -> Dict[str, Any]:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        revision = str(expected_revision or "").strip()
        if not revision:
            raise ValueError("expected_revision is required")
        normalized = await self._normalize_job_payload(job_data, user=user)
        updated = await self._repository.update_job(
            job_id,
            str(user.tenant_id),
            created_by=str(user.user_id),
            expected_revision=revision,
            updates=normalized,
        )
        if updated is None:
            raise JobNotFoundError("Job not found")
        if "revision" not in updated:
            updated["revision"] = compute_job_revision(updated)
        return await self._hydrate_job(updated, user=user)

    async def delete_job(self, job_id: str, *, user_context: Any) -> bool:
        self._assert_legacy_cutover()
        user = self._user(user_context)
        return await self._repository.delete_job(
            job_id, str(user.tenant_id), created_by=str(user.user_id)
        )

    async def export_job_template(
        self, job_id: str, *, user_context: Any,
    ) -> Dict[str, Any]:
        """Owner-scoped portable representation of a stored job definition.

        The document is constructed from an explicit allowlist — never a
        copy or a filter of the stored record — so tenant ids, user ids,
        job ids, revisions, statuses and execution evidence cannot travel.
        Task references become task-library names; an unresolvable
        reference fails closed instead of exporting a broken template.
        """
        self._assert_legacy_cutover()
        user = self._user(user_context)
        record = await self._repository.get_job(
            job_id, str(user.tenant_id), created_by=str(user.user_id)
        )
        if record is None:
            raise JobNotFoundError("Job not found")
        raw_steps = [
            step if isinstance(step, dict) else {}
            for step in record.get("tasks") or []
        ]
        if not raw_steps:
            raise JobTemplateExportUnavailable("Job has no steps to export")
        if any(step.get("step_kind") == "capability" for step in raw_steps):
            raise JobTemplateExportUnavailable(
                "Jobs containing capability steps cannot be exported as task-only templates yet"
            )

        resolved_name_ids: Dict[str, str] = {}

        async def _library_name(task_id: Any, index: int, role: str) -> str:
            clean_id = str(task_id or "").strip()
            task = (
                await self._repository.get_task(
                    clean_id, str(user.tenant_id), created_by=str(user.user_id),
                )
                if clean_id else None
            )
            name = str((task or {}).get("name") or "").strip()
            if task is None or not name:
                raise JobTemplateExportUnavailable(
                    f"Job step {index + 1} {role} task is unavailable; "
                    "the template would carry an unresolvable reference"
                )
            known_id = resolved_name_ids.setdefault(name, clean_id)
            if known_id != clean_id:
                raise JobTemplateExportUnavailable(
                    f"Distinct saved tasks share the name {name!r}; "
                    "the template reference would be ambiguous"
                )
            return name

        steps: List[JobTemplateStep] = []
        for index, raw_step in enumerate(raw_steps):
            primary_name = await _library_name(raw_step.get("task_id"), index, "primary")
            condition = raw_step.get("when")
            alternate_name: Optional[str] = None
            if condition is not None:
                alternate_id = str(raw_step.get("else_task_id") or "").strip()
                if not alternate_id:
                    raise JobTemplateExportUnavailable(
                        f"Job step {index + 1} condition has no alternate task to export"
                    )
                alternate_name = await _library_name(alternate_id, index, "alternate")
            steps.append(job_record_step_to_template_step(
                raw_step, primary_name=primary_name, alternate_name=alternate_name,
            ))
        return build_job_template_document(
            name=str(record.get("name") or ""),
            description=str(record.get("description") or ""),
            trigger=str(record.get("trigger") or "Manual Run"),
            steps=steps,
            exported_at=datetime.now(timezone.utc).isoformat(),
        )

    async def import_job_template(
        self, document: Any, *, task_map: Mapping[str, str],
        name: Optional[str] = None, description: Optional[str] = None,
        user_context: Any,
    ) -> Dict[str, Any]:
        """Create a new manual job definition from a portable template.

        Validation and name resolution happen here; creation happens through
        the canonical ``create_job`` gates (RBAC, owned-task resolution,
        unattended eligibility, verification contracts, condition
        qualification). Importing never schedules and never executes.
        """
        self._assert_legacy_cutover()
        parsed = parse_job_template_document(document)
        job_data = render_template_to_job_request(
            parsed, task_map, name=name, description=description,
        )
        return await self.create_job(job_data, user_context=user_context)

    async def execute_job(
        self, job_id: str, user_context: Any, *, idempotency_key: uuid.UUID,
        expected_revision: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Manual execution requires an original authenticated session."""
        if not isinstance(user_context, UserData):
            raise AutomationTaskExecutionForbidden("job_authenticated_principal_required")
        if not isinstance(idempotency_key, uuid.UUID) or idempotency_key.version != 4:
            raise ValueError("A UUIDv4 execution request key is required")
        return await self._execute_job(
            job_id, user_context, require_session=True, idempotency_key=idempotency_key,
            expected_revision=expected_revision,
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
        expected_revision: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run serial steps through ChatRuntime under one exclusive job lease."""
        self._assert_legacy_cutover()
        user = self._user(user)
        tenant_id, owner_id = str(user.tenant_id), str(user.user_id)
        owned = await self._repository.get_job(job_id, tenant_id, created_by=owner_id)
        if owned is None:
            raise JobNotFoundError("Job not found")
        if not require_session and any(
            isinstance(step, dict) and step.get("step_kind") == "capability"
            for step in (owned.get("tasks") or [])
        ):
            raise WorkflowCapabilityUnavailable(
                "scheduled_capability_unqualified",
                "Scheduled execution of capability steps is not yet qualified; run manually in Automation Studio.",
            )
        lease_seconds, heartbeat_seconds = owned_execution_claim_settings()
        claim_token = str(uuid.uuid4())
        request_id = f"job:{idempotency_key}"
        context = build_task_execution_context(
            job_id, user=user, request_id=request_id, correlation_id=request_id,
        ) if require_session else None
        authorize = owned_execution_authorizer(user, context=context)
        authorize_source = None if require_session else scheduled_source_authorizer(
            source_claim, user=user, job_type="Job", target_id=job_id,
            occurrence_key=idempotency_key,
        )

        job = await self._repository.mark_job_running(
            job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
            lease_seconds=lease_seconds, authorize_claim=authorize,
            idempotency_key=idempotency_key,
            **({"expected_revision": expected_revision} if expected_revision is not None else {}),
            **({"authorize_source": authorize_source} if authorize_source is not None else {}),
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
            if not require_session and any(
                isinstance(step, dict) and step.get("step_kind") == "capability"
                for step in steps
            ):
                raise WorkflowCapabilityUnavailable(
                    "scheduled_capability_unqualified",
                    "Scheduled execution of capability steps is not yet qualified; run manually in Automation Studio.",
                )

            async def resolve_step(index: int, step: Dict[str, Any]) -> tuple[str, str, Dict[str, Any], Dict[str, Any]]:
                step_kind = str(step.get("step_kind") or "task").strip()
                if step_kind == "capability":
                    capability_id = str(step.get("capability_id") or "").strip()
                    if not is_known_workflow_capability(capability_id):
                        raise JobExecutionError(f"Job step {index + 1} references an unsupported capability")
                    try:
                        normalized_config = normalize_workflow_capability_config(
                            capability_id, step.get("config"),
                        )
                        validate_workflow_capability_bindings(
                            capability_id, step.get("inputs") or [],
                        )
                    except ValueError as exc:
                        raise JobExecutionError(str(exc)) from exc
                    eligibility = await evaluate_search_capability_eligibility(
                        user, plugin_service=self._plugin_service,
                    )
                    if not eligibility.supported:
                        raise WorkflowCapabilityUnavailable(
                            eligibility.reason_code or "capability_unavailable",
                            eligibility.reason or f"Job step {index + 1} capability is unavailable",
                        )
                    contract = copy.deepcopy(
                        validate_contract(workflow_capability_output_contract(capability_id))
                    )
                    return "capability", capability_id, {"config": normalized_config}, contract

                task_id = str(step.get("task_id") or "").strip()
                if not task_id:
                    raise JobExecutionError(f"Job step {index + 1} has no saved task definition reference")
                saved_task = await self._repository.get_task(task_id, tenant_id, created_by=owner_id)
                if saved_task is None:
                    raise JobExecutionError(f"Job step {index + 1} task is unavailable")
                return "task", task_id, saved_task, self._validate_unattended_step(saved_task, index)

            # Check every step before any AI-bearing or network dispatch. Then
            # re-resolve at each step because definitions and policy can change.
            contracts = []
            for index, step in enumerate(steps):
                step_kind, _, _, contract = await resolve_step(index, step)
                contracts.append(contract)
                condition = validate_job_condition(step.get("when"), index, steps, contracts)
                alternate = str(step.get("else_task_id") or "").strip()
                if condition is not None:
                    if step_kind == "capability":
                        raise JobExecutionError("Capability steps do not support conditional alternate tasks")
                    await resolve_step(index, {"task_id": alternate})
                elif alternate:
                    raise JobExecutionError("Alternate task requires a condition")
            observed_outputs: Dict[int, Dict[str, Any]] = {}
            observed_results: Dict[int, Any] = {}
            accepted_steps: set[int] = set()
            for index, step in enumerate(steps):
                # Check authority again before each step. This is not a grant
                # of tool permissions or a new session witness.
                if not await renew():
                    raise JobClaimLost("Job execution lost its durable ownership")
                condition = validate_job_condition(step.get("when"), index, steps, contracts)
                chosen = step
                if condition is not None:
                    try:
                        matches = condition_matches(condition, observed_outputs)
                    except ValueError as exc:
                        raise JobExecutionError(str(exc)) from exc
                    if not matches:
                        chosen = {**step, "task_id": step["else_task_id"]}
                step_kind, step_ref, step_target, contract = await resolve_step(index, chosen)
                contracts[index] = contract
                try:
                    bound_inputs, binding_receipts = resolve_step_inputs(
                        step.get("inputs") or [], results=observed_results,
                        accepted_steps=accepted_steps,
                    )
                except JobBindingError as exc:
                    raise JobExecutionError(
                        f"Job step {index + 1} input binding failed: {exc}"
                    ) from exc
                if step_kind == "capability" and bound_inputs:
                    try:
                        effective = {**step_target["config"], **bound_inputs}
                        step_target = {
                            "config": normalize_workflow_capability_config(step_ref, effective)
                        }
                    except ValueError as exc:
                        raise JobExecutionError(
                            f"Job step {index + 1} bound capability input is invalid: {exc}"
                        ) from exc
                correlation_id = f"job:{claim_token}:step:{index}"
                # Reuse the verifier's canonical contract commitment. This
                # empty-observation assessment is not an execution result and
                # only its contract digest is stored at dispatch.
                contract_hash = assess_structured_output(
                    contract, None, runtime_status="ok", degraded=False,
                ).get("contract_sha256")
                # The dispatch marker commits before execution. If its
                # commit is uncertain, do not invoke runtime or clear the claim.
                unresolved_step = True
                try:
                    dispatched = await self._repository.record_job_step(
                        job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                        step_index=index, phase="dispatch", task_definition_id=step_ref, authorize_start=authorize,
                        verification_contract_sha256=contract_hash,
                    )
                except AutomationTaskExecutionForbidden:
                    # The transaction guard denied before writing dispatch.
                    unresolved_step = False
                    raise
                except Exception as exc:
                    raise JobClaimLost("Job step dispatch evidence unavailable") from exc
                if not dispatched:
                    raise JobClaimLost("Job step dispatch lost its durable ownership")

                if step_kind == "capability":
                    step_name = workflow_capability_display_name(step_ref)
                    capability_error: Optional[WorkflowCapabilityUnavailable] = None
                    try:
                        outcome = await execute_workflow_capability(
                            capability_id=step_ref,
                            config=step_target["config"],
                            user=user,
                            correlation_id=correlation_id,
                            session_id=(context.session_id if context is not None else None),
                            bound_inputs=bound_inputs or None,
                            plugin_service=self._plugin_service,
                        )
                    except WorkflowCapabilityUnavailable as exc:
                        capability_error = exc
                        from ai_karen_engine.services.automation.workflow_capabilities import (
                            CapabilityStepOutcome,
                        )
                        outcome = CapabilityStepOutcome(
                            correlation_id=correlation_id,
                            status="error",
                            success=False,
                            answer="",
                            degraded=True,
                            degradation_reason=exc.reason_code,
                        )
                    if outcome.correlation_id != correlation_id:
                        raise JobClaimLost("Job step runtime identity could not be established")
                    verification = job_machine_verification_receipt(assess_structured_output(
                        contract, outcome.structured_content,
                        runtime_status=outcome.status,
                        degraded=bool(outcome.degraded),
                    ))
                    accepted = outcome.success and verification["status"] != "failed"
                    try:
                        observed = await self._repository.record_job_step(
                            job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                            step_index=index, phase="observed", task_definition_id=step_ref,
                            runtime_status=outcome.status, runtime_completed=outcome.success,
                            machine_verification=verification,
                            input_bindings=binding_receipts,
                        )
                    except Exception as exc:
                        raise JobClaimLost("Job step result evidence unavailable") from exc
                    if not observed:
                        raise JobClaimLost("Job step result lost its durable ownership")
                    unresolved_step = False
                    results.append({
                        "step": step_name,
                        **({"executed_revision": expected_revision} if expected_revision is not None else {}),
                        "step_kind": "capability",
                        "task_definition_id": step_ref,
                        "capability_id": step_ref,
                        "success": outcome.success,
                        "accepted": accepted,
                        "machine_verification": verification,
                        "runtime_task_id": outcome.correlation_id,
                        "status": outcome.status,
                        "response": outcome.answer if outcome.success else None,
                        "degraded": bool(outcome.degraded),
                        "degradation_reason": outcome.degradation_reason,
                        "actual_provider": bounded_evidence_ref(outcome.actual_provider),
                        "actual_model": None,
                        "source_count": len(outcome.sources),
                        "citation_count": len(outcome.citations),
                        "sources": [bounded_source_ref(item) for item in outcome.sources[:20]],
                        "input_bindings": binding_receipts,
                    })
                    if capability_error is not None:
                        raise capability_error
                    if not outcome.success:
                        raise JobExecutionError(f"Job step {index + 1} did not complete")
                    observed_results[index] = outcome
                    if accepted:
                        accepted_steps.add(index)
                    if accepted and verification["status"] == "passed" and isinstance(outcome.structured_content, dict):
                        observed_outputs[index] = copy.deepcopy(outcome.structured_content)
                    if not accepted:
                        raise JobVerificationFailed(f"Job step {index + 1} failed its required machine verification.")
                    continue

                saved_task = step_target
                step_name = str(saved_task.get("name") or f"Step {index + 1}")
                # Preserve the saved Task Definition as the source of truth while
                # giving this job step a distinct runtime identity.
                inline_task = dict(saved_task)
                inline_task["id"] = f"{job_id}:step:{index}"
                inline_task["tenant_id"] = tenant_id
                inline_task["created_by"] = owner_id
                inline_task["verificationContract"] = copy.deepcopy(contract)
                instructions = str(step.get("instructions") or "").strip()
                if instructions:
                    inline_task["primaryAgentInstructions"] = instructions
                runtime_kwargs = {
                    "user": user, "request_id": correlation_id,
                    "correlation_id": correlation_id,
                }
                if bound_inputs:
                    runtime_kwargs["bound_inputs"] = bound_inputs
                runtime_result = await execute_task_definition(
                    inline_task, **runtime_kwargs,
                )
                if runtime_result.metadata.correlation_id != correlation_id:
                    raise JobClaimLost("Job step runtime identity could not be established")
                answer_present = bool(
                    runtime_result.answer and runtime_result.answer.strip()
                )
                # A qualified fallback engine may complete a step when it
                # returns usable output and the runtime reports the fallback
                # provenance. A bare degraded status without that provenance
                # still fails closed, and every accepted fallback is recorded
                # as degraded evidence, never as a normal completion.
                eligible_fallback = (
                    runtime_result.status == ChatExecutionStatus.DEGRADED
                    and bool(runtime_result.metadata.degraded_mode)
                    and str(runtime_result.metadata.degradation_reason or "")
                    in {"model_engine_fallback", "provider_fallback"}
                    and answer_present
                )
                success = (
                    runtime_result.status == ChatExecutionStatus.OK
                    and not runtime_result.metadata.degraded_mode
                    and answer_present
                ) or eligible_fallback
                verification = job_machine_verification_receipt(assess_structured_output(
                    contract, runtime_result.structured_content,
                    runtime_status=runtime_result.status.value,
                    degraded=bool(runtime_result.metadata.degraded_mode),
                ))
                accepted = success and verification["status"] != "failed"
                try:
                    observed = await self._repository.record_job_step(
                        job_id, tenant_id, created_by=owner_id, claim_token=claim_token,
                        step_index=index, phase="observed", task_definition_id=step_ref,
                        runtime_status=runtime_result.status.value, runtime_completed=success,
                        machine_verification=verification,
                        input_bindings=binding_receipts,
                    )
                except Exception as exc:
                    raise JobClaimLost("Job step result evidence unavailable") from exc
                if not observed:
                    raise JobClaimLost("Job step result lost its durable ownership")
                unresolved_step = False
                results.append({
                    "step": step_name,
                    **({"executed_revision": expected_revision} if expected_revision is not None else {}),
                    "task_definition_id": step_ref,
                    "success": success,
                    "accepted": accepted,
                    "machine_verification": verification,
                    "runtime_task_id": runtime_result.metadata.correlation_id,
                    "status": runtime_result.status.value,
                    "response": runtime_result.answer if success else None,
                    "degraded": bool(runtime_result.metadata.degraded_mode),
                    "degradation_reason": runtime_result.metadata.degradation_reason,
                    "actual_provider": bounded_evidence_ref(runtime_result.metadata.actual_provider),
                    "actual_model": bounded_evidence_ref(runtime_result.metadata.actual_model),
                    "source_count": len(runtime_result.sources),
                    "citation_count": len(runtime_result.citations),
                    "sources": [bounded_source_ref(item) for item in runtime_result.sources[:20]],
                    "input_bindings": binding_receipts,
                })
                if not success:
                    raise JobExecutionError(f"Job step {index + 1} did not complete")
                observed_results[index] = runtime_result
                if accepted:
                    accepted_steps.add(index)
                if accepted and verification["status"] == "passed" and isinstance(runtime_result.structured_content, dict):
                    observed_outputs[index] = copy.deepcopy(runtime_result.structured_content)
                if not accepted:
                    raise JobVerificationFailed(f"Job step {index + 1} failed its required machine verification.")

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
    "JobReviewRequired",
    "JobVerificationFailed",
    "JobVerificationContractInvalid",
    "JobBusyError",
    "JobReferenceRecoveryRequired",
    "JobClaimLost",
    "JobNotFoundError",
    "JobService",
    "LegacyAutomationMigrationRequired",
    "JobTemplateError",
    "JobTemplateInvalid",
    "JobTemplateUnsupportedVersion",
    "JobTemplateUnsafeContent",
    "JobTemplateReferenceUnresolved",
    "JobTemplateExportUnavailable",
    "JobTemplateDocument",
    "JobTemplateStep",
    "get_job_service",
]
