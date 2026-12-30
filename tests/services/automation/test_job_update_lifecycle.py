"""KAS-UX-02: Revision-protected in-place job editing & schedule continuity."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.automation.jobs import router as jobs_router
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.extensions.automation.native_providers import KarenNativeWorkflowProvider
from ai_karen_engine.persistence.repositories.automation_repository import (
    JobRevisionConflictError,
    compute_job_revision,
)
from ai_karen_engine.services.job_service import JobNotFoundError, JobService, get_job_service


def _user() -> UserData:
    return UserData(
        user_id="11111111-1111-1111-1111-111111111111",
        username="klocal",
        email="klocal@example.invalid",
        roles=["admin", "user"],
        tenant_id="22222222-2222-2222-2222-222222222222",
        is_active=True,
        is_verified=True,
    )


def test_compute_job_revision_is_deterministic_and_sensitive_to_edits():
    base = {
        "updated_at": datetime(2026, 12, 25, 1, 0, 0, tzinfo=timezone.utc),
        "name": "Briefing",
        "description": "Daily",
        "tasks": [{"task_id": "t1", "instructions": ""}],
        "trigger": "Manual Run",
    }
    rev1 = compute_job_revision(base)
    rev2 = compute_job_revision({**base, "name": "Briefing v2"})
    assert rev1 == compute_job_revision(base)
    assert rev1 != rev2


@pytest.mark.asyncio
async def test_job_service_update_job_enforces_revision_and_preserves_id():
    repo = MagicMock()
    repo.get_task = AsyncMock(
        return_value={
            "id": "t1",
            "name": "Research",
            "primaryAgent": "research",
            "requiresHumanReview": False,
        }
    )
    now = datetime(2026, 12, 25, 2, 0, 0, tzinfo=timezone.utc)
    updated_row = {
        "id": "job_abc123",
        "name": "Updated Briefing",
        "description": "Updated desc",
        "tasks": [{"task_id": "t1", "instructions": "Be concise"}],
        "trigger": "Manual Run",
        "status": "Pending",
        "created_at": now,
        "updated_at": now,
        "revision": "newrev999",
        "last_results": [],
    }
    repo.update_job = AsyncMock(return_value=updated_row)

    service = JobService(repository=repo)
    service._assert_legacy_cutover = MagicMock()
    result = await service.update_job(
        "job_abc123",
        {
            "name": "Updated Briefing",
            "description": "Updated desc",
            "tasks": [{"task_id": "t1", "instructions": "Be concise"}],
        },
        expected_revision="oldrev111",
        user_context=_user(),
    )
    assert result["id"] == "job_abc123"
    assert result["revision"] == "newrev999"
    repo.update_job.assert_awaited_once()

    provider = KarenNativeWorkflowProvider(job_service=service, task_service=MagicMock())
    assert provider.capabilities().supports_edit is True


def test_put_job_route_returns_409_on_conflict_and_404_when_missing():
    app = FastAPI()
    app.include_router(jobs_router, prefix="/api")
    app.dependency_overrides[get_current_user] = _user

    mock_service = MagicMock()
    mock_service.update_job = AsyncMock(
        side_effect=JobRevisionConflictError("Job was modified elsewhere; reload before saving")
    )
    app.dependency_overrides[get_job_service] = lambda: mock_service

    client = TestClient(app)
    conflict = client.put(
        "/api/automation/jobs/job-1",
        json={
            "name": "Updated",
            "description": "Desc",
            "tasks": [{"task_id": "t1"}],
            "expected_revision": "stale-rev",
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "job_revision_conflict"

    mock_service.update_job = AsyncMock(side_effect=JobNotFoundError("Job not found"))
    missing = client.put(
        "/api/automation/jobs/job-missing",
        json={
            "name": "Updated",
            "description": "Desc",
            "tasks": [{"task_id": "t1"}],
            "expected_revision": "rev-1",
        },
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_native_normalized_round_trip_uses_canonical_job_service(monkeypatch):
    """Real validation/hydration with a repository test double, not database proof."""
    from copy import deepcopy
    from ai_karen_engine.extensions.automation import AutomationGateway, AutomationProviderKind
    from ai_karen_engine.extensions.automation.contracts import (
        NormalizedWorkflowBinding, NormalizedWorkflowDefinition, NormalizedWorkflowNode,
    )
    from ai_karen_engine.services import job_service as job_module

    user = _user()
    schema = {"version": "structured-output.v1", "schema": {
        "type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"],
    }}
    definitions = {
        tid: {"id": tid, "name": tid, "description": "Saved task", "primaryAgent": "researcher",
              "primaryAgentInstructions": "Inherited", "verificationContract": schema if tid == "research" else {}}
        for tid in ("research", "write", "yes", "no")
    }
    rows = {}
    async def task_lookup(task_id, tenant_id, *, created_by):
        assert tenant_id == user.tenant_id and created_by == user.user_id
        return definitions.get(task_id)
    async def create(*, tenant_id, created_by, record):
        assert tenant_id == user.tenant_id and created_by == user.user_id
        row = {**deepcopy(record), "status": "Pending", "updated_at": "initial"}
        row["revision"] = compute_job_revision(row)
        rows[row["id"]] = row
        return deepcopy(row)
    async def get(job_id, tenant_id, *, created_by):
        assert tenant_id == user.tenant_id and created_by == user.user_id
        return deepcopy(rows.get(job_id))
    async def update(job_id, tenant_id, *, created_by, expected_revision, updates):
        current = await get(job_id, tenant_id, created_by=created_by)
        if current["revision"] != expected_revision:
            raise JobRevisionConflictError("Stale revision")
        row = {**current, **deepcopy(updates), "updated_at": "edited"}
        row["revision"] = compute_job_revision(row)
        rows[job_id] = row
        return deepcopy(row)
    repo = MagicMock()
    repo.get_task = AsyncMock(side_effect=task_lookup)
    repo.create_job = AsyncMock(side_effect=create)
    repo.get_job = AsyncMock(side_effect=get)
    repo.list_jobs = AsyncMock(side_effect=lambda *a, **kw: deepcopy(list(rows.values())))
    repo.update_job = AsyncMock(side_effect=update)
    monkeypatch.setattr(JobService, "_assert_legacy_cutover", staticmethod(lambda: None))
    monkeypatch.setattr(job_module, "task_structured_output_qualified", lambda: True)
    provider = KarenNativeWorkflowProvider(job_service=JobService(repository=repo), task_service=MagicMock())
    gateway = AutomationGateway(native_workflows=provider)
    conn = gateway.connection_for(tenant_id=user.tenant_id, provider_id="karen-jobs",
                                  kind=AutomationProviderKind.WORKFLOW_AUTOMATION)
    def node(node_id, task, config=None, inputs=()):
        return NormalizedWorkflowNode(node_id=node_id, capability_id=f"karen.task.{task}",
                                      title=task, provider_id="karen-jobs", config=config or {}, inputs=inputs)
    definition = NormalizedWorkflowDefinition(
        workflow_id="draft", provider_id="karen-jobs", name="Brief", description="Report",
        nodes=(
            node("source", "research"),
            node("consumer", "write", {"instructions": "Write concise"}, (
                NormalizedWorkflowBinding(name="Evidence", source_node_id="source", field="structured",
                                          path="ready", value_type="boolean", required=False),
            )),
            node("branch", "yes", {"when": {"source_node_id": "source", "field": "ready", "equals": False},
                                   "else_task_definition_id": "no"}),
        ),
    )
    created = await provider.create_workflow(connection=conn, definition=definition, user=user)
    stored = deepcopy(rows[created.workflow_id])
    assert stored["tasks"][0]["instructions"] == ""
    assert stored["tasks"][1]["inputs"][0]["source"] == {"step": 0, "field": "structured", "path": "ready"}
    assert stored["tasks"][2]["when"] == {"source_step": 0, "field": "ready", "equals": False}
    assert stored["tasks"][2]["else_task_id"] == "no"
    assert created.revision == stored["revision"]
    assert created.nodes[0].config["instructions"] == ""
    assert created.nodes[1].inputs[0].required is False
    assert len(created.edges) == 3  # two sequence edges and one decision dependency
    assert await provider.get_workflow(connection=conn, workflow_id=created.workflow_id, user=user) == created
    assert await provider.list_workflows(connection=conn, user=user) == (created,)
    # Simulate a native-written trigger and use its actual new revision.
    rows[created.workflow_id]["trigger"] = "Existing schedule"
    rows[created.workflow_id]["revision"] = compute_job_revision(rows[created.workflow_id])
    readback = await provider.get_workflow(connection=conn, workflow_id=created.workflow_id, user=user)
    edited = await provider.update_workflow(connection=conn, workflow_id=readback.workflow_id,
        definition=readback.model_copy(update={"name": "Updated brief"}), user=user)
    assert edited.revision != readback.revision
    assert rows[created.workflow_id]["tasks"] == stored["tasks"]
    assert rows[created.workflow_id]["trigger"] == "Existing schedule"
    with pytest.raises(JobRevisionConflictError):
        await provider.update_workflow(connection=conn, workflow_id=readback.workflow_id,
                                       definition=readback, user=user)
    with pytest.raises(ValueError, match="revision"):
        await provider.update_workflow(connection=conn, workflow_id=readback.workflow_id,
                                       definition=readback, expected_revision="forged", user=user)
    # A foreign task fails canonical lookup rather than getting silently remapped.
    invalid = definition.model_copy(update={"nodes": (node("foreign", "missing"),)})
    with pytest.raises(ValueError, match="not found or unavailable"):
        await provider.create_workflow(connection=conn, definition=invalid, user=user)
    assert repo.create_job.await_count == 1

    # Missing saved task hydration is non-editable, never an apparently blank workflow.
    del definitions["write"]
    incomplete = await provider.get_workflow(connection=conn, workflow_id=created.workflow_id, user=user)
    assert incomplete.read_only and len(incomplete.nodes) == 3
    with pytest.raises(ValueError, match="editable native sequence"):
        await provider.update_workflow(connection=conn, workflow_id=incomplete.workflow_id,
                                       definition=incomplete, user=user)


@pytest.mark.asyncio
async def test_native_normalized_rejects_lossy_graph_and_identity_before_write():
    from ai_karen_engine.extensions.automation import AutomationGateway, AutomationProviderKind
    from ai_karen_engine.extensions.automation.contracts import (
        NormalizedWorkflowDefinition, NormalizedWorkflowEdge, NormalizedWorkflowNode,
    )
    service = MagicMock()
    service.create_job = AsyncMock()
    provider = KarenNativeWorkflowProvider(job_service=service, task_service=MagicMock())
    user = _user()
    connection = AutomationGateway(native_workflows=provider).connection_for(
        tenant_id=user.tenant_id, provider_id="karen-jobs", kind=AutomationProviderKind.WORKFLOW_AUTOMATION)
    node = NormalizedWorkflowNode(node_id="a", capability_id="karen.task.t", title="Task", provider_id="karen-jobs")
    definition = NormalizedWorkflowDefinition(workflow_id="draft", provider_id="karen-jobs",
                                              name="Job", description="desc", nodes=(node,))
    for changes in (
        {"nodes": (node, node)},
        {"nodes": (node.model_copy(update={"capability_id": "arbitrary.tool"}),)},
        {"nodes": (node.model_copy(update={"config": {"task_definition_id": "other"}}),)},
        {"nodes": (node.model_copy(update={"position": (1.0, 2.0)}),)},
        {"nodes": (node.model_copy(update={"config": {"unsupported": True}}),)},
        {"edges": (NormalizedWorkflowEdge(edge_id="loop", source_node_id="a", target_node_id="a"),)},
    ):
        invalid = definition.model_copy(update=changes)
        assert await provider.validate_workflow(connection=connection, definition=invalid)
        with pytest.raises(ValueError):
            await provider.create_workflow(connection=connection, definition=invalid, user=user)
    service.create_job.assert_not_awaited()
