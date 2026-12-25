"""KAS-EXT-01: Pluggable task-management & workflow-automation provider contracts."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from ai_karen_engine.extensions.automation import (
    AutomationCapabilityCategory,
    AutomationCapabilityDescriptor,
    AutomationProviderConnection,
    AutomationProviderKind,
    AutomationProviderSelection,
    NormalizedExecutionReceipt,
    NormalizedTaskRecord,
    NormalizedWorkflowBinding,
    NormalizedWorkflowDefinition,
    NormalizedWorkflowNode,
    TaskCapabilitySet,
    WorkflowBindingReceipt,
    WorkflowCapabilitySet,
)
from ai_karen_engine.extensions.contracts import (
    DataClassification,
    ExtensionLifecycleState,
    ExtensionRegistration,
    RiskClass,
    SideEffectLevel,
)
from ai_karen_engine.extensions.platform.core.manager import ExtensionCoreManager
from ai_karen_engine.extensions.platform.core.manifest import ExtensionManifest
from ai_karen_engine.extensions.plugin_kernel import PluginKernel


def _workflow_provider_catalog(*, deployment: str = "remote", auth: str = "token"):
    return {
        "name": "n8n-workflow-adapter",
        "version": "1.0.0",
        "display_name": "n8n Workflow Adapter",
        "description": "Self-hosted n8n workflow provider contract",
        "author": "Karen",
        "license": "MIT",
        "category": "automation",
        "entrypoint": "handler:MainExtension",
        "permissions": {"network_access": ["n8n.local"]},
        "capabilities": {
            "task_provider": {
                "version": "1.0.0",
                "provider_id": "vikunja-tasks",
                "deployment": deployment,
                "authentication": auth,
                "supports_create": True,
                "supports_read": True,
            },
            "workflow_provider": {
                "version": "1.0.0",
                "provider_id": "n8n-workflows",
                "deployment": deployment,
                "authentication": auth,
                "supports_create": True,
                "supports_edit": True,
                "supports_execute": True,
                "supports_typed_bindings": True,
            },
        },
    }


def test_normalized_automation_records_are_frozen_and_closed():
    conn = AutomationProviderConnection(
        connection_id="conn-1",
        installation_id="inst-1",
        tenant_id="tenant-1",
        provider_id="n8n-workflows",
        provider_kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
        credential_handle="vault://n8n/token",
        revision=1,
        enabled=False,
    )
    assert conn.enabled is False
    with pytest.raises(ValidationError):
        conn.enabled = True  # type: ignore[misc]
    with pytest.raises(ValidationError):
        AutomationProviderConnection(
            connection_id="conn-1",
            installation_id="inst-1",
            tenant_id="tenant-1",
            provider_id="n8n-workflows",
            provider_kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
            revision=1,
            unexpected_field="bad",  # type: ignore[call-arg]
        )


def test_capability_sets_default_unsupported_and_receipts_require_aware_time():
    task_caps = TaskCapabilitySet(supports_read=True)
    assert task_caps.supports_create is False
    assert task_caps.supports_verification_contracts is False

    wf_caps = WorkflowCapabilitySet(supports_read=True, supports_execute=True)
    assert wf_caps.supports_human_approval is False
    assert wf_caps.supports_typed_bindings is False

    descriptor = AutomationCapabilityDescriptor(
        capability_id="n8n.http_request",
        category=AutomationCapabilityCategory.ACTION,
        display_name="HTTP Request",
    )
    assert descriptor.requires_approval is False

    with pytest.raises(ValidationError):
        NormalizedExecutionReceipt(
            run_id="run-1",
            workflow_id="wf-1",
            provider_id="n8n-workflows",
            status="completed",
            recorded_at=datetime(2026, 12, 24, 12, 0, 0),
        )

    receipt = NormalizedExecutionReceipt(
        run_id="run-1",
        workflow_id="wf-1",
        provider_id="n8n-workflows",
        status="completed",
        accepted=False,
        binding_receipts=(
            WorkflowBindingReceipt(
                name="research_notes",
                source_node_id="node-1",
                field="answer",
                value_type="string",
                sha256="a" * 64,
                bytes=42,
                required=True,
            ),
        ),
        recorded_at=datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert receipt.accepted is False
    assert receipt.binding_receipts[0].bytes == 42


def test_normalized_workflow_and_selection_defaults():
    selection = AutomationProviderSelection(tenant_id="tenant-1")
    assert selection.task_provider_id == "karen-tasks"
    assert selection.workflow_provider_id == "karen-jobs"
    assert selection.editor_id == "karen-studio"

    task = NormalizedTaskRecord(
        task_id="task-1",
        provider_id="karen-tasks",
        title="Research briefing",
        status="ready",
    )
    assert task.provider_id == "karen-tasks"

    node = NormalizedWorkflowNode(
        node_id="step-2",
        capability_id="karen.task",
        title="Synthesize",
        provider_id="karen-jobs",
        inputs=(
            NormalizedWorkflowBinding(
                name="briefing_input",
                source_node_id="step-1",
                field="answer",
                value_type="string",
            ),
        ),
    )
    wf = NormalizedWorkflowDefinition(
        workflow_id="wf-1",
        provider_id="karen-jobs",
        name="Morning Briefing",
        nodes=(node,),
    )
    assert wf.nodes[0].inputs[0].source_node_id == "step-1"


def test_manifest_rejects_invalid_automation_provider_declarations():
    bad_deploy = _workflow_provider_catalog(deployment="cloud_magic")
    with pytest.raises(ValidationError):
        ExtensionManifest.from_dict(bad_deploy)

    bad_auth = _workflow_provider_catalog(auth="basic_plaintext")
    with pytest.raises(ValidationError):
        ExtensionManifest.from_dict(bad_auth)

    extra_field = _workflow_provider_catalog()
    extra_field["capabilities"]["workflow_provider"]["arbitrary_exec"] = True
    with pytest.raises(ValidationError):
        ExtensionManifest.from_dict(extra_field)


def test_kernel_projects_automation_providers_disabled_by_default(tmp_path):
    declaration = ExtensionManifest.from_dict(_workflow_provider_catalog())
    kernel = PluginKernel(tmp_path)
    projected = kernel._project_runtime_manifest(declaration)

    assert [cap.id for cap in projected.capabilities] == [
        "task_provider",
        "workflow_provider",
    ]
    assert projected.enabled_by_default is False
    assert projected.risk_class is RiskClass.HIGH
    assert projected.side_effect_level is SideEffectLevel.EXTERNAL
    assert projected.data_classification is DataClassification.CONFIDENTIAL
    assert projected.capabilities[0].requires_credentials is True
    assert projected.capabilities[1].requires_network is True
    assert projected.metadata["task_provider"]["provider_id"] == "vikunja-tasks"
    assert projected.metadata["workflow_provider"]["provider_id"] == "n8n-workflows"

    manager_caps = ExtensionCoreManager._extension_capabilities(declaration)
    assert manager_caps["task_provider"]["status"] == "declaration_only"
    assert manager_caps["workflow_provider"]["status"] == "declaration_only"


@pytest.mark.asyncio
async def test_automation_provider_cannot_self_activate_without_gateway(tmp_path):
    kernel = PluginKernel(tmp_path)
    manifest = kernel._project_runtime_manifest(
        ExtensionManifest.from_dict(_workflow_provider_catalog())
    )
    await kernel.runtime_registry.register(
        ExtensionRegistration(
            manifest=manifest, state=ExtensionLifecycleState.DISCOVERED
        )
    )
    candidates = kernel.runtime_registry.get_capability_candidates(
        "workflow_provider", ">=1.0.0"
    )
    assert len(candidates) == 1
    assert candidates[0].manifest.name == "n8n-workflow-adapter"

    with pytest.raises(ValueError, match="governed Automation Gateway"):
        await kernel.enable("n8n-workflow-adapter")
    assert (
        kernel.runtime_registry.get("n8n-workflow-adapter").state
        is ExtensionLifecycleState.REGISTERED
    )
