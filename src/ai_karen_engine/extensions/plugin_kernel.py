"""Canonical bridge between extension catalog truth and governed execution.

The extension platform manifest and registry own on-disk catalog truth. The
runtime registry is a typed execution projection of that catalog, not a second
discovery authority. All invocation is delegated to ExtensionExecutionService.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from ai_karen_engine.extensions.contracts import (
    DataClassification,
    ExecutionIsolationMode,
    ExtensionCapability,
    ExtensionExecutionContext,
    ExtensionExecutionRequest,
    ExtensionExecutionResult,
    ExtensionLifecycleState,
    ExtensionManifest as RuntimeExtensionManifestBase,
    ExtensionRegistration,
    RiskClass,
    ResultTrust,
    SideEffectLevel,
    TenantScope,
    TrustTier,
)
from ai_karen_engine.core.runtime.plugin_lifecycle_approval import (
    PluginLifecycleApprovalScope,
    PluginLifecycleKernelObservation,
)
from ai_karen_engine.extensions.executor import ExtensionExecutionService
from ai_karen_engine.extensions.lifecycle import ExtensionLifecycleManager
from ai_karen_engine.extensions.platform.core.host.loader import ExtensionLoader
from ai_karen_engine.extensions.platform.core.manifest import (
    ExtensionManifest as CatalogExtensionManifest,
)
from ai_karen_engine.extensions.platform.core.registry.plugin_registry import (
    PluginRegistry as CatalogPluginRegistry,
)
from ai_karen_engine.extensions.registry import ExtensionRegistry

logger = logging.getLogger("kari.extensions.plugin_kernel")
_CANONICAL_PLUGIN_ROOT = Path(__file__).resolve().parent / "plugins"


class RuntimeExtensionManifest(RuntimeExtensionManifestBase):
    """Execution projection with explicit manifest-level policy fallbacks."""

    risk_class: RiskClass = RiskClass.LOW
    data_classification: DataClassification = DataClassification.PUBLIC


class _NormalizedExtensionLoader(ExtensionLoader):
    """Load host manifests through the platform compatibility normalizer."""

    def load_manifest(self, extension_name: str) -> CatalogExtensionManifest:
        extension_dir = self._resolve_extension_dir(extension_name)
        if extension_dir is None or not extension_dir.exists():
            raise FileNotFoundError(
                f"Extension directory for '{extension_name}' does not exist"
            )
        manifest_file = self._find_manifest_file(extension_dir)
        if manifest_file is None:
            raise FileNotFoundError(
                f"Manifest file not found for extension '{extension_name}'"
            )
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Extension manifest must be a JSON object")
        return CatalogExtensionManifest.from_dict(raw)


class _RuntimeInstanceAdapter:
    """Adapt existing ExtensionBase handlers to the canonical executor contract."""

    def __init__(self, instance: Any) -> None:
        self._instance = instance

    async def execute(
        self,
        payload: Dict[str, Any],
        context: ExtensionExecutionContext,
    ) -> Any:
        handler = getattr(self._instance, "execute", None)
        if not callable(handler):
            handler = getattr(self._instance, "run", None)
        if not callable(handler):
            raise RuntimeError("Extension exposes neither execute() nor run()")

        parameters = list(inspect.signature(handler).parameters.values())
        accepts_varargs = any(
            parameter.kind is inspect.Parameter.VAR_POSITIONAL
            for parameter in parameters
        )
        positional = [
            parameter
            for parameter in parameters
            if parameter.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        result = (
            handler(payload, context)
            if accepts_varargs or len(positional) >= 2
            else handler(payload)
        )
        return await result if inspect.isawaitable(result) else result


class _LazyRuntimeInstanceAdapter:
    """Resolve plugin code only when the canonical executor invokes the handler.

    The object itself is safe to register before authorization because it does
    not import or initialize plugin code. ``ExtensionExecutionService`` reaches
    this adapter only after plan, action, permission, RBAC, tenant, schema, and
    budget gates have passed.
    """

    def __init__(self, loader: _NormalizedExtensionLoader, plugin_id: str) -> None:
        self._loader = loader
        self._plugin_id = plugin_id
        self._adapter: Optional[_RuntimeInstanceAdapter] = None
        self._lock = asyncio.Lock()

    async def _resolve(self) -> _RuntimeInstanceAdapter:
        if self._adapter is not None:
            return self._adapter
        async with self._lock:
            if self._adapter is not None:
                return self._adapter
            instance = self._loader.load_extension(self._plugin_id)
            initialize = getattr(instance, "_initialize", None)
            is_initialized = getattr(instance, "is_initialized", None)
            already_initialized = (
                bool(is_initialized()) if callable(is_initialized) else False
            )
            if callable(initialize) and not already_initialized:
                await initialize()
            self._adapter = _RuntimeInstanceAdapter(instance)
            return self._adapter

    async def execute(
        self,
        payload: Dict[str, Any],
        context: ExtensionExecutionContext,
    ) -> Any:
        adapter = await self._resolve()
        return await adapter.execute(payload, context)

    async def forget_resolved_instance(self) -> None:
        """Revoke a cached handler after governed shutdown and module eviction.

        The kernel owns retirement and guards active executions. Holding the
        lazy resolver lock also prevents concurrent initialization from
        restoring the now-retired instance during invalidation.
        """
        async with self._lock:
            self._adapter = None


@dataclass(frozen=True)
class PluginCatalogRecord:
    manifest: CatalogExtensionManifest
    path: Path
    status: str
    checksum: Optional[str]
    error_message: Optional[str]
    is_valid: bool

    def as_dict(self) -> Dict[str, Any]:
        return {
            "manifest": self.manifest,
            "path": self.path,
            "status": self.status,
            "checksum": self.checksum,
            "error_message": self.error_message,
            "is_valid": self.is_valid,
            "dependencies_resolved": self.is_valid,
            "compatibility_checked": self.is_valid,
        }


class PluginKernel:
    """One bridge from catalog discovery to typed, governed execution."""

    EXECUTE_CAPABILITY = "execute"
    # Durable provenance is independent of the user-controlled disabled gate.
    # Uploading into the built-in root must never promote uploaded code to first-party.
    UPLOADED_ORIGIN_MARKER = ".karen-upload-origin"
    MANUAL_ENABLED_MARKER = ".karen-manual-enabled"
    MANUAL_ENABLED_CONTENT = "enabled\n"

    def __init__(
        self,
        extensions_root: Path,
        *,
        audit_sink: Any = None,
    ) -> None:
        self.extensions_root = Path(extensions_root)
        self._audit_sink = audit_sink
        self.catalog_registry = CatalogPluginRegistry(
            extensions_dir=str(self.extensions_root)
        )
        self.loader = _NormalizedExtensionLoader(str(self.extensions_root))
        self.runtime_registry = ExtensionRegistry()
        self.lifecycle = ExtensionLifecycleManager(self.runtime_registry)
        self.executor = ExtensionExecutionService(
            registry=self.runtime_registry,
            lifecycle=self.lifecycle,
            audit_sink=self._audit_sink,
        )
        self._catalog_manifests: Dict[str, CatalogExtensionManifest] = {}
        self._disabled: set[str] = set()
        # Retained even after a failed refresh updates catalog fingerprints.
        # Only a verified shutdown and module eviction can clear this fence.
        self._retirement_pending: set[str] = set()
        self._active: Dict[str, str] = {}
        self._initialized = False
        # Serialize catalog projection and explicit lifecycle mutations so
        # dependency eligibility cannot race enable/disable or refresh.
        self._state_lock = asyncio.Lock()

    @staticmethod
    def canonical_extensions_root() -> Path:
        """Single source of installed built-in extension package location."""
        return _CANONICAL_PLUGIN_ROOT

    @property
    def initialized(self) -> bool:
        return self._initialized

    def _is_builtin_root(self) -> bool:
        try:
            return self.extensions_root.resolve() == _CANONICAL_PLUGIN_ROOT.resolve()
        except OSError:
            return False

    def _is_uploaded_plugin(self, plugin_id: str) -> bool:
        """Detect a package published by the governed manual upload path."""
        marker = self.extensions_root / plugin_id / self.UPLOADED_ORIGIN_MARKER
        # A marker changed into a symlink is suspicious, not a trust upgrade.
        return marker.exists() or marker.is_symlink()

    def _explicitly_enabled(self, plugin_id: str) -> bool:
        """Read the canonical opt-in marker only when it is a valid regular file."""
        marker = self.extensions_root / plugin_id / self.MANUAL_ENABLED_MARKER
        return (
            not marker.is_symlink()
            and marker.is_file()
            and marker.read_text(encoding="utf-8") == self.MANUAL_ENABLED_CONTENT
        )

    def _persist_explicit_enable(self, plugin_id: str) -> None:
        """Publish opt-in only after the runtime transition has succeeded."""
        marker = self.extensions_root / plugin_id / self.MANUAL_ENABLED_MARKER
        if marker.is_symlink() or (marker.exists() and not marker.is_file()):
            raise ValueError("Unsafe plugin enabled-state path")
        if marker.is_file():
            if not self._explicitly_enabled(plugin_id):
                raise ValueError("Invalid plugin enabled-state marker")
            return
        temporary = marker.with_name(f".karen-enable-{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                handle.write(self.MANUAL_ENABLED_CONTENT)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, marker)
        finally:
            temporary.unlink(missing_ok=True)

    async def initialize(self, *, auto_discover: bool = True) -> None:
        if self._initialized:
            return
        if auto_discover:
            await self.refresh()
        self._initialized = True

    @staticmethod
    def _dependency_ids(manifest: CatalogExtensionManifest) -> list[str]:
        dependencies = manifest.dependencies
        raw = [
            *list(getattr(dependencies, "plugins", []) or []),
            *list(getattr(dependencies, "extensions", []) or []),
        ]
        normalized: list[str] = []
        for value in raw:
            dependency_id = str(value).split("@", 1)[0].strip()
            if dependency_id and dependency_id not in normalized:
                normalized.append(dependency_id)
        return normalized

    @classmethod
    def _dependency_errors(
        cls,
        manifests: Dict[str, CatalogExtensionManifest],
    ) -> Dict[str, list[str]]:
        graph = {
            plugin_id: cls._dependency_ids(manifest)
            for plugin_id, manifest in manifests.items()
        }
        errors: Dict[str, list[str]] = {}
        available = set(manifests)

        for plugin_id, dependencies in graph.items():
            missing = sorted(dep for dep in dependencies if dep not in available)
            if missing:
                errors.setdefault(plugin_id, []).append(
                    "Missing extension dependencies: " + ", ".join(missing)
                )

        visiting: list[str] = []
        visited: set[str] = set()

        def visit(plugin_id: str) -> None:
            if plugin_id in visited:
                return
            if plugin_id in visiting:
                cycle_start = visiting.index(plugin_id)
                cycle = visiting[cycle_start:] + [plugin_id]
                message = "Circular extension dependency: " + " -> ".join(cycle)
                for member in set(cycle):
                    errors.setdefault(member, []).append(message)
                return
            visiting.append(plugin_id)
            for dependency_id in graph.get(plugin_id, []):
                if dependency_id in graph:
                    visit(dependency_id)
            visiting.pop()
            visited.add(plugin_id)

        for plugin_id in graph:
            visit(plugin_id)
        return errors

    async def refresh_with_new_plugin_disabled(self, plugin_id: str) -> int:
        """Refresh after explicit upload without auto-enabling the new package."""
        async with self._state_lock:
            self._disabled.add(plugin_id)
            return await self._refresh_unlocked()

    async def refresh(self) -> int:
        """Refresh catalog and runtime eligibility under one lifecycle lock."""
        async with self._state_lock:
            return await self._refresh_unlocked()

    async def _refresh_unlocked(self) -> int:
        """Rebuild a complete execution projection without publishing partial state."""
        # Only an explicit user disable is persisted through the marker.
        # Default-disabled, channel-gated and dependency-blocked states are
        # derived, never promoted into permanent manual disablement.
        # Never retire an instance or rebuild registry while any execution is
        # in flight. The same state lock fences the execution admission.
        if self._active:
            raise RuntimeError("Cannot refresh plugins with active executions")
        previous_hashes = {
            plugin_id: (
                metadata.file_hash if metadata is not None else None
            )
            for plugin_id in self.catalog_registry.list_discovered()
            for metadata in [self.catalog_registry.get_metadata(plugin_id)]
        }
        await self.catalog_registry.refresh()
        # Uninstalled IDs must not retain in-memory lifecycle state. An
        # installed plugin's persisted disabled marker is read below.
        self._disabled.intersection_update(self.catalog_registry.list_discovered())

        runtime_registry = ExtensionRegistry()
        lifecycle = ExtensionLifecycleManager(runtime_registry)
        executor = ExtensionExecutionService(
            registry=runtime_registry,
            lifecycle=lifecycle,
            audit_sink=self._audit_sink,
        )
        catalog_manifests: Dict[str, CatalogExtensionManifest] = {}

        for plugin_id in self.catalog_registry.list_discovered():
            disabled_marker = self.extensions_root / plugin_id / ".karen-manual-disabled"
            if disabled_marker.is_file() or disabled_marker.is_symlink():
                self._disabled.add(plugin_id)
            metadata = self.catalog_registry.get_metadata(plugin_id)
            if metadata is None:
                continue
            try:
                raw = json.loads(
                    Path(metadata.manifest_path).read_text(encoding="utf-8")
                )
                catalog_manifests[plugin_id] = CatalogExtensionManifest.from_dict(raw)
            except Exception as exc:
                metadata.is_valid = False
                metadata.validation_errors.append(
                    f"Manifest normalization failed: {type(exc).__name__}"
                )
                logger.error("Failed to normalize manifest for %s: %s", plugin_id, exc)

        valid_manifests = {
            plugin_id: manifest
            for plugin_id, manifest in catalog_manifests.items()
            if (
                self.catalog_registry.get_metadata(plugin_id) is not None
                and bool(self.catalog_registry.get_metadata(plugin_id).is_valid)
            )
        }
        dependency_errors = self._dependency_errors(valid_manifests)
        for plugin_id, plugin_errors in dependency_errors.items():
            metadata = self.catalog_registry.get_metadata(plugin_id)
            if metadata is None:
                continue
            metadata.is_valid = False
            for error in plugin_errors:
                if error not in metadata.validation_errors:
                    metadata.validation_errors.append(error)

        # Dependency declarations are required runtime prerequisites, not
        # merely installation-time hints. Compute the fixed point of plugins
        # that may be enabled. A disabled or invalid dependency disables all
        # of its transitive dependents; never activate it as a side effect.
        enabled = {
            plugin_id
            for plugin_id, manifest in catalog_manifests.items()
            if (
                (metadata := self.catalog_registry.get_metadata(plugin_id)) is not None
                and metadata.is_valid
                and plugin_id not in self._disabled
                and plugin_id not in self._retirement_pending
                and not self._is_uploaded_plugin(plugin_id)
                and manifest.capabilities.communication_channel is None
                and manifest.capabilities.task_provider is None
                and manifest.capabilities.workflow_provider is None
                and (manifest.rbac.default_enabled or self._explicitly_enabled(plugin_id))
                and not (self.extensions_root / plugin_id / self.MANUAL_ENABLED_MARKER).is_symlink()
            )
        }
        while True:
            blocked = {
                plugin_id
                for plugin_id in enabled
                if any(
                    dependency not in enabled
                    for dependency in self._dependency_ids(catalog_manifests[plugin_id])
                )
            }
            if not blocked:
                break
            enabled.difference_update(blocked)

        for plugin_id, catalog_manifest in catalog_manifests.items():
            metadata = self.catalog_registry.get_metadata(plugin_id)
            if metadata is None or not metadata.is_valid:
                continue

            registration = ExtensionRegistration(
                manifest=self._project_runtime_manifest(catalog_manifest, plugin_id=plugin_id),
                state=ExtensionLifecycleState.DISCOVERED,
                checksum=metadata.file_hash,
                instance=_LazyRuntimeInstanceAdapter(self.loader, plugin_id),
            )
            await runtime_registry.register(registration)
            # Channel transports must remain inactive until the governed
            # Gateway supplies admission, identity binding and delivery fencing.
            target = (
                ExtensionLifecycleState.ENABLED
                if plugin_id in enabled
                else ExtensionLifecycleState.DISABLED
            )
            await runtime_registry.update_state(plugin_id, target)

        # A successful catalog projection may replace a Python package in
        # place, or remove it entirely. Retire only invalidated loaded
        # instances; unchanged loaded plugins retain their resources.
        for plugin_id, instance in self.loader.get_loaded_extensions().items():
            metadata = self.catalog_registry.get_metadata(plugin_id)
            if (
                metadata is None
                or not metadata.is_valid
                or not metadata.file_hash
                or previous_hashes.get(plugin_id) != metadata.file_hash
                or plugin_id in self._retirement_pending
            ):
                await self._retire_loaded_plugin(plugin_id, instance)

        self.runtime_registry = runtime_registry
        self.lifecycle = lifecycle
        self.executor = executor
        self._catalog_manifests = catalog_manifests
        self._initialized = True
        return len(self.catalog_registry.list_discovered())

    @staticmethod
    def _declared_permissions(manifest: CatalogExtensionManifest) -> list[str]:
        permissions = manifest.permissions
        declared: list[str] = []

        def add(permission_id: str) -> None:
            normalized = str(permission_id).strip()
            if normalized and normalized not in declared:
                declared.append(normalized)

        boolean_permissions = {
            "memory_read": "memory_read",
            "memory_write": "memory_write",
            "user_data_read": "user_data_read",
            "user_data_write": "user_data_write",
            "system_config_read": "system_config_read",
            "system_config_write": "system_config_write",
        }
        for attribute, permission_id in boolean_permissions.items():
            if bool(getattr(permissions, attribute, False)):
                add(permission_id)

        if list(getattr(permissions, "tools", []) or []):
            add("tool_access")
            for tool_id in getattr(permissions, "tools", []) or []:
                add(f"tool_access:{tool_id}")

        for category in (
            "data_access",
            "plugin_access",
            "system_access",
            "network_access",
        ):
            values = list(getattr(permissions, category, []) or [])
            if not values:
                continue
            add(category)
            for value in values:
                add(f"{category}:{value}")

        return declared

    @staticmethod
    def execution_input_schema(manifest: CatalogExtensionManifest) -> Dict[str, Any]:
        """Projection of action parameters, never the persistent config schema.

        If a plugin declares configuration but no invocation schema, it can
        only receive an empty action payload until it declares a separate
        input contract. Existing plugins without configuration preserve
        their legacy parameter behavior.
        """
        if manifest.execution_input_schema is not None:
            schema = manifest.execution_input_schema.model_dump()
            schema["additionalProperties"] = schema.pop("additional_properties")
            if manifest.config_schema is not None:
                schema["additionalProperties"] = False
            return schema
        if manifest.config_schema is not None:
            return {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            }
        return {}

    def _project_runtime_manifest(
        self, manifest: CatalogExtensionManifest, *, plugin_id: str | None = None
    ) -> RuntimeExtensionManifest:
        schema = self.execution_input_schema(manifest)

        roles = [
            getattr(role, "value", str(role))
            for role in (manifest.rbac.allowed_roles or [])
        ]
        required_permissions = self._declared_permissions(manifest)
        channel = manifest.capabilities.communication_channel
        task_provider = manifest.capabilities.task_provider
        workflow_provider = manifest.capabilities.workflow_provider
        is_specialized_automation = (
            task_provider is not None or workflow_provider is not None
        )
        if channel is None and not is_specialized_automation:
            capabilities = [
                ExtensionCapability(
                    id=self.EXECUTE_CAPABILITY,
                    input_schema=schema,
                    required_permissions=required_permissions,
                    required_roles=roles,
                    risk_class=RiskClass.LOW,
                    data_classification=DataClassification.PUBLIC,
                    provides_ui=manifest.capabilities.provides_ui,
                    provides_api=manifest.capabilities.provides_api,
                    provides_background_tasks=manifest.capabilities.provides_background_tasks,
                    provides_webhooks=manifest.capabilities.provides_webhooks,
                    prompt_contract_id=manifest.prompt_files.contract_id,
                )
            ]
        elif channel is not None:
            # Host-discovered transport contract, never generic plugin execute.
            # This remains disabled until a separate governed Gateway exists.
            capabilities = [
                ExtensionCapability(
                    id="communication_channel",
                    version=channel.version,
                    required_permissions=required_permissions,
                    required_roles=roles,
                    risk_class=RiskClass.HIGH,
                    data_classification=DataClassification.CONFIDENTIAL,
                    side_effect_level=SideEffectLevel.EXTERNAL,
                    result_trust=ResultTrust.UNTRUSTED_EXTERNAL,
                    requires_network=bool(manifest.permissions.network_access),
                    requires_credentials=True,
                    supports_streaming=channel.supports_streaming,
                    provides_webhooks="webhook" in channel.ingress,
                )
            ]
        else:
            # Host-discovered automation provider contracts; activation requires
            # the governed Automation Gateway (KAS-EXT-02).
            capabilities = []
            if task_provider is not None:
                capabilities.append(
                    ExtensionCapability(
                        id="task_provider",
                        version=task_provider.version,
                        required_permissions=required_permissions,
                        required_roles=roles,
                        risk_class=RiskClass.HIGH
                        if task_provider.deployment == "remote"
                        else RiskClass.MEDIUM,
                        data_classification=DataClassification.CONFIDENTIAL,
                        side_effect_level=SideEffectLevel.EXTERNAL
                        if task_provider.deployment == "remote"
                        else SideEffectLevel.WRITE,
                        result_trust=ResultTrust.UNTRUSTED_EXTERNAL
                        if task_provider.deployment == "remote"
                        else ResultTrust.VERIFIED,
                        requires_network=bool(manifest.permissions.network_access),
                        requires_credentials=task_provider.authentication != "none",
                    )
                )
            if workflow_provider is not None:
                capabilities.append(
                    ExtensionCapability(
                        id="workflow_provider",
                        version=workflow_provider.version,
                        required_permissions=required_permissions,
                        required_roles=roles,
                        risk_class=RiskClass.HIGH
                        if workflow_provider.deployment == "remote"
                        else RiskClass.MEDIUM,
                        data_classification=DataClassification.CONFIDENTIAL,
                        side_effect_level=SideEffectLevel.EXTERNAL
                        if workflow_provider.deployment == "remote"
                        else SideEffectLevel.WRITE,
                        result_trust=ResultTrust.UNTRUSTED_EXTERNAL
                        if workflow_provider.deployment == "remote"
                        else ResultTrust.VERIFIED,
                        requires_network=bool(manifest.permissions.network_access),
                        requires_credentials=workflow_provider.authentication != "none",
                    )
                )

        metadata = {
            "display_name": manifest.display_name,
            "author": manifest.author,
            "license": manifest.license,
            "category": manifest.category,
            "tags": list(manifest.tags),
            "catalog_api_version": manifest.api_version,
        }
        if channel is not None:
            metadata["communication_channel"] = channel.model_dump()
        if task_provider is not None:
            metadata["task_provider"] = task_provider.model_dump()
        if workflow_provider is not None:
            metadata["workflow_provider"] = workflow_provider.model_dump()
        origin_plugin_id = plugin_id or manifest.name
        trust_tier = (
            TrustTier.FIRST_PARTY
            if self._is_builtin_root() and not self._is_uploaded_plugin(origin_plugin_id)
            else TrustTier.UNTRUSTED
        )
        is_remote_automation = any(
            decl is not None and decl.deployment == "remote"
            for decl in (task_provider, workflow_provider)
        )
        needs_automation_creds = any(
            decl is not None and decl.authentication != "none"
            for decl in (task_provider, workflow_provider)
        )
        return RuntimeExtensionManifest(
            id=manifest.name,
            name=manifest.name,
            version=manifest.version,
            plugin_api_version=manifest.api_version,
            description=manifest.description,
            entrypoint=manifest.entrypoint or "handler:MainExtension",
            capabilities=capabilities,
            required_permissions=required_permissions,
            required_roles=roles,
            tenant_scope=TenantScope.SINGLE,
            input_schema=schema,
            prompt_contract_id=manifest.prompt_files.contract_id,
            enabled_by_default=(
                manifest.rbac.default_enabled
                and channel is None
                and not is_specialized_automation
            ),
            trusted_ui=False,
            trust_tier=trust_tier,
            isolation_mode=ExecutionIsolationMode.IN_PROCESS,
            metadata=metadata,
            risk_class=(
                RiskClass.HIGH
                if (channel is not None or is_remote_automation)
                else (RiskClass.MEDIUM if is_specialized_automation else RiskClass.LOW)
            ),
            data_classification=(
                DataClassification.CONFIDENTIAL
                if (channel is not None or is_specialized_automation)
                else DataClassification.PUBLIC
            ),
            side_effect_level=(
                SideEffectLevel.EXTERNAL
                if (channel is not None or is_remote_automation)
                else (SideEffectLevel.WRITE if is_specialized_automation else SideEffectLevel.NONE)
            ),
            requires_network=(
                bool(manifest.permissions.network_access)
                if (channel is not None or is_specialized_automation)
                else False
            ),
            requires_credentials=channel is not None or needs_automation_creds,
        )

    def get_catalog_manifest(self, plugin_id: str) -> Optional[CatalogExtensionManifest]:
        return self._catalog_manifests.get(plugin_id)

    def get_channel_activation_manifest(
        self, plugin_id: str,
    ) -> Optional[CatalogExtensionManifest]:
        """Read canonical installed channel truth without enabling plugin execution.

        Communication capabilities deliberately remain DISABLED to the generic
        ExtensionExecutionService. Channel Gateway authorizes each tenant-owned
        connection separately. A manually disabled or invalid installation
        overrides any connection-enabled state.
        """
        record = self.get_record(plugin_id)
        registration = self.runtime_registry.get(plugin_id)
        manifest = self.get_catalog_manifest(plugin_id)
        if (
            record is None
            or record["is_valid"] is not True
            or registration is None
            or registration.state is not ExtensionLifecycleState.DISABLED
            or manifest is None
            or manifest.capabilities.communication_channel is None
        ):
            return None
        marker = self.extensions_root / plugin_id / ".karen-manual-disabled"
        if marker.is_symlink() or marker.exists():
            return None
        return manifest

    def is_canonical_channel_adapter(self, plugin_id: str, adapter: Any) -> bool:
        """Require installed, host-loaded channel code, never a caller stub.

        Generic extension registrations stay disabled for execution. This
        strictly checks object identity against the canonical loader's
        process-local installed extension instance, after catalog gating.
        """
        if self.get_channel_activation_manifest(plugin_id) is None:
            return False
        try:
            return self.loader.load_extension(plugin_id) is adapter
        except Exception as exc:
            logger.warning(
                "channel.adapter_resolution_failed",
                extra={"installation_id": plugin_id, "error_type": type(exc).__name__},
            )
            return False

    def get_required_permissions(self, plugin_id: str) -> list[str]:
        registration = self.runtime_registry.get(plugin_id)
        if registration is None:
            return []
        return list(registration.manifest.required_permissions)

    def get_record(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        metadata = self.catalog_registry.get_metadata(plugin_id)
        manifest = self._catalog_manifests.get(plugin_id)
        if metadata is None or manifest is None:
            return None
        registration = self.runtime_registry.get(plugin_id)
        status = (
            registration.state.value
            if registration is not None
            else "error" if not metadata.is_valid else "discovered"
        )
        error_message = (
            "; ".join(metadata.validation_errors)
            if metadata.validation_errors
            else None
        )
        record = PluginCatalogRecord(
            manifest=manifest,
            path=metadata.directory,
            status=status,
            checksum=metadata.file_hash,
            error_message=error_message,
            is_valid=bool(metadata.is_valid),
        ).as_dict()
        if self._is_uploaded_plugin(plugin_id):
            record["activation_blocked_reason"] = "isolated_runtime_required"
        return record

    async def observe_lifecycle_for_finalization(
        self, plugin_id: str, *, operation_id: str
    ) -> PluginLifecycleKernelObservation:
        """Inspect one actual kernel state without granting a lifecycle action.

        Only the canonical backend should call this after executing an already
        reserved, freshly approved operation. It is not a cross-worker fence
        and does not make legacy management paths safe for chat mutations.
        """
        async with self._state_lock:
            return self._observe_lifecycle_unlocked(
                plugin_id, operation_id=operation_id
            )

    async def observe_active_host_lifecycle(
        self, request: ExtensionExecutionRequest, *, operation_id: str,
    ) -> PluginLifecycleKernelObservation:
        """Inspect the same canonical state while an exact host request is pinned."""
        async with self._state_lock:
            if self._active.get(request.context.request_id) != request.plugin_id:
                raise PermissionError("plugin_host_execution_not_active")
            observation = self._observe_lifecycle_unlocked(
                request.plugin_id, operation_id=operation_id,
                active_request_id=request.context.request_id,
            )
            if observation.observed_state != "enabled":
                raise PermissionError("plugin_host_execution_not_enabled")
            return observation

    def _observe_lifecycle_unlocked(
        self, plugin_id: str, *, operation_id: str, active_request_id: str | None = None,
    ) -> PluginLifecycleKernelObservation:
        """Return locally verified state while the kernel lifecycle lock is held.

        Callers must hold the kernel state lock. This is not durable authorization.
        """
        if not self._initialized:
            raise RuntimeError("Plugin kernel is not initialized")
        if plugin_id in self._retirement_pending:
            raise RuntimeError("Plugin retirement is not verified")
        if active_request_id is None:
            if plugin_id in self._active.values():
                raise RuntimeError("Plugin has active executions")
        elif self._active.get(active_request_id) != plugin_id:
            raise PermissionError("plugin_host_execution_not_active")
        record = self.get_record(plugin_id)
        registration = self.runtime_registry.get(plugin_id)
        manifest = self._catalog_manifests.get(plugin_id)
        if (
            record is None
            or registration is None
            or manifest is None
            or record.get("dependencies_resolved") is not True
            or record.get("compatibility_checked") is not True
            or self._is_uploaded_plugin(plugin_id)
        ):
            raise RuntimeError("Verified general plugin installation unavailable")
        # The communication and voice owners have dedicated lifecycle
        # contracts and cannot be finalized as generic plugins.
        capabilities = manifest.capabilities
        if (
            capabilities.communication_channel is not None
            or capabilities.voice_modality is not None
            or capabilities.task_provider is not None
            or capabilities.workflow_provider is not None
        ):
            raise RuntimeError("Specialized plugin lifecycle authority required")
        state = registration.state
        if state not in {
            ExtensionLifecycleState.ENABLED, ExtensionLifecycleState.DISABLED
        }:
            raise RuntimeError("Plugin runtime state is not terminal")
        observed_state = (
            "enabled" if state is ExtensionLifecycleState.ENABLED else "disabled"
        )
        if record.get("status") != observed_state:
            raise RuntimeError("Catalog and runtime lifecycle states disagree")
        root = self.extensions_root / plugin_id
        disabled_marker = root / ".karen-manual-disabled"
        enabled_marker = root / self.MANUAL_ENABLED_MARKER
        if (
            root.is_symlink()
            or not root.is_dir()
            or disabled_marker.is_symlink()
            or enabled_marker.is_symlink()
            or (
                enabled_marker.exists()
                and not self._explicitly_enabled(plugin_id)
            )
        ):
            raise RuntimeError("Untrusted plugin lifecycle marker")
        if observed_state == "disabled":
            # A first-party, default-disabled manifest is an authoritative
            # *initial* opt-in precondition, not evidence that a user disabled
            # the plugin. Keep non-bundled paths on the explicit-marker gate.
            # A previous enable marker prevents a later failed disable from
            # masquerading as initial package state.
            bundled_initial_disabled = (
                self._is_builtin_root()
                and not manifest.rbac.default_enabled
                and not enabled_marker.exists()
                and not self._is_uploaded_plugin(plugin_id)
            )
            if not disabled_marker.is_file() and not bundled_initial_disabled:
                raise RuntimeError("Explicit disable marker is missing")
        else:
            if disabled_marker.exists():
                raise RuntimeError("Plugin still has the disabled marker")
            if (
                not manifest.rbac.default_enabled
                and not self._explicitly_enabled(plugin_id)
            ):
                raise RuntimeError("Explicit enable marker is missing")
        # Catalog file_hash is a legacy MD5 directory fingerprint. The
        # durable lifecycle approval contract requires SHA-256 of the
        # loader-selected immutable manifest, independent of state markers.
        manifest_path = self.loader._find_manifest_file(root)
        if (
            manifest_path is None
            or manifest_path.is_symlink()
            or not manifest_path.is_file()
            or manifest_path.parent.resolve() != root.resolve()
        ):
            raise RuntimeError("Canonical plugin manifest is unavailable")
        # A changed on-disk manifest cannot be attested against a
        # previously loaded runtime registration even when its SHA is new.
        try:
            observed_manifest = self.loader.load_manifest(plugin_id)
        except Exception as exc:
            raise RuntimeError(
                "Installed manifest cannot be revalidated"
            ) from exc
        if observed_manifest != manifest:
            raise RuntimeError("Installed manifest drifted after registration")
        digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        return PluginLifecycleKernelObservation(
            operation_id=operation_id,
            installation_id=plugin_id,
            manifest_checksum=digest,
            observed_state=observed_state,
        )

    async def transition_prepared_lifecycle(
        self,
        scope: PluginLifecycleApprovalScope,
        *,
        operation_id: str,
    ) -> PluginLifecycleKernelObservation:
        """Atomically compare local state, transition, and attest the result.

        This is a host-only building block, not an approval grant or public
        lifecycle path. Its caller must independently prove a fresh RuntimePolicy
        decision and an exclusive durable global claim before calling it and
        must complete the PostgreSQL receipt afterward. The process-local lock
        alone does not serialize separate workers. An exception after a
        physical transition is uncertain, never a reason to retry blindly.
        """
        if not isinstance(scope, PluginLifecycleApprovalScope):
            raise TypeError("Validated lifecycle approval scope required")
        async with self._state_lock:
            before = self._observe_lifecycle_unlocked(
                scope.installation_id, operation_id=operation_id
            )
            if (
                before.observed_state != scope.expected_state
                or before.manifest_checksum != scope.manifest_checksum
            ):
                raise RuntimeError("Kernel state or manifest changed before lifecycle mutation")
            if scope.action == "enable":
                performed = await self._enable_unlocked(scope.installation_id)
                target_state = "enabled"
            else:
                performed = await self._disable_unlocked(scope.installation_id)
                target_state = "disabled"
            if not performed:
                raise RuntimeError("Claimed plugin lifecycle transition was not performed")
            after = self._observe_lifecycle_unlocked(
                scope.installation_id, operation_id=operation_id
            )
            if (
                after.observed_state != target_state
                or after.manifest_checksum != scope.manifest_checksum
            ):
                raise RuntimeError("Plugin lifecycle post-transition evidence is indeterminate")
            return after

    def list_records(self) -> list[Dict[str, Any]]:
        records: list[Dict[str, Any]] = []
        for plugin_id in self.catalog_registry.list_discovered():
            record = self.get_record(plugin_id)
            if record is not None:
                records.append(record)
        return records

    async def _retire_loaded_plugin(self, plugin_id: str, instance: Any) -> None:
        """Shutdown a loaded plugin before evicting its Python module cache.

        If cleanup fails, revoke the previous registry's permission to run
        the stale instance and retain its cache for explicit recovery.
        """
        shutdown = getattr(instance, "_shutdown", None)
        is_shutdown = getattr(instance, "is_shutdown", None)
        if callable(shutdown) and not (
            callable(is_shutdown) and is_shutdown()
        ):
            try:
                await shutdown()
            except BaseException as exc:
                self._retirement_pending.add(plugin_id)
                previous = self.runtime_registry.get(plugin_id)
                if previous is not None:
                    await self.runtime_registry.update_state(
                        plugin_id, ExtensionLifecycleState.DISABLED
                    )
                logger.error(
                    "plugin.kernel.retirement_failed",
                    extra={"plugin_id": plugin_id,
                           "error_type": type(exc).__name__},
                )
                raise
        self.loader.forget_loaded_extension(plugin_id)
        registration = self.runtime_registry.get(plugin_id)
        if registration is not None and isinstance(
            registration.instance, _LazyRuntimeInstanceAdapter
        ):
            # The registry survives explicit disable/enable, so its lazy
            # adapter must not revive the shutdown filesystem instance.
            await registration.instance.forget_resolved_instance()
        self._retirement_pending.discard(plugin_id)

    def _required_by_enabled_plugin(self, dependency_id: str) -> bool:
        """Check direct and transitive registered requirements, without imports."""
        for plugin_id, manifest in self._catalog_manifests.items():
            registration = self.runtime_registry.get(plugin_id)
            if (
                plugin_id == dependency_id
                or registration is None
                or registration.state is not ExtensionLifecycleState.ENABLED
            ):
                continue
            remaining = list(self._dependency_ids(manifest))
            visited: set[str] = set()
            while remaining:
                required = remaining.pop()
                if required == dependency_id:
                    return True
                if required not in visited:
                    visited.add(required)
                    found = self._catalog_manifests.get(required)
                    if found is not None:
                        remaining.extend(self._dependency_ids(found))
        return False

    async def enable(self, plugin_id: str) -> bool:
        async with self._state_lock:
            return await self._enable_unlocked(plugin_id)

    async def _enable_unlocked(self, plugin_id: str) -> bool:
        if plugin_id in self._retirement_pending:
            raise RuntimeError("Plugin retirement incomplete; cannot enable")
        registration = self.runtime_registry.get(plugin_id)
        if registration is None:
            return False
        if self._is_uploaded_plugin(plugin_id):
            raise ValueError(
                "Uploaded plugin execution requires a verified isolated runtime"
            )
        manifest = self._catalog_manifests.get(plugin_id)
        if manifest is not None:
            missing = [
                dependency
                for dependency in self._dependency_ids(manifest)
                if (
                    (required := self.runtime_registry.get(dependency)) is None
                    or required.state is not ExtensionLifecycleState.ENABLED
                )
            ]
            if missing:
                raise ValueError(
                    "Required plugin dependencies must be enabled first: "
                    + ", ".join(sorted(missing))
                )
        if any(
            capability.id == "communication_channel"
            for capability in getattr(registration.manifest, "capabilities", ())
        ):
            raise ValueError(
                "Communication channel activation requires the governed Channel Gateway"
            )
        if any(
            capability.id in {"task_provider", "workflow_provider"}
            for capability in getattr(registration.manifest, "capabilities", ())
        ):
            raise ValueError(
                "Automation provider activation requires the governed Automation Gateway"
            )
        marker = self.extensions_root / plugin_id / ".karen-manual-disabled"
        enabled_marker = self.extensions_root / plugin_id / self.MANUAL_ENABLED_MARKER
        if (
            marker.is_symlink()
            or enabled_marker.is_symlink()
            or not marker.parent.is_dir()
            or marker.parent.is_symlink()
            or (enabled_marker.exists() and not enabled_marker.is_file())
        ):
            raise ValueError("Unsafe plugin activation marker")
        # A marker for an explicitly enabled default-disabled plugin is the
        # durable user choice, separate from the manifest's default.
        requires_opt_in = manifest is not None and not manifest.rbac.default_enabled
        if requires_opt_in and enabled_marker.is_file() and not self._explicitly_enabled(plugin_id):
            raise ValueError("Invalid plugin enabled-state marker")
        await self.runtime_registry.update_state(plugin_id, ExtensionLifecycleState.ENABLED)
        was_explicitly_enabled = enabled_marker.is_file()
        try:
            if requires_opt_in:
                self._persist_explicit_enable(plugin_id)
            if marker.is_file():
                marker.unlink()
        except Exception:
            # If durable write-through failed, never report a successful enable.
            # The manual-disabled marker, if present, continues to take priority.
            if requires_opt_in and not was_explicitly_enabled:
                enabled_marker.unlink(missing_ok=True)
            await self.runtime_registry.update_state(
                plugin_id, ExtensionLifecycleState.DISABLED
            )
            self._disabled.add(plugin_id)
            raise
        self._disabled.discard(plugin_id)
        return True

    async def disable(self, plugin_id: str) -> bool:
        async with self._state_lock:
            return await self._disable_unlocked(plugin_id)

    async def _disable_unlocked(self, plugin_id: str) -> bool:
        registration = self.runtime_registry.get(plugin_id)
        if registration is None:
            return False
        # A running handler cannot be shut down from under its execution.
        # Explicit disable remains a separate governed operation.
        if plugin_id in self._active.values():
            raise RuntimeError("Cannot disable a plugin with active executions")
        # Refuse to break any already-enabled dependent rather than silently
        # leaving it executable against a disabled transitive prerequisite.
        # The refusal happens before touching the durable disabled marker.
        if self._required_by_enabled_plugin(plugin_id):
            raise ValueError("Plugin is required by an enabled dependent")
        marker = self.extensions_root / plugin_id / ".karen-manual-disabled"
        enabled_marker = self.extensions_root / plugin_id / self.MANUAL_ENABLED_MARKER
        if (
            marker.is_symlink()
            or enabled_marker.is_symlink()
            or (enabled_marker.exists() and not enabled_marker.is_file())
            or not marker.parent.is_dir()
            or marker.parent.is_symlink()
        ):
            raise ValueError("Unsafe plugin disabled-state path")
        # Persist explicit disable before transitioning runtime state.
        # If transition fails, retaining the marker is fail-closed.
        if not marker.exists():
            with marker.open("x", encoding="utf-8") as handle:
                handle.write("Plugin disabled explicitly; requires enable\n")
        self._disabled.add(plugin_id)
        await self.runtime_registry.update_state(plugin_id, ExtensionLifecycleState.DISABLED)
        # The disable marker was durable before this transition. Remove any
        # explicit-enable state only afterwards; if removal fails, the disable
        # marker still wins on the next process start.
        if enabled_marker.is_file():
            enabled_marker.unlink()
        # Disabling revokes execution and releases existing plugin resources;
        # enabling later must initialize a fresh instance.
        instance = self.loader.get_loaded_extensions().get(plugin_id)
        if instance is not None:
            await self._retire_loaded_plugin(plugin_id, instance)
        return True

    @asynccontextmanager
    async def _execution_scope(
        self, request: ExtensionExecutionRequest,
    ) -> AsyncIterator[ExtensionExecutionService]:
        """Pin one invocation to the existing local lifecycle authority."""
        request_id = request.context.request_id
        plugin_id = request.plugin_id
        async with self._state_lock:
            if request_id in self._active:
                raise RuntimeError("Plugin execution request ID already active")
            self._active[request_id] = plugin_id
            executor = self.executor
        try:
            yield executor
        finally:
            self._active.pop(request_id, None)

    async def execute(
        self, request: ExtensionExecutionRequest,
    ) -> ExtensionExecutionResult:
        async with self._execution_scope(request) as executor:
            return await executor.execute(request)

    async def admit(
        self, request: ExtensionExecutionRequest,
    ) -> ExtensionExecutionResult:
        """Use the canonical executor gates without running extension code."""
        async with self._execution_scope(request) as executor:
            return await executor.admit(request)

    @asynccontextmanager
    async def admitted_host_operation(
        self, request: ExtensionExecutionRequest,
    ) -> AsyncIterator[ExtensionExecutionResult]:
        """Keep lifecycle admission pinned for a trusted host operation.

        Unlike probe-only admission, require an actual invocation payload.
        No handler is executed and no runtime/session permission is minted.
        The caller must enforce the fresh authenticated operation authority.
        This is process-local; it does not establish a distributed lease.
        """
        async with self._execution_scope(request) as executor:
            result = await executor.admit(request, validate_payload=True)
            if result.status != "admitted":
                raise PermissionError("plugin_host_admission_denied")
            yield result

    def active_executions(self) -> Dict[str, str]:
        return dict(self._active)

    async def cleanup(self) -> None:
        async with self._state_lock:
            if self._active:
                raise RuntimeError("Cannot shut down plugins with active executions")
            failed = False
            for plugin_id, instance in self.loader.get_loaded_extensions().items():
                try:
                    await self._retire_loaded_plugin(plugin_id, instance)
                except Exception:
                    failed = True
                    logger.error(
                        "plugin.kernel.cleanup_incomplete",
                        extra={"plugin_id": plugin_id},
                    )
            self._initialized = False
            if failed:
                raise RuntimeError("Plugin cleanup incomplete")

    def registry_stats(self) -> Dict[str, Any]:
        records = self.list_records()
        by_status: Dict[str, int] = {}
        by_category: Dict[str, int] = {}
        for record in records:
            status = str(record.get("status", "unknown"))
            by_status[status] = by_status.get(status, 0) + 1
            manifest = record.get("manifest")
            category = str(getattr(manifest, "category", "general") or "general")
            by_category[category] = by_category.get(category, 0) + 1
        return {
            "total_plugins": len(records),
            "by_status": by_status,
            "by_category": by_category,
            "by_type": dict(by_category),
        }


__all__ = ["PluginKernel", "PluginCatalogRecord", "RuntimeExtensionManifest"]
