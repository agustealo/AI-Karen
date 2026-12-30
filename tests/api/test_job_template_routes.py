"""HTTP admission for portable job template export and import."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_karen_engine.api_routes.automation import jobs
from ai_karen_engine.auth.models import UserData


_TEMPLATE = {
    "kind": "karen.job-template",
    "apiVersion": 1,
    "name": "Morning briefing",
    "description": "Daily Jamaica briefing",
    "trigger": "Manual Run",
    "steps": [{"task": "Research Jamaica news"}],
    "source": {"product": "AI-Karen"},
}


@pytest.fixture
def principal():
    return UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])


def _app(principal, service):
    app = FastAPI()
    app.include_router(jobs.router)
    app.dependency_overrides[jobs.get_current_user] = lambda: principal
    app.dependency_overrides[jobs.get_job_service] = service
    return app


@pytest.mark.asyncio
async def test_export_route_returns_owner_scoped_template(principal):
    class Service:
        async def export_job_template(self, job_id, *, user_context):
            assert user_context is principal
            return dict(_TEMPLATE, exported_at="2026-12-23T00:00:00+00:00")

    app = _app(principal, Service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(jobs.router.prefix + "/owned/template")
    assert response.status_code == 200
    assert response.json()["kind"] == "karen.job-template"
    assert "task_id" not in response.json()["steps"][0]


@pytest.mark.asyncio
async def test_export_route_maps_typed_failures(principal):
    from ai_karen_engine.services.job_service import (
        JobNotFoundError, JobTemplateExportUnavailable, JobTemplateInvalid,
    )

    cases = [
        (JobNotFoundError("Job not found"), 404, "Job not found"),
        (JobTemplateExportUnavailable("Job step 2 task is unavailable"), 409, "job_template_export_unavailable"),
        (JobTemplateInvalid("Job is not portable as a template: too long"), 400, "job_template_invalid"),
    ]

    for error, status, marker in cases:
        class ExportService:
            async def export_job_template(self, job_id, *, user_context):
                raise error

        app = _app(principal, ExportService)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(jobs.router.prefix + "/owned/template")
        assert response.status_code == status
        body = response.json()["detail"]
        assert marker in str(body)


@pytest.mark.asyncio
async def test_import_route_creates_job_through_service(principal):
    created = []

    class Service:
        async def import_job_template(self, document, *, task_map, name, description, user_context):
            assert user_context is principal
            assert document["steps"][0]["task"] == "Research Jamaica news"
            assert task_map == {"Research Jamaica news": "task-research"}
            created.append((name, description))
            return {
                "id": "job-imported", "name": name or document["name"],
                "description": description or document["description"],
                "trigger": document["trigger"],
                "tasks": [{"task_id": "task-research", "instructions": "", "name": "Research Jamaica news"}],
                "created_at": datetime.now(timezone.utc),
                "status": "Pending",
            }

    app = _app(principal, Service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(jobs.router.prefix + "/import-template", json={
            "template": _TEMPLATE,
            "task_map": {"Research Jamaica news": "task-research"},
            "name": "Kingston briefing",
        })
    assert response.status_code == 200
    assert response.json()["name"] == "Kingston briefing"
    assert response.json()["status"] == "Pending"
    assert created == [("Kingston briefing", None)]


@pytest.mark.asyncio
async def test_v2_route_transports_binding_declarations_without_rewriting(principal):
    inputs = [{"name": "evidence", "type": "string", "source": {"step": 0, "field": "answer"}, "required": False}]
    template = {**_TEMPLATE, "apiVersion": 2, "steps": [
        {"task": "Research Jamaica news"}, {"task": "Write", "inputs": inputs},
    ]}
    mapping = {"Research Jamaica news": "local-research", "Write": "local-writer"}

    class Service:
        async def import_job_template(self, document, *, task_map, name, description, user_context):
            assert user_context is principal
            assert document == template
            assert task_map == mapping
            return {
                "id": "job-imported", "name": document["name"], "description": document["description"],
                "trigger": "Manual Run", "status": "Pending", "created_at": datetime.now(timezone.utc),
                "tasks": [{"task_id": "local-research"}, {"task_id": "local-writer", "inputs": inputs}],
            }

    app = _app(principal, Service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(jobs.router.prefix + "/import-template", json={
            "template": template, "task_map": mapping,
        })
    assert response.status_code == 200
    result = response.json()["tasks"][1]["inputs"][0]
    assert result["name"] == "evidence"
    assert result["source"]["step"] == 0
    assert result["source"]["field"] == "answer"
    assert result["required"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("error,code", [
    (jobs.JobTemplateUnsupportedVersion("Unsupported apiVersion: 3"), "job_template_unsupported_version"),
    (jobs.JobTemplateUnsafeContent("template.steps[0] contains a forbidden structural key: 'api_key'"), "job_template_unsafe_content"),
    (jobs.JobTemplateReferenceUnresolved("Template step 1 primary task 'Research' has no saved task mapping"), "job_template_task_unresolved"),
])
async def test_import_route_rejects_invalid_templates_with_typed_codes(principal, error, code):
    class Service:
        async def import_job_template(self, document, *, task_map, name, description, user_context):
            raise error

    app = _app(principal, Service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(jobs.router.prefix + "/import-template", json={
            "template": _TEMPLATE, "task_map": {"Research Jamaica news": "task-research"},
        })
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == code


@pytest.mark.asyncio
async def test_import_route_preserves_acceptance_and_authorization_failures(principal):
    from ai_karen_engine.services.job_service import JobReviewRequired

    class ReviewService:
        async def import_job_template(self, document, *, task_map, name, description, user_context):
            raise JobReviewRequired("Job step 1 requires human review.")

    app = _app(principal, ReviewService)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(jobs.router.prefix + "/import-template", json={
            "template": _TEMPLATE, "task_map": {"Research Jamaica news": "task-research"},
        })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "job_review_required"

    class ForbiddenService:
        async def import_job_template(self, document, *, task_map, name, description, user_context):
            raise PermissionError("job_definition_create_not_authorized")

    app = _app(principal, ForbiddenService)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(jobs.router.prefix + "/import-template", json={
            "template": _TEMPLATE, "task_map": {"Research Jamaica news": "task-research"},
        })
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_import_route_requires_task_map():
    class Unused:
        pass

    app = _app(UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"]), Unused)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(jobs.router.prefix + "/import-template", json={
            "template": _TEMPLATE,
        })
    assert response.status_code == 422
