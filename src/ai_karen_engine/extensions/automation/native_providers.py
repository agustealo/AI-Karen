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
from ai_karen_engine.services.automation.workflow_capabilities import (
    discover_native_workflow_capabilities,
)
from ai_karen_engine.services.job_service import (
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


def _normalize_binding(item: Any, step_index: int) -> NormalizedWorkflowBinding:
    if not isinstance(item, Mapping):
        raise ValueError("Invalid persisted binding")
    source = item.get("source", item)
    if not isinstance(source, Mapping):
        raise ValueError("Invalid persisted binding source")
    index = source.get("step") if "source" in item else item.get("source_step")
    if type(index) is not int or not 0 <= index < step_index:
        raise ValueError("Binding must reference an earlier step")
    return NormalizedWorkflowBinding(
        name=item.get("name"),
        source_node_id=f"step-{index}",
        field=source.get("field"),
        path=source.get("path"),
        value_type=item.get("type", "string"),
        required=item.get("required", True),
    )


def _job_to_normalized(job: Mapping[str, Any], *, provider_id: str) -> NormalizedWorkflowDefinition:
    steps = list(job.get("tasks", job.get("steps")) or [])
    nodes: list[NormalizedWorkflowNode] = []
    edges: list[NormalizedWorkflowEdge] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, Mapping):
            raise ValueError("Invalid native workflow step")
        node_id = f"step-{idx}"
        task_id = str(step.get("task_id") or step.get("task_definition_id") or "")
        capability = step.get("step_kind") == "capability"
        capability_id = step.get("capability_id") if capability else f"karen.task.{task_id}"
        if not isinstance(capability_id, str) or not capability_id.strip():
            raise ValueError("Invalid persisted capability identifier")
        condition = step.get("when") or {}
        cond_source = condition.get("source_step", step.get("condition_source_step"))
        cond_field = condition.get("field", step.get("condition_field"))
        config = dict(step.get("config") or {}) if capability else {
            "task_definition_id": task_id,
            "instructions": step.get("instructions"),
        }
        if cond_source is not None:
            config["when"] = condition or {"source_step": cond_source, "field": cond_field, "equals": True}
            config["else_task_id"] = step.get("else_task_id", step.get("else_task_definition_id"))
        raw_inputs = step.get("inputs", [])
        if not isinstance(raw_inputs, (list, tuple)):
            raise ValueError("Invalid persisted workflow inputs")
        bindings = tuple(_normalize_binding(item, idx) for item in raw_inputs)
        nodes.append(
            NormalizedWorkflowNode(
                node_id=node_id,
                capability_id=capability_id,
                title=str(step.get("name") or step.get("task_name") or f"Step {idx + 1}")[:240],
                provider_id=step.get("provider_id") or provider_id,
                config=config,
                inputs=bindings,
            )
        )
        if idx > 0:
            if cond_source is not None and cond_field:
                edges.append(
                    NormalizedWorkflowEdge(
                        edge_id=f"edge-cond-{int(cond_source)}-{idx}",
                        source_node_id=f"step-{int(cond_source)}",
                        target_node_id=node_id,
                        condition_field=str(cond_field),
                        label=f"if {cond_field}"[:120],
                    )
                )
            else:
                edges.append(
                    NormalizedWorkflowEdge(
                        edge_id=f"edge-seq-{idx - 1}-{idx}",
                        source_node_id=f"step-{idx - 1}",
                        target_node_id=node_id,
                    )
                )
    return NormalizedWorkflowDefinition(
        workflow_id=str(job["id"]),
        provider_id=provider_id,
        name=str(job.get("name") or job.get("id") or "Untitled workflow")[:240],
        description=str(job.get("description") or "")[:4000],
        nodes=tuple(nodes),
        edges=tuple(edges),
        revision=job.get("revision", 1),
        trigger=job.get("trigger") or "Manual Run",
        read_only=False,
        schema_version="1.0.0",
    )


def _native_payload(definition: NormalizedWorkflowDefinition, provider_id: str) -> dict[str, Any]:
    """Translate ordered nodes into JobService input for both create and update."""
    if definition.provider_id != provider_id or definition.read_only:
        raise ValueError("Workflow is not writable by this provider")
    if not definition.nodes:
        raise ValueError("Workflow must contain at least one step")
    tasks: list[dict[str, Any]] = []
    indices: dict[str, int] = {}
    expected_edges = []
    for index, node in enumerate(definition.nodes):
        if node.provider_id != provider_id or node.node_id in indices:
            raise ValueError("Invalid workflow node identity")
        config = dict(node.config)
        step: dict[str, Any]
        if node.capability_id.startswith("karen.task."):
            task_id = node.capability_id.removeprefix("karen.task.")
            if not task_id or config.pop("task_definition_id", task_id) != task_id:
                raise ValueError("Inconsistent task identity")
            if config.keys() - {"instructions", "when", "else_task_id"}:
                raise ValueError("Unsupported native task configuration")
            step = {"task_id": task_id, **config}
        elif node.capability_id.startswith("karen.capability."):
            step = {
                "step_kind": "capability",
                "capability_id": node.capability_id,
                "provider_id": provider_id,
                "config": config,
            }
        else:
            raise ValueError("Unsupported native capability")
        inputs = []
        for binding in node.inputs:
            if binding.source_node_id not in indices:
                raise ValueError("Binding must reference an earlier workflow node")
            source = {"step": indices[binding.source_node_id], "field": binding.field}
            if binding.path is not None:
                source["path"] = binding.path
            inputs.append({"name": binding.name, "source": source,
                           "type": binding.value_type, "required": binding.required})
        if inputs:
            step["inputs"] = inputs
        condition = step.get("when") or {}
        if not isinstance(condition, Mapping):
            raise ValueError("Invalid workflow condition")
        source_index = condition.get("source_step", index - 1)
        if condition and (type(source_index) is not int or not 0 <= source_index < index):
            raise ValueError("Condition must reference an earlier workflow node")
        if index:
            expected_edges.append((definition.nodes[source_index].node_id, node.node_id, condition.get("field")))
        indices[node.node_id] = index
        tasks.append(step)
    edges = [(edge.source_node_id, edge.target_node_id, edge.condition_field) for edge in definition.edges]
    if len(edges) != len(expected_edges) or set(edges) != set(expected_edges):
        raise ValueError("Unsupported native workflow edges")
    return {
        "name": definition.name,
        "description": definition.description,
        "trigger": definition.trigger,
        "tasks": tasks,
    }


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
        plugin_service: Optional[Any] = None,
    ) -> None:
        self._jobs = job_service or get_job_service()
        self._tasks = task_service or get_automation_definition_service()
        self._plugins = plugin_service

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
        native_capabilities = await discover_native_workflow_capabilities(
            principal, plugin_service=self._plugins,
        )
        descriptors.extend(native_capabilities)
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
        created = await self._jobs.create_job(
            _native_payload(definition, self.provider_id),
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
        revision = expected_revision or definition.revision
        if isinstance(definition.revision, str) and revision != definition.revision:
            raise ValueError("Conflicting workflow revisions")
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("Native workflow revision required")
        updated = await self._jobs.update_job(
            workflow_id,
            _native_payload(definition, self.provider_id),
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
        try:
            _native_payload(definition, self.provider_id)
        except ValueError as error:
            return (str(error),)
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
