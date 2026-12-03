"""HTTP admission and consumed-request response for multi-step jobs."""
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_karen_engine.api_routes.automation import jobs
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.automation.execution import TaskExecutionRequestConflict


@pytest.mark.asyncio
async def test_job_route_requires_original_witness_and_uuid4(monkeypatch):
    from ai_karen_engine.auth import auth_middleware
    from ai_karen_engine.core.security.auth_config import auth_config

    principal = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    principal._runtime_session_witness = (principal, object())
    payload = principal
    key, attempt = uuid4(), str(uuid4())
    accepted = []

    async def authenticate(request, *, issue_witness=False):
        assert issue_witness is True
        return payload

    class Service:
        async def execute_job(self, job_id, *, user_context, idempotency_key):
            assert user_context is principal
            assert idempotency_key == key
            if accepted:
                raise TaskExecutionRequestConflict(execution_id=attempt)
            accepted.append(job_id)
            return {"status": "Success", "independently_verified": False}

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
    monkeypatch.setattr(auth_middleware, "get_current_user", authenticate)
    app = FastAPI()
    app.include_router(jobs.router)
    app.dependency_overrides[jobs.get_job_service] = Service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        url = jobs.router.prefix + "/job-a/execute"
        for body in ({}, {"idempotency_key": "invalid"},
                     {"idempotency_key": str(uuid5(NAMESPACE_URL, "scheduled"))}):
            assert (await client.post(url, json=body)).status_code == 422
        assert accepted == []
        response = await client.post(url, json={"idempotency_key": str(key)})
        assert response.status_code == 200
        replay = await client.post(url, json={"idempotency_key": str(key)})
        assert replay.status_code == 409
        assert replay.json()["detail"] == {
            "code": "execution_request_consumed",
            "message": "Execution request already consumed or conflicts",
            "execution_id": attempt,
        }
        payload = dict(principal)
        assert (await client.post(url, json={"idempotency_key": str(key)})).status_code == 401
    assert accepted == ["job-a"]
