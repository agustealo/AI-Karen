"""Provider-independent contracts for task management and workflow automation extensions.

Adapters translate native or external provider payloads into these normalized,
immutable records. Implementing a protocol or declaring a manifest capability
never grants runtime execution authority, bypasses RuntimePolicy / RBAC /
ActionExecutionGate, or silently migrates existing user workflows.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Mapping, Optional, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator


class _AutomationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AutomationUnsupportedOperationError(NotImplementedError):
    """Raised fail-closed when a provider does not support a requested operation."""


class AutomationProviderSelectionConflictError(RuntimeError):
    """Raised on CAS revision mismatch when updating workspace provider selection."""


class AutomationProviderKind(str, Enum):
    TASK_MANAGEMENT = "task_management"
    WORKFLOW_AUTOMATION = "workflow_automation"
    SCHEDULING = "scheduling"


class AutomationCapabilityCategory(str, Enum):
    TRIGGER = "trigger"
    INTELLIGENCE = "intelligence"
    RESOURCE = "resource"
    ACTION = "action"
    LOGIC = "logic"
    HUMAN_INTERACTION = "human_interaction"
    DELIVERY = "delivery"
    COMPOSITION = "composition"


class AutomationProviderConnection(_AutomationRecord):
    """Host-managed tenant-scoped connection to an installed automation provider."""

    connection_id: str = Field(min_length=1, max_length=128)
    installation_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1, max_length=128)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    provider_kind: AutomationProviderKind
    credential_handle: Optional[str] = Field(default=None, min_length=1, max_length=256)
    revision: int = Field(ge=1)
    enabled: StrictBool = False


class TaskCapabilitySet(_AutomationRecord):
    """Explicit task-provider capability declarations (unsupported ops stay False)."""

    supports_create: StrictBool = False
    supports_read: StrictBool = False
    supports_update: StrictBool = False
    supports_delete: StrictBool = False
    supports_search: StrictBool = False
    supports_acceptance_criteria: StrictBool = False
    supports_subagents: StrictBool = False
    supports_verification_contracts: StrictBool = False


class WorkflowCapabilitySet(_AutomationRecord):
    """Explicit workflow-provider capability declarations (unsupported ops stay False)."""

    supports_create: StrictBool = False
    supports_read: StrictBool = False
    supports_edit: StrictBool = False
    supports_validate: StrictBool = False
    supports_import: StrictBool = False
    supports_export: StrictBool = False
    supports_execute: StrictBool = False
    supports_cancel: StrictBool = False
    supports_resume: StrictBool = False
    supports_scheduling: StrictBool = False
    supports_human_approval: StrictBool = False
    supports_typed_bindings: StrictBool = False
    supports_conditional_branching: StrictBool = False
    supports_graph_positions: StrictBool = False


class AutomationCapabilityDescriptor(_AutomationRecord):
    """One discoverable node/capability offered by a workflow provider."""

    capability_id: str = Field(min_length=1, max_length=128)
    category: AutomationCapabilityCategory
    display_name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=512)
    input_schema: Mapping[str, Any] = Field(default_factory=dict)
    output_schema: Mapping[str, Any] = Field(default_factory=dict)
    requires_approval: StrictBool = False
    supported: StrictBool = True


class NormalizedTaskRecord(_AutomationRecord):
    """Provider-neutral task representation for Automation Studio and Task views."""

    task_id: str = Field(min_length=1, max_length=128)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=4000)
    status: str = Field(min_length=1, max_length=64)
    owner_scope: str = Field(default="user", min_length=1, max_length=64)
    metadata: Mapping[str, Any] = Field(default_factory=dict)


class NormalizedWorkflowBinding(_AutomationRecord):
    """Typed data binding between workflow nodes (provider-neutral)."""

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    source_node_id: str = Field(min_length=1, max_length=128)
    field: str = Field(min_length=1, max_length=32)
    path: Optional[str] = Field(default=None, max_length=256)
    value_type: str = Field(min_length=1, max_length=16)
    required: StrictBool = True


class NormalizedWorkflowNode(_AutomationRecord):
    """Single workflow node projected without native JobService lock-in."""

    node_id: str = Field(min_length=1, max_length=128)
    capability_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=240)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    config: Mapping[str, Any] = Field(default_factory=dict)
    inputs: tuple[NormalizedWorkflowBinding, ...] = ()
    position: Optional[tuple[float, float]] = None


class NormalizedWorkflowEdge(_AutomationRecord):
    """Directed relationship between two workflow nodes."""

    edge_id: str = Field(min_length=1, max_length=128)
    source_node_id: str = Field(min_length=1, max_length=128)
    target_node_id: str = Field(min_length=1, max_length=128)
    condition_field: Optional[str] = Field(default=None, max_length=128)
    label: Optional[str] = Field(default=None, max_length=120)


class NormalizedWorkflowDefinition(_AutomationRecord):
    """Provider-owned workflow definition projected into Automation Studio."""

    workflow_id: str = Field(min_length=1, max_length=128)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=4000)
    nodes: tuple[NormalizedWorkflowNode, ...] = ()
    edges: tuple[NormalizedWorkflowEdge, ...] = ()
    revision: Annotated[int, Field(strict=True, ge=1)] | Annotated[str, Field(pattern=r"^[a-f0-9]{16}$")] = 1
    trigger: str = Field(default="Manual Run", min_length=1)

    read_only: StrictBool = False
    schema_version: str = Field(default="1.0.0", min_length=1, max_length=32)


class WorkflowBindingReceipt(_AutomationRecord):
    """Provenance receipt for one resolved workflow binding (hashes/sizes only)."""

    name: str = Field(min_length=1, max_length=64)
    source_node_id: str = Field(min_length=1, max_length=128)
    field: str = Field(min_length=1, max_length=32)
    path: Optional[str] = Field(default=None, max_length=256)
    value_type: str = Field(min_length=1, max_length=16)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    required: StrictBool


class NormalizedExecutionReceipt(_AutomationRecord):
    """Observed provider execution outcome; never fabricates acceptance or provenance."""

    run_id: str = Field(min_length=1, max_length=128)
    workflow_id: str = Field(min_length=1, max_length=128)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    status: str = Field(min_length=1, max_length=64)
    accepted: Optional[StrictBool] = None
    degraded: StrictBool = False
    degradation_reason: Optional[str] = Field(default=None, max_length=512)
    actual_provider: Optional[str] = Field(default=None, max_length=160)
    actual_model: Optional[str] = Field(default=None, max_length=160)
    output_text: Optional[str] = None
    binding_receipts: tuple[WorkflowBindingReceipt, ...] = ()
    error_code: Optional[str] = Field(default=None, max_length=120)
    error_message: Optional[str] = Field(default=None, max_length=1000)
    recorded_at: datetime

    @model_validator(mode="after")
    def require_aware_timestamp(self) -> "NormalizedExecutionReceipt":
        if self.recorded_at.tzinfo is None or self.recorded_at.utcoffset() is None:
            raise ValueError("Execution receipt timestamp must be timezone-aware")
        return self


class AutomationProviderSelection(_AutomationRecord):
    """Workspace-level default provider selection (never migrates existing records)."""

    tenant_id: str = Field(min_length=1, max_length=128)
    task_provider_id: str = Field(
        default="karen-tasks", min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$"
    )
    workflow_provider_id: str = Field(
        default="karen-jobs", min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$"
    )
    scheduler_provider_id: str = Field(
        default="karen-scheduler", min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$"
    )
    editor_id: str = Field(
        default="karen-studio", min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$"
    )
    revision: int = Field(default=0, ge=0)


class AutomationResourceOwnership(_AutomationRecord):
    """Durable provider ownership binding for an individual automation resource."""

    tenant_id: str = Field(min_length=1, max_length=128)
    resource_kind: str = Field(pattern=r"^(task|workflow|schedule)$")
    resource_id: str = Field(min_length=1, max_length=128)
    provider_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_-]*$")
    installation_id: str = Field(min_length=1, max_length=128)
    connection_id: str = Field(min_length=1, max_length=128)


class TaskProviderAdapter(Protocol):
    """Pluggable task-management provider interface."""

    def capabilities(self) -> TaskCapabilitySet: ...

    async def validate_config(self, settings: Mapping[str, Any]) -> None: ...

    async def health(self, *, connection: AutomationProviderConnection) -> Mapping[str, Any]: ...

    async def list_tasks(
        self, *, connection: AutomationProviderConnection
    ) -> tuple[NormalizedTaskRecord, ...]: ...

    async def get_task(
        self, *, connection: AutomationProviderConnection, task_id: str
    ) -> Optional[NormalizedTaskRecord]: ...

    async def create_task(
        self, *, connection: AutomationProviderConnection, payload: Mapping[str, Any]
    ) -> NormalizedTaskRecord: ...

    async def update_task(
        self,
        *,
        connection: AutomationProviderConnection,
        task_id: str,
        payload: Mapping[str, Any],
    ) -> NormalizedTaskRecord: ...

    async def delete_task(
        self, *, connection: AutomationProviderConnection, task_id: str
    ) -> None: ...

    async def search_tasks(
        self, *, connection: AutomationProviderConnection, query: str
    ) -> tuple[NormalizedTaskRecord, ...]: ...


class WorkflowProviderAdapter(Protocol):
    """Pluggable workflow-automation provider interface."""

    def capabilities(self) -> WorkflowCapabilitySet: ...

    async def discover_capabilities(
        self, *, connection: AutomationProviderConnection
    ) -> tuple[AutomationCapabilityDescriptor, ...]: ...

    async def validate_config(self, settings: Mapping[str, Any]) -> None: ...

    async def health(self, *, connection: AutomationProviderConnection) -> Mapping[str, Any]: ...

    async def list_workflows(
        self, *, connection: AutomationProviderConnection
    ) -> tuple[NormalizedWorkflowDefinition, ...]: ...

    async def get_workflow(
        self, *, connection: AutomationProviderConnection, workflow_id: str
    ) -> Optional[NormalizedWorkflowDefinition]: ...

    async def create_workflow(
        self, *, connection: AutomationProviderConnection, definition: NormalizedWorkflowDefinition
    ) -> NormalizedWorkflowDefinition: ...

    async def update_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        workflow_id: str,
        definition: NormalizedWorkflowDefinition,
    ) -> NormalizedWorkflowDefinition: ...

    async def validate_workflow(
        self, *, connection: AutomationProviderConnection, definition: NormalizedWorkflowDefinition
    ) -> tuple[str, ...]: ...

    async def execute_workflow(
        self,
        *,
        connection: AutomationProviderConnection,
        workflow_id: str,
        execution_request_id: str,
    ) -> NormalizedExecutionReceipt: ...

    async def cancel_execution(
        self, *, connection: AutomationProviderConnection, run_id: str
    ) -> NormalizedExecutionReceipt: ...

    async def get_execution_receipt(
        self, *, connection: AutomationProviderConnection, run_id: str
    ) -> Optional[NormalizedExecutionReceipt]: ...


__all__ = [
    "AutomationCapabilityCategory",
    "AutomationCapabilityDescriptor",
    "AutomationProviderConnection",
    "AutomationProviderKind",
    "AutomationProviderSelection",
    "AutomationProviderSelectionConflictError",
    "AutomationResourceOwnership",
    "AutomationUnsupportedOperationError",
    "NormalizedExecutionReceipt",
    "NormalizedTaskRecord",
    "NormalizedWorkflowBinding",
    "NormalizedWorkflowDefinition",
    "NormalizedWorkflowEdge",
    "NormalizedWorkflowNode",
    "TaskCapabilitySet",
    "TaskProviderAdapter",
    "WorkflowBindingReceipt",
    "WorkflowCapabilitySet",
    "WorkflowProviderAdapter",
]
