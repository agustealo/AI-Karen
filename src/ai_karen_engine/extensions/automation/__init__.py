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

__all__ = [
    "AutomationCapabilityCategory",
    "AutomationCapabilityDescriptor",
    "AutomationProviderConnection",
    "AutomationProviderKind",
    "AutomationProviderSelection",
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
