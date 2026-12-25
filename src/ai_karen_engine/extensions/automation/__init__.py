"""Versioned contracts for pluggable task-management and workflow-automation extensions."""

from __future__ import annotations

from ai_karen_engine.extensions.automation.contracts import (
    AutomationCapabilityCategory,
    AutomationCapabilityDescriptor,
    AutomationProviderConnection,
    AutomationProviderKind,
    AutomationProviderSelection,
    AutomationUnsupportedOperationError,
    NormalizedExecutionReceipt,
    NormalizedTaskRecord,
    NormalizedWorkflowBinding,
    NormalizedWorkflowDefinition,
    NormalizedWorkflowEdge,
    NormalizedWorkflowNode,
    TaskCapabilitySet,
    TaskProviderAdapter,
    WorkflowBindingReceipt,
    WorkflowCapabilitySet,
    WorkflowProviderAdapter,
)

from ai_karen_engine.extensions.automation.gateway import (
    AutomationGateway,
    RegisteredAutomationProvider,
    get_automation_gateway,
)
from ai_karen_engine.extensions.automation.native_providers import (
    KarenNativeTaskProvider,
    KarenNativeWorkflowProvider,
)

__all__ = [
    "AutomationCapabilityCategory",
    "AutomationCapabilityDescriptor",
    "AutomationGateway",
    "AutomationProviderConnection",
    "AutomationProviderKind",
    "AutomationProviderSelection",
    "AutomationUnsupportedOperationError",
    "KarenNativeTaskProvider",
    "KarenNativeWorkflowProvider",
    "NormalizedExecutionReceipt",
    "NormalizedTaskRecord",
    "NormalizedWorkflowBinding",
    "NormalizedWorkflowDefinition",
    "NormalizedWorkflowEdge",
    "NormalizedWorkflowNode",
    "RegisteredAutomationProvider",
    "TaskCapabilitySet",
    "TaskProviderAdapter",
    "WorkflowBindingReceipt",
    "WorkflowCapabilitySet",
    "WorkflowProviderAdapter",
    "get_automation_gateway",
]
