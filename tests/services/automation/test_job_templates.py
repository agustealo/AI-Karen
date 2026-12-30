"""Portable job template contract: export allowlist, import gates, round trip.

Mirrors the fake-repository convention of test_job_execution.py. The
invariants under test: an exported template is constructed from an
allowlist and never carries workspace identity or execution state; an
imported template is validated (version, closed schema, secret-shaped
keys) and then created through the canonical ``create_job`` gates
unchanged; import never schedules or executes anything.
"""
from __future__ import annotations

import json
import uuid

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services import job_service
from ai_karen_engine.services.automation import job_templates
from ai_karen_engine.services.automation.job_templates import (
    TEMPLATE_API_VERSION,
    TEMPLATE_V1_API_VERSION,
    TEMPLATE_KIND,
    JobTemplateExportUnavailable,
    JobTemplateInvalid,
    JobTemplateReferenceUnresolved,
    JobTemplateUnsupportedVersion,
    JobTemplateUnsafeContent,
)


_CONDITION_CONTRACT = {
    "version": "structured-output.v1",
    "schema": {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"], "additionalProperties": False},
}


class Repository:
    """Owner-scoped automation repository fake (job + task lookup only)."""

    def __init__(self):
        self.jobs = {}
        self.task_definitions = {
            "task-research": {
                "id": "task-research", "name": "Research Jamaica news",
                "description": "Search and verify sources", "primaryAgent": "researcher",
                "primaryAgentInstructions": "", "taskType": "saved_task", "subAgents": [],
                "verificationContract": _CONDITION_CONTRACT,
            },
            "task-write": {
                "id": "task-write", "name": "Write the briefing",
                "description": "Write the report", "primaryAgent": "writer",
                "primaryAgentInstructions": "", "taskType": "saved_task", "subAgents": [],
            },
            "task-hold": {
                "id": "task-hold", "name": "Request revisions",
                "description": "Ask for corrections", "primaryAgent": "reviewer",
                "primaryAgentInstructions": "", "taskType": "saved_task", "subAgents": [],
            },
        }
        self.created_job = None

    async def get_job(self, job_id, tenant_id, *, created_by):
        return self.jobs.get(job_id)

    async def get_task(self, task_id, tenant_id, *, created_by):
        return self.task_definitions.get(task_id)

    async def create_job(self, *, tenant_id, created_by, record):
        self.created_job = record
        return {
            **record,
            "status": "Pending",
            "last_results": [],
            "last_run": None,
            "last_error": None,
            "created_at": None,
            "updated_at": None,
            "created_by": created_by,
            "tenant_id": tenant_id,
        }


@pytest.fixture
def workspace(monkeypatch):
    repo = Repository()
    monkeypatch.setattr(job_service.JobService, "_assert_legacy_cutover", staticmethod(lambda: None))
    service = job_service.JobService(repository=repo)
    user = UserData(user_id=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), roles=["user"])
    return service, repo, user


def _stored_job():
    return {
        "id": "job-a",
        "name": "Morning briefing",
        "description": "Daily Jamaica briefing",
        "trigger": "Manual Run",
        "status": "Pending",
        "tenant_id": "tenant-sensitive",
        "created_by": "user-sensitive",
        "last_results": [{"step": "Research Jamaica news", "response": "evidence"}],
        "last_error": None,
        "revision": "a" * 64,
        "tasks": [
            {"task_id": "task-research", "instructions": "Focus on Kingston"},
            {
                "task_id": "task-write",
                "instructions": "",
                "when": {"source_step": 0, "field": "ready", "equals": True},
                "else_task_id": "task-hold",
            },
        ],
    }


def _template_document():
    return {
        "kind": TEMPLATE_KIND,
        "apiVersion": TEMPLATE_V1_API_VERSION,
        "name": "Morning briefing",
        "description": "Daily Jamaica briefing",
        "trigger": "Manual Run",
        "steps": [
            {"task": "Research Jamaica news", "instructions": "Focus on Kingston"},
            {
                "task": "Write the briefing",
                "when": {"source_step": 0, "field": "ready", "equals": True},
                "else_task": "Request revisions",
            },
        ],
    }


_FULL_TASK_MAP = {
    "Research Jamaica news": "task-research",
    "Write the briefing": "task-write",
    "Request revisions": "task-hold",
}


@pytest.mark.asyncio
async def test_export_builds_allowlisted_portable_document(workspace):
    service, repo, user = workspace
    repo.jobs["job-a"] = _stored_job()

    document = await service.export_job_template("job-a", user_context=user)

    assert document["kind"] == TEMPLATE_KIND
    assert document["apiVersion"] == TEMPLATE_V1_API_VERSION
    assert document["name"] == "Morning briefing"
    assert document["description"] == "Daily Jamaica briefing"
    assert document["trigger"] == "Manual Run"
    assert document["steps"] == [
        {"task": "Research Jamaica news", "instructions": "Focus on Kingston"},
        {
            "task": "Write the briefing",
            "when": {"source_step": 0, "field": "ready", "equals": True},
            "else_task": "Request revisions",
        },
    ]
    assert document["source"] == {"product": "AI-Karen"}
    assert document["exported_at"]
    # Identity, tenancy and execution state never travel.
    serialized = json.dumps(document)
    for leaked in (
        "job-a", "task-research", "task-write", "task-hold",
        "tenant-sensitive", "user-sensitive", "Pending", "last_results",
        "evidence", '"revision":', "a" * 64,
    ):
        assert leaked not in serialized
    assert set(document) == {
        "kind", "apiVersion", "name", "description", "trigger",
        "steps", "exported_at", "source",
    }


_BINDINGS = [
    {"name": "evidence", "type": "string", "source": {"step": 0, "field": "answer"}, "required": True},
    {"name": "citations", "type": "array", "source": {"step": 0, "field": "citations"}, "required": False},
    {"name": "ready", "type": "boolean", "source": {"step": 0, "field": "structured", "path": "ready"}, "required": True},
]


@pytest.mark.asyncio
async def test_v2_bound_export_import_round_trip_remaps_owned_tasks(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    job = _stored_job()
    job["tasks"][1]["inputs"] = _BINDINGS
    job["last_results"][0]["input_bindings"] = [{"name": "evidence", "sha256": "private-run-hash"}]
    repo.jobs["job-bound"] = job

    document = await service.export_job_template("job-bound", user_context=user)
    assert document["apiVersion"] == TEMPLATE_API_VERSION
    assert document["steps"][1]["inputs"] == _BINDINGS
    assert document["steps"][1]["when"] == job["tasks"][1]["when"]
    serialized = json.dumps(document)
    for private in ("private-run-hash", "task-research", "task-write", "task-hold", "tenant-sensitive", "last_results"):
        assert private not in serialized

    destination_map = {}
    for reference, task_id in _FULL_TASK_MAP.items():
        destination_id = f"local-{task_id}"
        repo.task_definitions[destination_id] = {**repo.task_definitions[task_id], "id": destination_id}
        destination_map[reference] = destination_id
    result = await service.import_job_template(document, task_map=destination_map, user_context=user)
    assert result["status"] == "Pending"
    assert repo.created_job["trigger"] == "Manual Run"
    first, second = repo.created_job["tasks"]
    assert first["task_id"] == "local-task-research"
    assert second["task_id"] == "local-task-write"
    assert second["else_task_id"] == "local-task-hold"
    assert second["inputs"] == _BINDINGS
    assert second["when"] == job["tasks"][1]["when"]
    assert result["last_results"] == []


@pytest.mark.asyncio
async def test_v2_import_revalidates_mapped_task_output_schema(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    doc = _template_document()
    doc["apiVersion"] = TEMPLATE_API_VERSION
    # Keep the condition gate satisfied while making the binding incompatible.
    doc["steps"][1]["inputs"] = [
        {"name": "missing", "type": "string", "source": {"step": 0, "field": "structured", "path": "missing"}},
    ]
    with pytest.raises(ValueError, match="not declared by the source contract"):
        await service.import_job_template(doc, task_map=_FULL_TASK_MAP, user_context=user)
    assert repo.created_job is None


@pytest.mark.asyncio
@pytest.mark.parametrize("source_step", [1, 2, 99])
async def test_v2_import_rejects_self_or_forward_bindings_before_create(workspace, monkeypatch, source_step):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    doc = _template_document()
    doc["apiVersion"] = TEMPLATE_API_VERSION
    doc["steps"][1]["inputs"] = [
        {"name": "evidence", "type": "string", "source": {"step": source_step, "field": "answer"}},
    ]
    with pytest.raises(ValueError, match="earlier step"):
        await service.import_job_template(doc, task_map=_FULL_TASK_MAP, user_context=user)
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_v2_import_rejects_conditional_source_before_create(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    doc = _template_document()
    doc["apiVersion"] = TEMPLATE_API_VERSION
    doc["steps"].append({
        "task": "Write the briefing",
        "inputs": [{"name": "evidence", "type": "string", "source": {"step": 1, "field": "answer"}}],
    })
    with pytest.raises(ValueError, match="cannot bind from a conditional step"):
        await service.import_job_template(doc, task_map=_FULL_TASK_MAP, user_context=user)
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_v2_import_cannot_bypass_ownership_or_review_gate(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    doc = _template_document()
    doc["apiVersion"] = TEMPLATE_API_VERSION
    doc["steps"][1]["inputs"] = _BINDINGS
    with pytest.raises(ValueError, match="task is not found or unavailable"):
        await service.import_job_template(doc, task_map={**_FULL_TASK_MAP, "Research Jamaica news": "foreign-task"}, user_context=user)
    repo.task_definitions["task-research"]["acceptanceCriteria"] = "Human review required"
    with pytest.raises(job_service.JobReviewRequired):
        await service.import_job_template(doc, task_map=_FULL_TASK_MAP, user_context=user)
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_export_fails_closed_on_unresolved_task_reference(workspace):
    service, repo, user = workspace
    stored = _stored_job()
    stored["tasks"][1]["else_task_id"] = "task-missing"
    repo.jobs["job-a"] = stored

    with pytest.raises(JobTemplateExportUnavailable, match="alternate task is unavailable"):
        await service.export_job_template("job-a", user_context=user)


@pytest.mark.asyncio
async def test_export_fails_closed_on_condition_without_alternate(workspace):
    service, repo, user = workspace
    stored = _stored_job()
    del stored["tasks"][1]["else_task_id"]
    repo.jobs["job-a"] = stored

    with pytest.raises(JobTemplateExportUnavailable, match="no alternate task to export"):
        await service.export_job_template("job-a", user_context=user)


@pytest.mark.asyncio
async def test_export_requires_steps_and_ownership(workspace):
    service, repo, user = workspace
    repo.jobs["empty"] = {"id": "empty", "name": "Empty", "description": "No steps", "tasks": []}
    with pytest.raises(JobTemplateExportUnavailable, match="no steps to export"):
        await service.export_job_template("empty", user_context=user)
    with pytest.raises(job_service.JobNotFoundError):
        await service.export_job_template("foreign", user_context=user)


@pytest.mark.asyncio
async def test_import_renders_template_through_canonical_create_job(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)

    record = await service.import_job_template(
        _template_document(),
        task_map=dict(_FULL_TASK_MAP),
        name="Kingston briefing",
        description="Imported from a shared template",
        user_context=user,
    )

    assert repo.created_job["name"] == "Kingston briefing"
    assert repo.created_job["description"] == "Imported from a shared template"
    assert repo.created_job["trigger"] == "Manual Run"
    assert repo.created_job["tasks"] == [
        {"task_id": "task-research", "instructions": "Focus on Kingston"},
        {
            "task_id": "task-write",
            "instructions": "",
            "when": {"source_step": 0, "field": "ready", "equals": True},
            "else_task_id": "task-hold",
        },
    ]
    assert record["status"] == "Pending"


@pytest.mark.asyncio
async def test_import_never_inherits_scheduling_trigger(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    document = _template_document()
    document["trigger"] = "0 * * * *"

    await service.import_job_template(
        document, task_map=dict(_FULL_TASK_MAP), user_context=user,
    )

    assert repo.created_job["trigger"] == "Manual Run"


@pytest.mark.asyncio
async def test_import_fails_before_creation_on_unmapped_reference(workspace):
    service, repo, user = workspace

    with pytest.raises(JobTemplateReferenceUnresolved, match="no saved task mapping"):
        await service.import_job_template(
            _template_document(),
            task_map={"Research Jamaica news": "task-research"},
            user_context=user,
        )
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_import_rejects_unsupported_version_and_foreign_documents(workspace):
    service, repo, user = workspace

    future = _template_document()
    future["apiVersion"] = TEMPLATE_API_VERSION + 1
    with pytest.raises(JobTemplateUnsupportedVersion):
        await service.import_job_template(future, task_map=dict(_FULL_TASK_MAP), user_context=user)

    foreign = _template_document()
    foreign["kind"] = "n8n.workflow"
    with pytest.raises(JobTemplateInvalid):
        await service.import_job_template(foreign, task_map=dict(_FULL_TASK_MAP), user_context=user)

    not_object = ["not", "a", "document"]
    with pytest.raises(JobTemplateInvalid):
        await service.import_job_template(not_object, task_map=dict(_FULL_TASK_MAP), user_context=user)
    assert repo.created_job is None


def test_parse_rejects_unknown_fields():
    with_extra_step = _template_document()
    with_extra_step["steps"][0]["agent"] = "client-forged-agent"
    with pytest.raises(JobTemplateInvalid):
        job_templates.parse_job_template_document(with_extra_step)

    with_extra_top = _template_document()
    with_extra_top["tenant_id"] = "leak"
    with pytest.raises(JobTemplateInvalid):
        job_templates.parse_job_template_document(with_extra_top)


def test_parse_rejects_secret_shaped_structural_keys():
    unsafe = _template_document()
    unsafe["steps"][0]["api_key"] = "value"
    with pytest.raises(JobTemplateUnsafeContent, match="forbidden structural key"):
        job_templates.parse_job_template_document(unsafe)

    nested = {"kind": TEMPLATE_KIND, "apiVersion": 1, "name": "x", "description": "y",
              "steps": [{"task": "x", "credentials": {"token": "z"}}]}
    with pytest.raises(JobTemplateUnsafeContent):
        job_templates.scan_document_for_secret_shaped_keys(nested)


def test_parse_rejects_condition_without_alternate():
    unpaired = _template_document()
    del unpaired["steps"][1]["else_task"]
    with pytest.raises(JobTemplateInvalid):
        job_templates.parse_job_template_document(unpaired)


@pytest.mark.asyncio
async def test_import_preserves_review_gate(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    repo.task_definitions["task-research"]["acceptanceCriteria"] = "Human review required"

    with pytest.raises(job_service.JobReviewRequired):
        await service.import_job_template(
            _template_document(), task_map=dict(_FULL_TASK_MAP), user_context=user,
        )
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_import_preserves_condition_contract_gate(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    document = _template_document()
    document["steps"][1]["when"]["field"] = "not_declared"

    with pytest.raises(ValueError, match="declared, required boolean"):
        await service.import_job_template(
            document, task_map=dict(_FULL_TASK_MAP), user_context=user,
        )
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_import_preserves_runtime_qualification_gate(workspace):
    service, repo, user = workspace

    with pytest.raises(job_service.JobConditionsNotQualified):
        await service.import_job_template(
            _template_document(), task_map=dict(_FULL_TASK_MAP), user_context=user,
        )
    assert repo.created_job is None


@pytest.mark.asyncio
async def test_round_trip_export_then_import_restores_definition(workspace, monkeypatch):
    service, repo, user = workspace
    monkeypatch.setattr(job_service, "task_structured_output_qualified", lambda: True)
    repo.jobs["job-a"] = _stored_job()

    document = await service.export_job_template("job-a", user_context=user)
    record = await service.import_job_template(
        document, task_map=dict(_FULL_TASK_MAP), user_context=user,
    )

    assert repo.created_job["name"] == "Morning briefing"
    assert repo.created_job["description"] == "Daily Jamaica briefing"
    assert repo.created_job["tasks"] == repo.jobs["job-a"]["tasks"]
    assert record["status"] == "Pending"
