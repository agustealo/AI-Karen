"""Governed Automation Gateway for pluggable task and workflow providers.

Reuses the existing ``PluginKernel`` / ``ExtensionCoreManager`` catalog for
discovered third-party automation extensions while registering Karen's native
first-party task (``karen-tasks``) and workflow (``karen-jobs``) adapters.
Changing a workspace default never migrates, deletes, or reassigns existing
tasks or workflows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ai_karen_engine.extensions.automation.contracts import (
    AutomationProviderConnection,
    AutomationProviderKind,
    AutomationProviderSelection,
    TaskCapabilitySet,
    WorkflowCapabilitySet,
)
from ai_karen_engine.extensions.automation.native_providers import (
    KarenNativeTaskProvider,
    KarenNativeWorkflowProvider,
)


@dataclass(frozen=True)
class RegisteredAutomationProvider:
    provider_id: str
    kind: AutomationProviderKind
    display_name: str
    deployment: str
    first_party: bool
    enabled: bool
    capabilities: Dict[str, Any]
    status: str


class AutomationGateway:
    """Host-owned coordinator for task and workflow provider discovery and selection."""

    def __init__(
        self,
        *,
        native_tasks: Optional[KarenNativeTaskProvider] = None,
        native_workflows: Optional[KarenNativeWorkflowProvider] = None,
    ) -> None:
        self._native_tasks = native_tasks or KarenNativeTaskProvider()
        self._native_workflows = native_workflows or KarenNativeWorkflowProvider()
        self._selections: Dict[str, AutomationProviderSelection] = {}

    def native_task_provider(self) -> KarenNativeTaskProvider:
        return self._native_tasks

    def native_workflow_provider(self) -> KarenNativeWorkflowProvider:
        return self._native_workflows

    def connection_for(
        self, *, tenant_id: str, provider_id: str, kind: AutomationProviderKind
    ) -> AutomationProviderConnection:
        selection = self.get_selection(tenant_id)
        enabled = (
            (kind is AutomationProviderKind.TASK_MANAGEMENT and provider_id == "karen-tasks")
            or (kind is AutomationProviderKind.WORKFLOW_AUTOMATION and provider_id == "karen-jobs")
            or provider_id in {selection.task_provider_id, selection.workflow_provider_id}
        )
        return AutomationProviderConnection(
            connection_id=f"builtin:{tenant_id}:{provider_id}",
            installation_id=f"builtin:{provider_id}",
            tenant_id=str(tenant_id),
            provider_id=provider_id,
            provider_kind=kind,
            credential_handle=None,
            revision=selection.revision,
            enabled=enabled,
        )

    def get_selection(self, tenant_id: str) -> AutomationProviderSelection:
        tid = str(tenant_id)
        existing = self._selections.get(tid)
        if existing is not None:
            return existing
        return AutomationProviderSelection(tenant_id=tid)

    def list_providers(
        self, *, catalog_extensions: Optional[List[Dict[str, Any]]] = None
    ) -> List[RegisteredAutomationProvider]:
        providers: List[RegisteredAutomationProvider] = [
            RegisteredAutomationProvider(
                provider_id="karen-tasks",
                kind=AutomationProviderKind.TASK_MANAGEMENT,
                display_name="Karen Tasks",
                deployment="builtin",
                first_party=True,
                enabled=True,
                capabilities=self._native_tasks.capabilities().model_dump(),
                status="active",
            ),
            RegisteredAutomationProvider(
                provider_id="karen-jobs",
                kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
                display_name="Karen Jobs",
                deployment="builtin",
                first_party=True,
                enabled=True,
                capabilities=self._native_workflows.capabilities().model_dump(),
                status="active",
            ),
        ]
        for ext in catalog_extensions or []:
            caps = ext.get("capabilities") or {}
            if not isinstance(caps, dict):
                continue
            task_decl = caps.get("task_provider")
            if isinstance(task_decl, dict) and task_decl.get("provider_id"):
                providers.append(
                    RegisteredAutomationProvider(
                        provider_id=str(task_decl["provider_id"]),
                        kind=AutomationProviderKind.TASK_MANAGEMENT,
                        display_name=str(ext.get("display_name") or task_decl["provider_id"]),
                        deployment=str(task_decl.get("deployment") or "local"),
                        first_party=False,
                        enabled=False,
                        capabilities=TaskCapabilitySet().model_dump(),
                        status=str(task_decl.get("status") or "declaration_only"),
                    )
                )
            wf_decl = caps.get("workflow_provider")
            if isinstance(wf_decl, dict) and wf_decl.get("provider_id"):
                providers.append(
                    RegisteredAutomationProvider(
                        provider_id=str(wf_decl["provider_id"]),
                        kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
                        display_name=str(ext.get("display_name") or wf_decl["provider_id"]),
                        deployment=str(wf_decl.get("deployment") or "local"),
                        first_party=False,
                        enabled=False,
                        capabilities=WorkflowCapabilitySet().model_dump(),
                        status=str(wf_decl.get("status") or "declaration_only"),
                    )
                )
        return providers

    def update_selection(
        self,
        *,
        tenant_id: str,
        task_provider_id: Optional[str] = None,
        workflow_provider_id: Optional[str] = None,
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> AutomationProviderSelection:
        current = self.get_selection(tenant_id)
        providers = {
            (p.kind, p.provider_id): p
            for p in self.list_providers(catalog_extensions=catalog_extensions)
        }
        next_task = task_provider_id or current.task_provider_id
        next_wf = workflow_provider_id or current.workflow_provider_id

        task_entry = providers.get((AutomationProviderKind.TASK_MANAGEMENT, next_task))
        if task_entry is None or not task_entry.enabled:
            raise ValueError(f"Task provider '{next_task}' is not active or enabled")

        wf_entry = providers.get((AutomationProviderKind.WORKFLOW_AUTOMATION, next_wf))
        if wf_entry is None or not wf_entry.enabled:
            raise ValueError(f"Workflow provider '{next_wf}' is not active or enabled")

        updated = AutomationProviderSelection(
            tenant_id=str(tenant_id),
            task_provider_id=next_task,
            workflow_provider_id=next_wf,
            scheduler_provider_id=current.scheduler_provider_id,
            editor_id=current.editor_id,
            revision=current.revision + 1,
        )
        self._selections[str(tenant_id)] = updated
        return updated


_gateway: Optional[AutomationGateway] = None


def get_automation_gateway() -> AutomationGateway:
    global _gateway
    if _gateway is None:
        _gateway = AutomationGateway()
    return _gateway


__all__ = [
    "AutomationGateway",
    "RegisteredAutomationProvider",
    "get_automation_gateway",
]
