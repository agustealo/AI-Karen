"""KAS-EXT-02: Native Tasks/Jobs adapters and governed Automation Gateway."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.automation.providers import router as providers_router
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.extensions.automation import (
    AutomationGateway,
    AutomationProviderKind,
    AutomationUnsupportedOperationError,
    KarenNativeTaskProvider,
    KarenNativeWorkflowProvider,
)
from ai_karen_engine.extensions.automation.contracts import (
    AutomationProviderSelection,
    AutomationProviderSelectionConflictError,
    TaskCapabilitySet,
    WorkflowCapabilitySet,
)
from ai_karen_engine.extensions.automation.gateway import get_automation_gateway


def _user(*, role: str = "user") -> UserData:
    return UserData(
        user_id="user-1",
        username="klocal",
        email="klocal@example.invalid",
        roles=[role],
        tenant_id="tenant-1",
        is_active=True,
        is_verified=True,
    )


@pytest.mark.asyncio
async def test_native_task_provider_delegates_and_fails_closed():
    task_service = MagicMock()
    task_service.list_tasks = AsyncMock(
        return_value=[
            {
                "id": "task-1",
                "name": "Morning Research",
                "description": "Gather latest news",
                "status": "ready",
                "primaryAgent": "research",
                "taskType": "research",
                "acceptanceCriteria": "",
                "verificationContract": {
                    "version": "structured-output.v1", "schema": {"type": "object"},
                },
            }
        ]
    )
    task_service.get_task = AsyncMock(
        return_value={
            "id": "task-1",
            "name": "Morning Research",
            "description": "Gather latest news",
            "status": "ready",
        }
    )
    task_service.create_task = AsyncMock(
        return_value={
            "id": "task-2",
            "name": "Synthesize",
            "description": "Write brief",
            "status": "ready",
        }
    )
    task_service.delete_task = AsyncMock(return_value=None)

    gateway = AutomationGateway(native_tasks=KarenNativeTaskProvider(task_service))
    conn = gateway.connection_for(
        tenant_id="tenant-1",
        provider_id="karen-tasks",
        kind=AutomationProviderKind.TASK_MANAGEMENT,
    )
    provider = gateway.native_task_provider()
    caps = provider.capabilities()
    assert caps.supports_create is True
    assert caps.supports_read is True
    assert caps.supports_update is False
    assert caps.supports_search is True

    user = _user()
    listed = await provider.list_tasks(connection=conn, user=user)
    assert len(listed) == 1
    assert listed[0].task_id == "task-1"
    assert listed[0].provider_id == "karen-tasks"
    assert listed[0].metadata["has_verification_contract"] is True

    found = await provider.search_tasks(connection=conn, query="news", user=user)
    assert [t.task_id for t in found] == ["task-1"]
    assert await provider.search_tasks(connection=conn, query="nomatch", user=user) == ()

    created = await provider.create_task(
        connection=conn, payload={"name": "Synthesize"}, user=user
    )
    assert created.task_id == "task-2"

    with pytest.raises(AutomationUnsupportedOperationError):
        await provider.update_task(
            connection=conn, task_id="task-1", payload={}, user=user
        )

    with pytest.raises(PermissionError):
        await provider.list_tasks(connection=conn, user=None)


@pytest.mark.asyncio
async def test_native_workflow_provider_projects_bindings_and_receipts():
    task_service = MagicMock()
    task_service.list_tasks = AsyncMock(
        return_value=[
            {
                "id": "t-research",
                "name": "Research",
                "description": "Collect sources",
                "acceptanceCriteria": "",
                "verificationContract": {
                    "version": "structured-output.v1",
                    "schema": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]},
                },
            },
            {
                "id": "t-review",
                "name": "Sensitive Action",
                "description": "Needs approval",
                "acceptanceCriteria": "Review the result before accepting it.",
                "verificationContract": {},
            },
        ]
    )

    job_service = MagicMock()
    job_service.list_jobs = AsyncMock(
        return_value=[
            {
                "id": "job-1",
                "name": "Jamaica Briefing",
                "description": "Two-step briefing",
                "steps": [
                    {"task_definition_id": "t-research", "task_name": "Research"},
                    {
                        "task_definition_id": "t-synth",
                        "task_name": "Synthesize",
                        "inputs": [
                            {
                                "name": "research_answer",
                                "source_step": 0,
                                "field": "answer",
                                "type": "string",
                                "required": True,
                            }
                        ],
                    },
                ],
            }
        ]
    )
    req_id = str(uuid.uuid4())
    job_service.execute_job = AsyncMock(
        return_value={
            "execution_request_id": req_id,
            "status": "completed",
            "results": [
                {
                    "status": "completed",
                    "accepted": True,
                    "degraded": False,
                    "actual_provider": "ollama",
                    "actual_model": "qwen2.5-coder:1.5b",
                    "response": "Briefing ready.",
                    "input_bindings": [
                        {
                            "name": "research_answer",
                            "source_step": 0,
                            "field": "answer",
                            "type": "string",
                            "sha256": "b" * 64,
                            "bytes": 128,
                            "required": True,
                        }
                    ],
                }
            ],
        }
    )

    provider = KarenNativeWorkflowProvider(job_service=job_service, task_service=task_service)
    gateway = AutomationGateway(native_workflows=provider)
    conn = gateway.connection_for(
        tenant_id="tenant-1",
        provider_id="karen-jobs",
        kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
    )
    user = _user()

    caps = provider.capabilities()
    assert caps.supports_typed_bindings is True
    assert caps.supports_edit is True
    assert caps.supports_human_approval is False

    descriptors = await provider.discover_capabilities(connection=conn, user=user)
    assert [d.capability_id for d in descriptors] == [
        "karen.task.t-research",
        "karen.task.t-review",
        "karen.capability.search.intelligent",
    ]
    assert descriptors[0].supported is True
    assert descriptors[0].output_schema == task_service.list_tasks.return_value[0]["verificationContract"]["schema"]
    assert descriptors[1].requires_approval is True
    assert descriptors[1].supported is False
    assert descriptors[2].requires_approval is False
    assert "query" in descriptors[2].input_schema.get("properties", {})

    workflows = await provider.list_workflows(connection=conn, user=user)
    assert len(workflows) == 1
    wf = workflows[0]
    assert wf.read_only is False
    assert wf.nodes[1].inputs[0].source_node_id == "step-0"
    assert wf.edges[0].source_node_id == "step-0"
    assert wf.edges[0].target_node_id == "step-1"

    receipt = await provider.execute_workflow(
        connection=conn, workflow_id="job-1", execution_request_id=req_id, user=user
    )
    assert receipt.accepted is True
    assert receipt.actual_provider == "ollama"
    assert receipt.binding_receipts[0].sha256 == "b" * 64

    job_service.update_job = AsyncMock(
        return_value={
            "id": "job-1",
            "name": "Jamaica Briefing v2",
            "description": "Two-step briefing",
            "steps": [
                {"task_definition_id": "t-research", "task_name": "Research"},
            ],
        }
    )
    updated_wf = await provider.update_workflow(
        connection=conn,
        workflow_id="job-1",
        definition=wf,
        user=user,
        expected_revision="rev-1",
    )
    assert updated_wf.name == "Jamaica Briefing v2"
    with pytest.raises(AutomationUnsupportedOperationError):
        await provider.cancel_execution(connection=conn, run_id="run-1")


def test_capability_discovery_uses_persisted_task_contract_and_scope():
    from ai_karen_engine.persistence.repositories.automation_repository import _task_row
    from ai_karen_engine.services.job_service import JobService

    schema = {"type": "object", "properties": {"ready": {"type": "boolean"}}}
    contract = {"version": "structured-output.v1", "schema": schema}
    def row(task_id, criteria="", verification=None):
        return _task_row({
            "task_id": task_id, "name": task_id, "description": "Test task",
            "acceptance_criteria": criteria, "verification_contract": verification or {},
            "primary_agent": "researcher", "primary_agent_instructions": "",
            "task_type": "research", "status": "Pending",
            "created_at": None, "updated_at": None,
            "created_by": "user-1", "tenant_id": "tenant-1",
        })

    tasks = [
        row("plain", "  "),
        row("structured", verification=contract),
        row("review", "Human acceptance required", contract),
        row("invalid", verification={"version": "unexpected", "schema": schema}),
    ]
    task_service = MagicMock()
    task_service.list_tasks = AsyncMock(return_value=tasks)
    provider = KarenNativeWorkflowProvider(job_service=MagicMock(), task_service=task_service)
    native_tasks = KarenNativeTaskProvider(task_service)
    gateway = AutomationGateway(native_workflows=provider, native_tasks=native_tasks)
    app = FastAPI()
    app.include_router(providers_router, prefix="/api")
    app.dependency_overrides[get_automation_gateway] = lambda: gateway
    user = _user()
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    response = client.get("/api/automation/providers/capabilities")
    assert response.status_code == 200
    assert response.json()["provider_id"] == "karen-jobs"
    descriptors = response.json()["capabilities"]
    task_descriptors = [d for d in descriptors if d["capability_id"].startswith("karen.task.")]
    capability_descriptors = [d for d in descriptors if d["capability_id"].startswith("karen.capability.")]
    assert [(d["supported"], d["requires_approval"], d["output_schema"]) for d in task_descriptors] == [
        (True, False, {}),
        (True, False, schema),
        (False, True, {}),
        (False, False, {}),
    ]
    assert [d["capability_id"] for d in capability_descriptors] == [
        "karen.capability.search.intelligent",
    ]
    task_service.list_tasks.assert_awaited_once_with(user=user)
    assert JobService._validate_unattended_step(tasks[1], 0) == contract
    task_conn = gateway.connection_for(
        tenant_id="tenant-1", provider_id="karen-tasks", kind=AutomationProviderKind.TASK_MANAGEMENT,
    )
    normalized = asyncio.run(native_tasks.list_tasks(connection=task_conn, user=user))
    assert [(t.metadata["requires_human_review"], t.metadata["has_verification_contract"]) for t in normalized] == [
        (False, False), (False, True), (True, True), (False, False),
    ]
    foreign = gateway.connection_for(
        tenant_id="tenant-2", provider_id="karen-jobs", kind=AutomationProviderKind.WORKFLOW_AUTOMATION,
    )
    task_service.list_tasks.reset_mock()
    with pytest.raises(PermissionError, match="Tenant mismatch"):
        asyncio.run(provider.discover_capabilities(connection=foreign, user=user))
    task_service.list_tasks.assert_not_awaited()


def test_gateway_selection_rejects_unqualified_providers_and_routes_enforce_rbac():
    gateway = AutomationGateway()
    providers = gateway.list_providers(
        catalog_extensions=[
            {
                "display_name": "n8n",
                "capabilities": {
                    "workflow_provider": {
                        "provider_id": "n8n-workflows",
                        "deployment": "remote",
                        "status": "declaration_only",
                    }
                },
            }
        ]
    )
    assert [p.provider_id for p in providers] == [
        "karen-tasks",
        "karen-jobs",
        "n8n-workflows",
    ]
    assert providers[2].enabled is False

    with pytest.raises(ValueError, match="not active or enabled"):
        gateway.update_selection(
            tenant_id="tenant-1",
            workflow_provider_id="n8n-workflows",
        )

    app = FastAPI()
    app.include_router(providers_router, prefix="/api")
    test_gateway = AutomationGateway()
    app.dependency_overrides[get_automation_gateway] = lambda: test_gateway

    app.dependency_overrides[get_current_user] = lambda: _user(role="user")
    client = TestClient(app)

    resp = client.get("/api/automation/providers")
    assert resp.status_code == 200
    body = resp.json()
    assert body["selection"]["task_provider_id"] == "karen-tasks"
    assert body["selection"]["workflow_provider_id"] == "karen-jobs"
    assert body["selection"]["revision"] == 0

    forbidden = client.put(
        "/api/automation/providers/selection",
        json={"workflow_provider_id": "karen-jobs"},
    )
    assert forbidden.status_code == 403

    app.dependency_overrides[get_current_user] = lambda: _user(role="admin")
    allowed = client.put(
        "/api/automation/providers/selection",
        json={"workflow_provider_id": "karen-jobs", "expected_revision": 0},
    )
    assert allowed.status_code == 200
    assert allowed.json()["selection"]["revision"] == 1
    assert allowed.json()["migrated_existing_records"] is False

    stale_cas = client.put(
        "/api/automation/providers/selection",
        json={"workflow_provider_id": "karen-jobs", "expected_revision": 0},
    )
    assert stale_cas.status_code == 409


@pytest.mark.asyncio
async def test_gateway_eligibility_replaceable_native_and_resource_ownership():
    class _CustomWorkflowAdapter:
        def capabilities(self) -> WorkflowCapabilitySet:
            return WorkflowCapabilitySet(supports_read=True)

        async def discover_capabilities(self, *, connection, user=None):
            return ()

        async def list_workflows(self, *, connection, user=None):
            return ()

    # Native providers can be disabled/replaced
    disabled_native = AutomationGateway(
        native_tasks_enabled=False, native_workflows_enabled=False
    )
    with pytest.raises(ValueError, match="native_provider_disabled"):
        disabled_native.update_selection(
            tenant_id="tenant-1",
            task_provider_id="karen-tasks",
            workflow_provider_id="karen-jobs",
        )

    # Full eligibility requires enabled + active/ready + positive health + registered adapter
    gateway = AutomationGateway()
    custom_adapter = _CustomWorkflowAdapter()
    gateway.register_workflow_adapter("custom-wf", custom_adapter)

    unhealthy_catalog = [
        {
            "id": "ext-custom",
            "installation_id": "inst-99",
            "display_name": "Custom WF",
            "enabled": True,
            "health_ok": False,
            "capabilities": {
                "workflow_provider": {
                    "provider_id": "custom-wf",
                    "status": "active",
                }
            },
        }
    ]
    providers = gateway.list_providers(catalog_extensions=unhealthy_catalog)
    custom_entry = next(p for p in providers if p.provider_id == "custom-wf")
    assert custom_entry.eligible is False
    assert custom_entry.eligibility_reason == "extension_unhealthy"

    with pytest.raises(ValueError, match="extension_unhealthy"):
        gateway.update_selection(
            tenant_id="tenant-1",
            workflow_provider_id="custom-wf",
            catalog_extensions=unhealthy_catalog,
        )

    # Record ownership under karen-jobs, then switch workspace default to custom-wf
    ownership = await gateway.record_resource_ownership_async(
        tenant_id="tenant-1",
        resource_kind="workflow",
        resource_id="wf-original",
        provider_id="karen-jobs",
    )
    assert ownership.provider_id == "karen-jobs"

    healthy_catalog = [
        {
            **unhealthy_catalog[0],
            "health_ok": True,
        }
    ]
    updated = gateway.update_selection(
        tenant_id="tenant-1",
        workflow_provider_id="custom-wf",
        catalog_extensions=healthy_catalog,
    )
    assert updated.workflow_provider_id == "custom-wf"
    assert updated.revision == 1

    # Existing resource still resolves via its original provider -> installation -> connection -> resource_id
    adapter, conn, rid = await gateway.resolve_workflow_for_resource_async(
        tenant_id="tenant-1",
        resource_id="wf-original",
        catalog_extensions=healthy_catalog,
    )
    assert rid == "wf-original"
    assert conn.provider_id == "karen-jobs"
    assert conn.installation_id == "builtin:karen-jobs"
    assert adapter is gateway.native_workflow_provider()


    # The current default must never be treated as evidence of ownership.
    with pytest.raises(ValueError, match="resource_ownership_unresolved"):
        await gateway.resolve_workflow_for_resource_async(
            tenant_id="tenant-1", resource_id="not-owned",
            catalog_extensions=healthy_catalog,
        )
    with pytest.raises(ValueError, match="resource_ownership_unresolved"):
        await gateway.resolve_workflow_for_resource_async(
            tenant_id="tenant-2", resource_id="wf-original",
            catalog_extensions=healthy_catalog,
        )
    with pytest.raises(ValueError, match="resource_ownership_conflict"):
        await gateway.record_resource_ownership_async(
            tenant_id="tenant-1", resource_kind="workflow", resource_id="wf-original",
            provider_id="custom-wf", catalog_extensions=healthy_catalog,
        )

    await gateway.record_resource_ownership_async(
        tenant_id="tenant-1", resource_kind="workflow", resource_id="wf-external",
        provider_id="custom-wf", catalog_extensions=healthy_catalog,
    )
    with pytest.raises(ValueError, match="resource_owner_provider_unavailable"):
        await gateway.resolve_workflow_for_resource_async(
            tenant_id="tenant-1", resource_id="wf-external",
            catalog_extensions=unhealthy_catalog,
        )
    replaced_catalog = [{**healthy_catalog[0], "installation_id": "inst-replaced"}]
    with pytest.raises(ValueError, match="resource_owner_connection_mismatch"):
        await gateway.resolve_workflow_for_resource_async(
            tenant_id="tenant-1", resource_id="wf-external",
            catalog_extensions=replaced_catalog,
        )


@pytest.mark.asyncio
async def test_partial_durable_selection_updates_are_bound_to_shared_read_revision():
    """Two gateways see revision 4, then compete using different partial updates."""
    class RevisionRepository:
        def __init__(self):
            self.state = AutomationProviderSelection(tenant_id="tenant-1", revision=4)
            self.readers = 0
            self.both_read = asyncio.Event()
            self.write_lock = asyncio.Lock()

        async def get_selection(self, tenant_id):
            snapshot = self.state
            self.readers += 1
            if self.readers == 2:
                self.both_read.set()
            await self.both_read.wait()
            return snapshot

        async def update_selection(self, *, expected_revision, **kw):
            async with self.write_lock:
                # Model the repository CAS contract (not a live PostgreSQL test).
                if expected_revision != self.state.revision:
                    raise AutomationProviderSelectionConflictError("stale revision")
                self.state = self.state.model_copy(update={
                    "task_provider_id": kw["task_provider_id"],
                    "workflow_provider_id": kw["workflow_provider_id"],
                    "revision": self.state.revision + 1,
                })
                return self.state

    repo = RevisionRepository()
    a = AutomationGateway(selection_repository=repo)
    b = AutomationGateway(selection_repository=repo)
    catalog = [{
        "id": "test-inst", "enabled": True, "health_ok": True,
        "capabilities": {
            "task_provider": {"provider_id": "custom-task", "status": "active"},
            "workflow_provider": {"provider_id": "custom-wf", "status": "active"},
        },
    }]
    for gateway in (a, b):
        task_adapter = MagicMock()
        task_adapter.capabilities.return_value = TaskCapabilitySet(supports_read=True)
        workflow_adapter = MagicMock()
        workflow_adapter.capabilities.return_value = WorkflowCapabilitySet(supports_read=True)
        gateway.register_task_adapter("custom-task", task_adapter)
        gateway.register_workflow_adapter("custom-wf", workflow_adapter)

    outcomes = await asyncio.wait_for(asyncio.gather(
        a.update_selection_async(tenant_id="tenant-1", actor_user_id="u1",
                                 task_provider_id="custom-task", catalog_extensions=catalog),
        b.update_selection_async(tenant_id="tenant-1", actor_user_id="u2",
                                 workflow_provider_id="custom-wf", catalog_extensions=catalog),
        return_exceptions=True,
    ), timeout=5)
    assert sum(isinstance(item, AutomationProviderSelectionConflictError) for item in outcomes) == 1
    assert sum(isinstance(item, AutomationProviderSelection) for item in outcomes) == 1
    assert repo.state.revision == 5
    # Retrying the rejected partial update uses the new snapshot and preserves the winner.
    if repo.state.task_provider_id == "custom-task":
        await b.update_selection_async(tenant_id="tenant-1", actor_user_id="u2",
                                       workflow_provider_id="custom-wf", catalog_extensions=catalog)
    else:
        await a.update_selection_async(tenant_id="tenant-1", actor_user_id="u1",
                                       task_provider_id="custom-task", catalog_extensions=catalog)
    assert repo.state.revision == 6
    assert repo.state.task_provider_id == "custom-task"
    assert repo.state.workflow_provider_id == "custom-wf"
    with pytest.raises(RuntimeError, match="durable_selection_requires_async_access"):
        a.get_selection("tenant-1")


@pytest.mark.parametrize("field", ["verified", "f" * 65, "f" * 128])
def test_native_workflow_provider_mixed_round_trip(field):
    from ai_karen_engine.extensions.automation.native_providers import (
        _job_to_normalized,
        _native_payload,
    )

    provider = "karen-jobs"
    tasks = [
        {
            "step_kind": "capability",
            "provider_id": provider,
            "capability_id": "karen.capability.search.intelligent",
            "config": {"query": "Jamaica news", "max_urls": 3},
        },
        {
            "task_id": "briefing",
            "instructions": "Summarize",
            "inputs": [{
                "name": "ResearchAnswer",
                "source": {"step": 0, "field": "structured", "path": "provider"},
                "type": "string",
                "required": False,
            }],
        },
        {
            "task_id": "publish",
            "instructions": "Prepare draft",
            "when": {"source_step": 1, "field": field, "equals": False},
            "else_task_id": "review",
        },
    ]
    payload = {"name": "News", "description": "Briefing", "tasks": tasks, "trigger": "Manual Run"}
    from ai_karen_engine.persistence.repositories.automation_repository import compute_job_revision

    job = {"id": "job-1", "revision": compute_job_revision(payload), **payload}
    definition = _job_to_normalized(job, provider_id=provider)
    assert definition.revision == job["revision"]
    assert definition.edges[-1].condition_field == field
    assert definition.nodes[1].inputs[0].name == "ResearchAnswer"
    assert len(definition.nodes) == 3
    assert _native_payload(definition, provider) == payload
    with pytest.raises(ValueError):
        _native_payload(definition, "other-provider")
    with pytest.raises(ValueError):
        _native_payload(definition.model_copy(update={"edges": definition.edges[:1]}), provider)
    with pytest.raises(ValueError):
        _native_payload(definition.model_copy(update={"edges": ()}), provider)
    for invalid in [None, [None], [{}], [{"source": None}], [{"source": {"step": 0}}]]:
        broken = {**tasks[1], "inputs": invalid}
        with pytest.raises(ValueError):
            _job_to_normalized({**job, "tasks": [tasks[0], broken]}, provider_id=provider)


@pytest.mark.parametrize("fields", [{}, {"capability_id": None}, {"capability_id": " "}, {"capability_id": 5}])
def test_native_workflow_provider_invalid_persisted_capability_identity(fields):
    from ai_karen_engine.extensions.automation.native_providers import _job_to_normalized

    job = {"id": "job-1", "tasks": [{"step_kind": "capability", **fields}]}
    with pytest.raises(ValueError, match="Invalid persisted capability identifier"):
        _job_to_normalized(job, provider_id="karen-jobs")


@pytest.mark.asyncio
async def test_native_workflow_provider_invalid_listing_returns_safe_error():
    from fastapi import HTTPException
    from ai_karen_engine.api_routes.automation.providers import list_normalized_workflows

    gateway = MagicMock()
    gateway.get_selection_async = AsyncMock(return_value=AutomationProviderSelection(tenant_id="tenant-1"))
    gateway.connection_for.return_value.enabled = True
    adapter = gateway.resolve_workflow_adapter.return_value
    adapter.list_workflows = AsyncMock(side_effect=ValueError("private workflow content"))
    with pytest.raises(HTTPException) as error:
        await list_normalized_workflows(user=MagicMock(tenant_id="tenant-1"), gateway=gateway)
    assert error.value.status_code == 503
    assert error.value.detail == "workflow_listing_unavailable"
