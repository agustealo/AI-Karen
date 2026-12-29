"""Governed Automation Gateway for pluggable task and workflow providers.

Reuses the existing ``PluginKernel`` / ``ExtensionCoreManager`` catalog for
discovered third-party automation extensions while registering Karen's native
first-party task (``karen-tasks``) and workflow (``karen-jobs``) adapters when
enabled. Changing a workspace default never migrates, deletes, or reassigns
existing tasks or workflows; existing resources resolve via their recorded
provider ownership (``provider_id -> installation_id -> connection_id -> resource_id``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ai_karen_engine.extensions.automation.contracts import (
    AutomationProviderConnection,
    AutomationProviderKind,
    AutomationProviderSelection,
    AutomationProviderSelectionConflictError,
    AutomationResourceOwnership,
    TaskCapabilitySet,
    TaskProviderAdapter,
    WorkflowCapabilitySet,
    WorkflowProviderAdapter,
)
from ai_karen_engine.extensions.automation.native_providers import (
    KarenNativeTaskProvider,
    KarenNativeWorkflowProvider,
)
from ai_karen_engine.extensions.automation.selection_repository import (
    PostgresAutomationSelectionRepository,
)

_ELIGIBLE_EXTENSION_STATUSES = frozenset({"active", "ready"})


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
    installation_id: str = ""
    eligible: bool = False
    eligibility_reason: Optional[str] = None


def _evaluate_extension_eligibility(
    *,
    ext: Dict[str, Any],
    decl: Dict[str, Any],
    has_adapter: bool,
) -> Tuple[bool, str, Optional[str]]:
    """Require full lifecycle, health, and adapter readiness beyond ``enabled``."""
    ext_enabled = bool(ext.get("enabled", False)) and bool(decl.get("enabled", True))
    status = str(decl.get("status") or ext.get("status") or "declaration_only").strip().lower()
    health_ok = ext.get("health_ok")
    if not ext_enabled:
        return False, status, "extension_disabled"
    if status not in _ELIGIBLE_EXTENSION_STATUSES:
        return False, status, f"ineligible_status:{status}"
    if health_ok is not True:
        return False, status, "extension_unhealthy"
    if not has_adapter:
        return False, status, "adapter_not_registered"
    return True, status, None


class AutomationGateway:
    """Host-owned coordinator for task and workflow provider discovery and selection."""

    def __init__(
        self,
        *,
        native_tasks: Optional[KarenNativeTaskProvider] = None,
        native_workflows: Optional[KarenNativeWorkflowProvider] = None,
        native_tasks_enabled: bool = True,
        native_workflows_enabled: bool = True,
        selection_repository: Optional[PostgresAutomationSelectionRepository] = None,
    ) -> None:
        self._native_tasks = native_tasks or KarenNativeTaskProvider()
        self._native_workflows = native_workflows or KarenNativeWorkflowProvider()
        self._native_tasks_enabled = bool(native_tasks_enabled)
        self._native_workflows_enabled = bool(native_workflows_enabled)
        self._selection_repository = selection_repository
        self._selections: Dict[str, AutomationProviderSelection] = {}
        self._resource_ownership: Dict[Tuple[str, str, str], AutomationResourceOwnership] = {}
        self._task_adapters: Dict[str, TaskProviderAdapter] = {}
        self._workflow_adapters: Dict[str, WorkflowProviderAdapter] = {}
        if self._native_tasks_enabled:
            self._task_adapters["karen-tasks"] = self._native_tasks
        if self._native_workflows_enabled:
            self._workflow_adapters["karen-jobs"] = self._native_workflows

    def register_task_adapter(self, provider_id: str, adapter: TaskProviderAdapter) -> None:
        if provider_id in self._task_adapters or provider_id in {"karen-tasks", "karen-jobs", "karen-scheduler"}:
            raise ValueError("provider_adapter_already_registered_or_reserved")
        self._task_adapters[str(provider_id)] = adapter

    def register_workflow_adapter(
        self, provider_id: str, adapter: WorkflowProviderAdapter
    ) -> None:
        if provider_id in self._workflow_adapters or provider_id in {"karen-tasks", "karen-jobs", "karen-scheduler"}:
            raise ValueError("provider_adapter_already_registered_or_reserved")
        self._workflow_adapters[str(provider_id)] = adapter

    def resolve_task_adapter(self, provider_id: str) -> Optional[TaskProviderAdapter]:
        return self._task_adapters.get(str(provider_id))

    def resolve_workflow_adapter(self, provider_id: str) -> Optional[WorkflowProviderAdapter]:
        return self._workflow_adapters.get(str(provider_id))

    def native_task_provider(self) -> KarenNativeTaskProvider:
        return self._native_tasks

    def native_workflow_provider(self) -> KarenNativeWorkflowProvider:
        return self._native_workflows

    def _installation_id_for(
        self,
        *,
        provider_id: str,
        kind: AutomationProviderKind,
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        for provider in self.list_providers(catalog_extensions=catalog_extensions):
            if provider.provider_id == provider_id and provider.kind is kind:
                if provider.installation_id:
                    return provider.installation_id
                break
        if provider_id in {"karen-tasks", "karen-jobs"}:
            return f"builtin:{provider_id}"
        return f"ext:{provider_id}"

    def connection_for(
        self,
        *,
        tenant_id: str,
        provider_id: str,
        kind: AutomationProviderKind,
        selection: Optional[AutomationProviderSelection] = None,
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> AutomationProviderConnection:
        active_selection = selection or self.get_selection(tenant_id)
        installation_id = self._installation_id_for(
            provider_id=provider_id,
            kind=kind,
            catalog_extensions=catalog_extensions,
        )
        providers = {
            (p.kind, p.provider_id): p
            for p in self.list_providers(catalog_extensions=catalog_extensions)
        }
        registered = providers.get((kind, provider_id))
        enabled = bool(registered and registered.eligible)
        conn_prefix = "builtin" if installation_id.startswith("builtin:") else "ext"
        return AutomationProviderConnection(
            connection_id=f"{conn_prefix}:{installation_id}:{tenant_id}:{provider_id}",
            installation_id=installation_id,
            tenant_id=str(tenant_id),
            provider_id=provider_id,
            provider_kind=kind,
            credential_handle=None,
            revision=max(1, active_selection.revision),
            enabled=enabled,
        )

    def get_selection(self, tenant_id: str) -> AutomationProviderSelection:
        if self._selection_repository is not None:
            raise RuntimeError("durable_selection_requires_async_access")
        tid = str(tenant_id)
        existing = self._selections.get(tid)
        if existing is not None:
            return existing
        return AutomationProviderSelection(tenant_id=tid, revision=0)

    async def get_selection_async(self, tenant_id: str) -> AutomationProviderSelection:
        if self._selection_repository is not None:
            return await self._selection_repository.get_selection(tenant_id)
        return self.get_selection(tenant_id)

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
                enabled=self._native_tasks_enabled,
                capabilities=self._native_tasks.capabilities().model_dump(),
                status="active" if self._native_tasks_enabled else "disabled",
                installation_id="builtin:karen-tasks",
                eligible=self._native_tasks_enabled and "karen-tasks" in self._task_adapters,
                eligibility_reason=None if self._native_tasks_enabled else "native_provider_disabled",
            ),
            RegisteredAutomationProvider(
                provider_id="karen-jobs",
                kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
                display_name="Karen Jobs",
                deployment="builtin",
                first_party=True,
                enabled=self._native_workflows_enabled,
                capabilities=self._native_workflows.capabilities().model_dump(),
                status="active" if self._native_workflows_enabled else "disabled",
                installation_id="builtin:karen-jobs",
                eligible=self._native_workflows_enabled and "karen-jobs" in self._workflow_adapters,
                eligibility_reason=None if self._native_workflows_enabled else "native_provider_disabled",
            ),
        ]
        for ext in catalog_extensions or []:
            caps = ext.get("capabilities") or {}
            if not isinstance(caps, dict):
                continue
            ext_installation_id = str(
                ext.get("installation_id") or ext.get("extension_id") or ext.get("id") or ""
            ).strip()
            task_decl = caps.get("task_provider")
            if isinstance(task_decl, dict) and task_decl.get("provider_id"):
                pid = str(task_decl["provider_id"])
                eligible, status, reason = _evaluate_extension_eligibility(
                    ext=ext,
                    decl=task_decl,
                    has_adapter=pid in self._task_adapters,
                )
                adapter = self._task_adapters.get(pid)
                providers.append(
                    RegisteredAutomationProvider(
                        provider_id=pid,
                        kind=AutomationProviderKind.TASK_MANAGEMENT,
                        display_name=str(ext.get("display_name") or pid),
                        deployment=str(task_decl.get("deployment") or "local"),
                        first_party=False,
                        enabled=eligible,
                        capabilities=(
                            adapter.capabilities().model_dump()
                            if adapter is not None
                            else TaskCapabilitySet().model_dump()
                        ),
                        status=status,
                        installation_id=ext_installation_id or f"ext:{pid}",
                        eligible=eligible,
                        eligibility_reason=reason,
                    )
                )
            wf_decl = caps.get("workflow_provider")
            if isinstance(wf_decl, dict) and wf_decl.get("provider_id"):
                pid = str(wf_decl["provider_id"])
                eligible, status, reason = _evaluate_extension_eligibility(
                    ext=ext,
                    decl=wf_decl,
                    has_adapter=pid in self._workflow_adapters,
                )
                adapter = self._workflow_adapters.get(pid)
                providers.append(
                    RegisteredAutomationProvider(
                        provider_id=pid,
                        kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
                        display_name=str(ext.get("display_name") or pid),
                        deployment=str(wf_decl.get("deployment") or "local"),
                        first_party=False,
                        enabled=eligible,
                        capabilities=(
                            adapter.capabilities().model_dump()
                            if adapter is not None
                            else WorkflowCapabilitySet().model_dump()
                        ),
                        status=status,
                        installation_id=ext_installation_id or f"ext:{pid}",
                        eligible=eligible,
                        eligibility_reason=reason,
                    )
                )
        return providers

    def _validate_next_selection(
        self,
        *,
        current: AutomationProviderSelection,
        task_provider_id: Optional[str],
        workflow_provider_id: Optional[str],
        catalog_extensions: Optional[List[Dict[str, Any]]],
    ) -> Tuple[str, str]:
        providers = {
            (p.kind, p.provider_id): p
            for p in self.list_providers(catalog_extensions=catalog_extensions)
        }
        next_task = task_provider_id or current.task_provider_id
        next_wf = workflow_provider_id or current.workflow_provider_id

        task_entry = providers.get((AutomationProviderKind.TASK_MANAGEMENT, next_task))
        if task_entry is None or not task_entry.eligible:
            reason = task_entry.eligibility_reason if task_entry else "unregistered"
            raise ValueError(
                f"Task provider '{next_task}' is not active or enabled ({reason})"
            )

        wf_entry = providers.get((AutomationProviderKind.WORKFLOW_AUTOMATION, next_wf))
        if wf_entry is None or not wf_entry.eligible:
            reason = wf_entry.eligibility_reason if wf_entry else "unregistered"
            raise ValueError(
                f"Workflow provider '{next_wf}' is not active or enabled ({reason})"
            )
        return next_task, next_wf

    def update_selection(
        self,
        *,
        tenant_id: str,
        task_provider_id: Optional[str] = None,
        workflow_provider_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> AutomationProviderSelection:
        current = self.get_selection(tenant_id)
        if expected_revision is not None and expected_revision != current.revision:
            raise AutomationProviderSelectionConflictError(
                f"expected_revision {expected_revision} does not match current revision {current.revision}"
            )
        next_task, next_wf = self._validate_next_selection(
            current=current,
            task_provider_id=task_provider_id,
            workflow_provider_id=workflow_provider_id,
            catalog_extensions=catalog_extensions,
        )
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

    async def update_selection_async(
        self,
        *,
        tenant_id: str,
        actor_user_id: str,
        task_provider_id: Optional[str] = None,
        workflow_provider_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
        correlation_id: str = "",
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> AutomationProviderSelection:
        if self._selection_repository is None:
            return self.update_selection(
                tenant_id=tenant_id,
                task_provider_id=task_provider_id,
                workflow_provider_id=workflow_provider_id,
                expected_revision=expected_revision,
                catalog_extensions=catalog_extensions,
            )

        current = await self._selection_repository.get_selection(tenant_id)
        if expected_revision is not None and expected_revision != current.revision:
            raise AutomationProviderSelectionConflictError(
                f"expected_revision {expected_revision} does not match current revision {current.revision}"
            )
        next_task, next_wf = self._validate_next_selection(
            current=current,
            task_provider_id=task_provider_id,
            workflow_provider_id=workflow_provider_id,
            catalog_extensions=catalog_extensions,
        )
        return await self._selection_repository.update_selection(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            task_provider_id=next_task,
            workflow_provider_id=next_wf,
            scheduler_provider_id=current.scheduler_provider_id,
            editor_id=current.editor_id,
            # Omitted fields were expanded from current; never accept that stale
            # snapshot under a later revision, even if the caller omitted CAS.
            expected_revision=current.revision,
            correlation_id=correlation_id,
        )

    async def record_resource_ownership_async(
        self,
        *,
        tenant_id: str,
        resource_kind: str,
        resource_id: str,
        provider_id: str,
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> AutomationResourceOwnership:
        # Creation must pass its actual provider, never the mutable workspace default.
        # Native schedule ownership is written by the canonical PostgreSQL insert trigger.
        if resource_kind not in {"task", "workflow"}:
            raise ValueError("unsupported_resource_kind")
        selection = await self.get_selection_async(tenant_id)
        kind = (
            AutomationProviderKind.TASK_MANAGEMENT
            if resource_kind == "task"
            else AutomationProviderKind.WORKFLOW_AUTOMATION
        )
        resolved_provider = provider_id
        conn = self.connection_for(
            tenant_id=tenant_id,
            provider_id=resolved_provider,
            kind=kind,
            selection=selection,
            catalog_extensions=catalog_extensions,
        )
        if not conn.enabled:
            raise ValueError("resource_owner_provider_unavailable")
        if self._selection_repository is not None:
            return await self._selection_repository.record_resource_ownership(
                tenant_id=tenant_id,
                resource_kind=resource_kind,
                resource_id=resource_id,
                provider_id=resolved_provider,
                installation_id=conn.installation_id,
                connection_id=conn.connection_id,
            )
        key = (str(tenant_id), resource_kind, resource_id)
        existing = self._resource_ownership.get(key)
        if existing is not None:
            if (existing.provider_id, existing.installation_id, existing.connection_id) != (
                resolved_provider, conn.installation_id, conn.connection_id
            ):
                raise ValueError("resource_ownership_conflict")
            return existing
        created = AutomationResourceOwnership(
            tenant_id=str(tenant_id),
            resource_kind=resource_kind,
            resource_id=resource_id,
            provider_id=resolved_provider,
            installation_id=conn.installation_id,
            connection_id=conn.connection_id,
        )
        self._resource_ownership[key] = created
        return created

    async def resolve_workflow_for_resource_async(
        self,
        *,
        tenant_id: str,
        resource_id: str,
        catalog_extensions: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[WorkflowProviderAdapter, AutomationProviderConnection, str]:
        """Resolve ``provider_id -> installation_id -> connection_id -> resource_id``."""
        ownership: Optional[AutomationResourceOwnership] = None
        if self._selection_repository is not None:
            ownership = await self._selection_repository.resolve_resource_ownership(
                tenant_id=tenant_id,
                resource_kind="workflow",
                resource_id=resource_id,
            )
        else:
            ownership = self._resource_ownership.get((str(tenant_id), "workflow", resource_id))

        if ownership is None:
            raise ValueError("resource_ownership_unresolved")
        selection = await self.get_selection_async(tenant_id)
        provider_id = ownership.provider_id
        adapter = self.resolve_workflow_adapter(provider_id)
        if adapter is None:
            raise ValueError(f"No workflow adapter registered for provider '{provider_id}'")
        conn = self.connection_for(
            tenant_id=tenant_id,
            provider_id=provider_id,
            kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
            selection=selection,
            catalog_extensions=catalog_extensions,
        )
        if not conn.enabled:
            raise ValueError("resource_owner_provider_unavailable")
        if (conn.installation_id, conn.connection_id) != (
            ownership.installation_id, ownership.connection_id
        ):
            raise ValueError("resource_owner_connection_mismatch")
        return adapter, conn, resource_id


_gateway: Optional[AutomationGateway] = None


def get_automation_gateway() -> AutomationGateway:
    global _gateway
    if _gateway is None:
        _gateway = AutomationGateway(
            selection_repository=PostgresAutomationSelectionRepository()
        )
    return _gateway


__all__ = [
    "AutomationGateway",
    "RegisteredAutomationProvider",
    "get_automation_gateway",
]
