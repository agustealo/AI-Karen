"""First-party extension adapters for Karen's native Tasks and Jobs services.

These adapters wrap ``AutomationDefinitionService`` and ``JobService`` behind the
provider-independent ``TaskProviderAdapter`` and ``WorkflowProviderAdapter``
contracts without introducing a second database store, scheduler, or executor.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.extensions.automation.contracts import (
    AutomationCapabilityCategory,
    AutomationCapabilityDescriptor,
    AutomationProviderConnection,
    AutomationUnsupportedOperationError,
    NormalizedExecutionReceipt,
    NormalizedTaskRecord,
    NormalizedWorkflowBinding,
    NormalizedWorkflowDefinition,
    NormalizedWorkflowEdge,
    NormalizedWorkflowNode,
    TaskCapabilitySet,
    WorkflowBindingReceipt,
    WorkflowCapabilitySet,
)
from ai_karen_engine.services.automation.definitions import (
    AutomationDefinitionService,
    AutomationNotFoundError,
    get_automation_definition_service,
)
from ai_karen_engine.core.runtime.task_output_verification import (
    OutputVerificationContractError,
    validate_contract,
)
from ai_karen_engine.services.automation.job_bindings import StepInput
from ai_karen_engine.services.job_service import (
    JobNotFoundError,
    JobReviewRequired,
    JobService,
    JobVerificationContractInvalid,
    get_job_service,
)


def _require_user(user: Optional[UserData], *, connection: AutomationProviderConnection) -> UserData:
    if not isinstance(user, UserData) or not str(user.user_id or "").strip():
        raise PermissionError("Authenticated UserData is required for native automation provider")
    if not connection.enabled:
        raise PermissionError("Automation provider connection is unavailable")
    if str(user.tenant_id or "") != str(connection.tenant_id):
        raise PermissionError("Tenant mismatch between user and automation provider connection")
    return user


def _task_to_normalized(task: Mapping[str, Any], *, provider_id: str) -> NormalizedTaskRecord:
    try:
        has_verification_contract = bool(validate_contract(task.get("verificationContract")))
    except OutputVerificationContractError:
        # Corrupt historic contracts must not be advertised as usable.
        has_verification_contract = False
    return NormalizedTaskRecord(
        task_id=str(task["id"]),
        provider_id=provider_id,
        title=str(task.get("name") or task.get("id") or "Untitled task")[:240],
        description=str(task.get("description") or "")[:4000],
        status=str(task.get("status") or "ready")[:64],
        owner_scope="user",
        metadata={
            "primary_agent": task.get("primaryAgent"),
            "task_type": task.get("taskType"),
            "requires_human_review": bool(str(task.get("acceptanceCriteria") or "").strip()),
            "has_verification_contract": has_verification_contract,
        },
    )


def _sequence_edges(nodes: tuple[NormalizedWorkflowNode, ...]) -> tuple[NormalizedWorkflowEdge, ...]:
    """Project native ordered control flow and separate conditional dependencies."""
    edges = []
    for index, node in enumerate(nodes):
        if index:
            edges.append(NormalizedWorkflowEdge(
                edge_id=f"edge-seq-{index - 1}-{index}",
                source_node_id=nodes[index - 1].node_id,
                target_node_id=node.node_id,
            ))
        condition = node.config.get("when")
        if condition is not None:
            edges.append(NormalizedWorkflowEdge(
                edge_id=f"edge-cond-{index}",
                source_node_id=condition["source_node_id"],
                target_node_id=node.node_id,
                condition_field=condition["field"],
            ))
    return tuple(edges)


def _job_to_normalized(job: Mapping[str, Any], *, provider_id: str) -> NormalizedWorkflowDefinition:
    """Read the actual hydrated JobService contract, never historic mock fields."""
    steps = job["tasks"]
    if not isinstance(steps, list) or not steps:
        raise ValueError("Stored workflow has no valid task sequence")
    nodes = []
    read_only = False
    revision = job.get("revision")
    if not isinstance(revision, str) or not revision:
        raise ValueError("Stored workflow revision is unavailable")
    for idx, step in enumerate(steps):
        task_id = step.get("task_id")
        unavailable = not task_id or not step.get("primaryAgent")
        if unavailable:
            # Hydration intentionally suppresses obsolete inline task data.
            # Preserve its slot, but never offer a lossy edit of this workflow.
            read_only = True
        config = {
            "task_definition_id": task_id,
            "instructions": step.get("instruction_override", ""),
        }
        if not unavailable and "instruction_override" not in step:
            raise ValueError("Stored workflow instruction override is unavailable")
        condition = step.get("when")
        if condition is not None:
            config["when"] = {
                "source_node_id": f"step-{condition['source_step']}",
                "field": condition["field"],
                "equals": condition["equals"],
            }
            config["else_task_definition_id"] = step["else_task_id"]
        bindings = []
        for item in step.get("inputs") or []:
            binding = StepInput.model_validate(item)
            if binding.source.step >= idx:
                raise ValueError("Stored workflow binding is not an earlier step")
            bindings.append(NormalizedWorkflowBinding(
                name=binding.name,
                source_node_id=f"step-{binding.source.step}",
                field=binding.source.field,
                path=binding.source.path,
                value_type=binding.type,
                required=binding.required,
            ))
        nodes.append(NormalizedWorkflowNode(
            node_id=f"step-{idx}",
            capability_id=f"karen.task.{task_id}" if task_id else "karen.task",
            title=str(step.get("name") or f"Step {idx + 1}")[:240],
            provider_id=provider_id,
            config=config,
            inputs=tuple(bindings),
        ))
    nodes = tuple(nodes)
    return NormalizedWorkflowDefinition(
        workflow_id=str(job["id"]),
        provider_id=provider_id,
        name=str(job["name"]),
        description=str(job["description"]),
        nodes=nodes,
        edges=_sequence_edges(nodes),
        revision=revision,
        read_only=read_only,
    )


def _native_tasks(definition: NormalizedWorkflowDefinition, *, provider_id: str) -> list[dict[str, Any]]:
    """Translate a native ordered sequence without silently discarding semantics.

    JobService still validates owned task identities, structured schemas,
    conditions, bindings, authorization and revision at the actual write.
    """
    if definition.provider_id != provider_id or definition.read_only or not definition.nodes:
        raise ValueError("Workflow is not an editable native sequence")
    positions = {}
    steps = []
    for idx, node in enumerate(definition.nodes):
        if node.provider_id != provider_id or node.node_id in positions or node.position is not None:
            raise ValueError("Unsupported native workflow node identity or position")
        config = node.config
        if set(config) - {"task_definition_id", "instructions", "when", "else_task_definition_id"}:
            raise ValueError("Unsupported native workflow node configuration")
        capability = node.capability_id
        if not capability.startswith("karen.task.") or not capability.removeprefix("karen.task."):
            raise ValueError("Native workflow nodes must reference saved tasks")
        task_id = capability.removeprefix("karen.task.")
        if "task_definition_id" in config and config["task_definition_id"] != task_id:
            raise ValueError("Native workflow task reference does not match capability")
        instructions = config.get("instructions", "")
        if not isinstance(instructions, str):
            raise ValueError("Native workflow instructions must be text")
        step = {"task_id": task_id, "instructions": instructions}
        condition = config.get("when")
        if condition is not None:
            if (not isinstance(condition, Mapping)
                    or set(condition) != {"source_node_id", "field", "equals"}
                    or not isinstance(condition["source_node_id"], str)
                    or condition["source_node_id"] not in positions
                    or type(condition["equals"]) is not bool
                    or not isinstance(condition["field"], str)
                    or not 1 <= len(condition["field"]) <= 128):
                raise ValueError("Native workflow condition requires an earlier boolean source")
            alternate = config.get("else_task_definition_id")
            if not isinstance(alternate, str) or not alternate.strip():
                raise ValueError("Native workflow condition requires an alternate saved task")
            step["when"] = {
                "source_step": positions[condition["source_node_id"]],
                "field": condition["field"],
                "equals": condition["equals"],
            }
            step["else_task_id"] = alternate
        elif "else_task_definition_id" in config:
            raise ValueError("Native workflow alternate requires a condition")
        inputs = []
        for binding in node.inputs:
            if binding.source_node_id not in positions:
                raise ValueError("Native workflow binding must reference an earlier step")
            inputs.append(StepInput.model_validate({
                "name": binding.name, "type": binding.value_type, "required": binding.required,
                "source": {"step": positions[binding.source_node_id], "field": binding.field,
                           "path": binding.path},
            }).model_dump(exclude_none=True))
        if inputs:
            step["inputs"] = inputs
        steps.append(step)
        positions[node.node_id] = idx
    # A caller may omit derived visual edges, but may not submit a different
    # graph whose behavior the native sequence executor would ignore.
    if definition.edges:
        def relation(edge):
            return (edge.source_node_id, edge.target_node_id, edge.condition_field)
        expected = {relation(edge) for edge in _sequence_edges(definition.nodes)}
        actual = {relation(edge) for edge in definition.edges}
        if actual != expected or len(actual) != len(definition.edges):
            raise ValueError("Native workflow edges do not match the ordered sequence")
    return steps


class KarenNativeTaskProvider:
    """First-party TaskProviderAdapter backed by AutomationDefinitionService."""

    provider_id = "karen-tasks"

    def __init__(self, service: Optional[AutomationDefinitionService] = None) -> None:
        self._service = service or get_automation_definition_service()

    def capabilities(self) -> TaskCapabilitySet:
        return TaskCapabilitySet(
            supports_create=True,
            supports_read=True,
            supports_update=False,
            supports_delete=True,
            supports_search=True,
            supports_acceptance_criteria=True,
            supports_subagents=True,
            supports_verification_contracts=True,
        )

    async def validate_config(self, settings: Mapping[str, Any]) -> None:
        return None

    async def health(self, *, connection: AutomationProviderConnection) -> Mapping[str, Any]:
        return {
            "provider_id": self.provider_id,
            "deployment": "builtin",
            "healthy": True,
            "enabled": bool(connection.enabled),
        }

    async def list_tasks(
        self,
        *,
        connection: AutomationProviderConnection,
        user: Optional[UserData] = None,
    ) -> tuple[NormalizedTaskRecord, ...]:
        principal = _require_user(user, connection=connection)
        rows = await self._service.list_tasks(user=principal)
        return tuple(_task_to_normalized(row, provider_id=self.provider_id) for row in rows)

    async def get_task(
        self,
        *,
        connection: AutomationProviderConnection,
        task_id: str,
        user: Optional[UserData] = None,
    ) -> Optional[NormalizedTaskRecord]:
        principal = _require_user(user, connection=connection)
        try:
            row = await self._service.get_task(task_id, user=principal)
        except AutomationNotFoundError:
            return None
        return _task_to_normalized(row, provider_id=self.provider_id)

    async def create_task(
        self,
        *,
        connection: AutomationProviderConnection,
        payload: Mapping[str, Any],
        user: Optional[UserData] = None,
    ) -> NormalizedTaskRecord:
        principal = _require_user(user, connection=connection)
        created = await self._service.create_task(dict(payload), user=principal)
        return _task_to_normalized(created, provider_id=self.provider_id)

    async def update_task(
        self,
        *,
        connection: AutomationProviderConnection,
        task_id: str,
        payload: Mapping[str, Any],
        user: Optional[UserData] = None,
    ) -> NormalizedTaskRecord:
        raise AutomationUnsupportedOperationError(
            "karen-tasks does not yet support in-place task updates"
        )

    async def delete_task(
        self,
        *,
        connection: AutomationProviderConnection,
        task_id: str,
        user: Optional[UserData] = None,
    ) -> None:
        principal = _require_user(user, connection=connection)
        await self._service.delete_task(task_id, user=principal)

    async def search_tasks(
        self,
        *,
        connection: AutomationProviderConnection,
        query: str,
        user: Optional[UserData] = None,
    ) -> tuple[NormalizedTaskRecord, ...]:
        needle = str(query or "").strip().lower()
        tasks = await self.list_tasks(connection=connection, user=user)
        if not needle:
            return tasks
        return tuple(
            task
            for task in tasks
            if needle in task.title.lower() or needle in task.description.lower()
        )


class KarenNativeWorkflowProvider:
    """First-party WorkflowProviderAdapter backed by JobService."""

    provider_id = "karen-jobs"

    def __init__(
        self,
        job_service: Optional[JobService] = None,
        task_service: Optional[AutomationDefinitionService] = None,
    ) -> None:
        self._jobs = job_service or get_job_service()
        self._tasks = task_service or get_automation_definition_service()

    def capabilities(self) -> WorkflowCapabilitySet:
        return WorkflowCapabilitySet(
            supports_create=True,
            supports_read=True,
            supports_edit=True,
            supports_validate=True,
            supports_import=True,
            supports_export=True,
            supports_execute=True,
            supports_cancel=False,
            supports_resume=False,
            supports_scheduling=True,
            supports_human_approval=False,
            supports_typed_bindings=True,
            supports_conditional_branching=True,
            supports_graph_positions=False,
        )

    async def discover_capabilities(
        self,
        *,
        connection: AutomationProviderConnection,
        user: Optional[UserData] = None,
    ) -> tuple[AutomationCapabilityDescriptor, ...]:
        principal = _require_user(user, connection=connection)
        tasks = await self._tasks.list_tasks(user=principal)
        descriptors: list[AutomationCapabilityDescriptor] = []
        for task in tasks:
            task_id = str(task["id"])
            # Discovery is advisory, never an execution grant. Use the same
            # admission check as native job creation and execution, including
            # invalid stored verification contracts and standalone review.
            contract: dict[str, Any] = {}
            requires_approval = False
            supported = True
            try:
                contract = JobService._validate_unattended_step(task, 0)
            except JobReviewRequired:
                requires_approval = True
                supported = False
            except JobVerificationContractInvalid:
                supported = False
            descriptors.append(
                AutomationCapabilityDescriptor(
                    capability_id=f"karen.task.{task_id}",
                    category=AutomationCapabilityCategory.ACTION,
                    display_name=str(task.get("name") or task_id)[:120],
                    description=str(task.get("description") or "")[:512],
                    input_schema={"type": "object", "properties": {"instructions": {"type": "string"}}},
                    # Only the declared structured-content schema, not the
                    # verification envelope or a promise of runtime output.
                    output_schema=contract.get("schema", {}),
                    requires_approval=requires_approval,
                    supported=supported,
                )
            )
        return tuple(descriptors)

    async def validate_config(self, settings: Mapping[str, Any]) -> None:
        return None

    async def health(self, *, connection: AutomationProviderConnection) -> Mapping[str, Any]:
        return {
            "provider_id": self.provider_id,
            "deployment": "builtin",
            "healthy": True,
            "enabled": bool(connection.enabled),
        }

    async def list_workflows(
        self,
        *,
        connection: AutomationProviderConnection,
        user: Optional[UserData] = None,
    ) -> tuple[NormalizedWorkflowDefinition, ...]:
        principal = _require_user(user, connection=connection)
        jobs = await self._jobs.list_jobs(principal)
        return tuple(_job_to_normalized(job, provider_id=self.provider_id) for job in jobs)

    async def get_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        workflow_id: str,
        user: Optional[UserData] = None,
    ) -> Optional[NormalizedWorkflowDefinition]:
        principal = _require_user(user, connection=connection)
        job = await self._jobs.get_job(workflow_id, principal)
        return _job_to_normalized(job, provider_id=self.provider_id) if job is not None else None

    async def create_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        definition: NormalizedWorkflowDefinition,
        user: Optional[UserData] = None,
    ) -> NormalizedWorkflowDefinition:
        principal = _require_user(user, connection=connection)
        tasks = _native_tasks(definition, provider_id=self.provider_id)
        created = await self._jobs.create_job(
            {"name": definition.name, "description": definition.description,
             "tasks": tasks, "trigger": "Manual Run"},
            user_context=principal,
        )
        return _job_to_normalized(created, provider_id=self.provider_id)

    async def update_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        workflow_id: str,
        definition: NormalizedWorkflowDefinition,
        user: Optional[UserData] = None,
        expected_revision: Optional[str] = None,
    ) -> NormalizedWorkflowDefinition:
        principal = _require_user(user, connection=connection)
        if definition.workflow_id != workflow_id:
            raise ValueError("Workflow identity mismatch")
        revision = definition.revision
        if not revision or (expected_revision is not None and expected_revision != revision):
            raise ValueError("A matching workflow revision is required")
        tasks = _native_tasks(definition, provider_id=self.provider_id)
        current = await self._jobs.get_job(workflow_id, principal)
        if current is None:
            raise JobNotFoundError("Job not found")
        # Preserve the existing trigger; repository CAS enforces the exact
        # editor revision even if this read races with another writer.
        updated = await self._jobs.update_job(
            workflow_id,
            {"name": definition.name, "description": definition.description,
             "tasks": tasks, "trigger": current["trigger"]},
            expected_revision=revision,
            user_context=principal,
        )
        return _job_to_normalized(updated, provider_id=self.provider_id)

    async def validate_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        definition: NormalizedWorkflowDefinition,
    ) -> tuple[str, ...]:
        """Structural advisory only; live task contract checks occur on write."""
        try:
            _native_tasks(definition, provider_id=self.provider_id)
        except ValueError as exc:
            return (str(exc),)
        return ()


    async def execute_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        workflow_id: str,
        execution_request_id: str,
        user: Optional[UserData] = None,
    ) -> NormalizedExecutionReceipt:
        principal = _require_user(user, connection=connection)
        request_uuid = uuid.UUID(execution_request_id)
        if request_uuid.version != 4:
            raise ValueError("A UUIDv4 execution_request_id is required")
        result = await self._jobs.execute_job(
            workflow_id, principal, idempotency_key=request_uuid
        )
        step_results = list(result.get("results") or result.get("last_results") or [])
        last_step = step_results[-1] if step_results and isinstance(step_results[-1], Mapping) else {}
        receipts = tuple(
            WorkflowBindingReceipt(
                name=str(item["name"]),
                source_node_id=f"step-{int(item['source_step'])}",
                field=str(item["field"]),
                path=str(item["path"]) if item.get("path") is not None else None,
                value_type=str(item.get("type") or "string"),
                sha256=str(item["sha256"]),
                bytes=int(item["bytes"]),
                required=bool(item["required"]),
            )
            for item in (last_step.get("input_bindings") or [])
            if isinstance(item, Mapping)
        )
        return NormalizedExecutionReceipt(
            run_id=str(result.get("execution_request_id") or execution_request_id),
            workflow_id=workflow_id,
            provider_id=self.provider_id,
            status=str(result.get("status") or last_step.get("status") or "unknown")[:64],
            accepted=last_step.get("accepted") if isinstance(last_step.get("accepted"), bool) else None,
            degraded=bool(last_step.get("degraded", False)),
            degradation_reason=last_step.get("degradation_reason"),
            actual_provider=last_step.get("actual_provider"),
            actual_model=last_step.get("actual_model"),
            output_text=last_step.get("response"),
            binding_receipts=receipts,
            error_code=result.get("error_code"),
            error_message=result.get("error"),
            recorded_at=datetime.now(timezone.utc),
        )

    async def cancel_execution(
        self,
        *,
        connection: AutomationProviderConnection,
        run_id: str,
    ) -> NormalizedExecutionReceipt:
        raise AutomationUnsupportedOperationError(
            "karen-jobs does not yet support mid-run workflow cancellation"
        )

    async def get_execution_receipt(
        self,
        *,
        connection: AutomationProviderConnection,
        run_id: str,
        user: Optional[UserData] = None,
    ) -> Optional[NormalizedExecutionReceipt]:
        return None


__all__ = [
    "KarenNativeTaskProvider",
    "KarenNativeWorkflowProvider",
]
