"""HTTP admission and consumed-request response for multi-step jobs."""
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_karen_engine.api_routes.automation import jobs
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.automation.execution import TaskExecutionRequestConflict


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type,code", [
    (jobs.JobReviewRequired, "job_review_required"),
    (jobs.JobReferenceRecoveryRequired, "job_reference_recovery_required"),
    (jobs.JobVerificationFailed, "job_verification_failed"),
    (jobs.JobVerificationContractInvalid, "job_verification_contract_invalid"),
])
async def test_known_job_acceptance_denial_has_typed_conflict(error_type, code):
    principal = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])

    class Service:
        async def execute_job(self, job_id, *, user_context, idempotency_key):
            assert user_context is principal
            raise error_type("Safe acceptance failure")

    app = FastAPI()
    app.include_router(jobs.router)
    app.dependency_overrides[jobs.get_current_user_with_session_witness] = lambda: principal
    app.dependency_overrides[jobs.get_job_service] = Service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"{jobs.router.prefix}/owned/execute", json={"idempotency_key": str(uuid4())})
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": code, "message": "Safe acceptance failure"}}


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


@pytest.mark.asyncio
async def test_interruption_evidence_is_scoped_and_redacted(monkeypatch):
    from datetime import datetime, timezone
    from ai_karen_engine.services.job_service import JobNotFoundError

    principal = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    class Service:
        async def get_job_interruption_evidence(self, job_id, *, user):
            assert user is principal
            if job_id != "owned":
                raise JobNotFoundError("Job not found")
            return {
                "job_id": job_id, "state": "expired_unreconciled",
                "observed_at": datetime.now(timezone.utc),
                "claim_expires_at": None, "coverage": "current_claim_only",
                "steps": [{"step_index": 0, "state": "dispatch_without_result", "runtime_status": None}],
                "independently_verified": False, "claim_token": "not-public",
            }

    app = FastAPI()
    app.include_router(jobs.router)
    app.dependency_overrides[jobs.get_current_user] = lambda: principal
    app.dependency_overrides[jobs.get_job_service] = Service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(jobs.router.prefix + "/owned/interruption-evidence")
        assert response.status_code == 200
        assert response.json()["steps"][0]["state"] == "dispatch_without_result"
        assert "claim_token" not in response.json()
        assert (await client.get(jobs.router.prefix + "/foreign/interruption-evidence")).status_code == 404


@pytest.mark.asyncio
async def test_abandonment_requires_acknowledgement_and_session(monkeypatch):
    from datetime import datetime, timezone
    from ai_karen_engine.auth import auth_middleware
    from ai_karen_engine.core.security.auth_config import auth_config
    from ai_karen_engine.services.job_service import JobBusyError

    principal = UserData(user_id="user-a", tenant_id="tenant-a", roles=["user"])
    principal._runtime_session_witness = (principal, object())
    payload = principal
    decisions = []

    async def authenticate(request, *, issue_witness=False):
        assert issue_witness is True
        return payload

    class Service:
        async def abandon_interrupted_job(self, job_id, *, user, expected_revision, acknowledge_unknown_effects):
            assert user is principal and acknowledge_unknown_effects is True
            assert expected_revision == "a" * 64
            if decisions:
                raise JobBusyError("changed")
            decisions.append(job_id)
            return {"id": job_id, "name": "Job", "description": "Owned",
                    "created_at": datetime.now(timezone.utc), "status": "Abandoned"}

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
    monkeypatch.setattr(auth_middleware, "get_current_user", authenticate)
    app = FastAPI()
    app.include_router(jobs.router)
    app.dependency_overrides[jobs.get_job_service] = Service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        url = jobs.router.prefix + "/job-a/abandon-interruption"
        body = {"expected_revision": "a" * 64, "acknowledge_unknown_effects": True}
        assert (await client.post(url, json={**body, "acknowledge_unknown_effects": False})).status_code == 422
        assert (await client.post(url, json={**body, "expected_revision": "wrong"})).status_code == 422
        assert decisions == []
        payload = dict(principal)
        assert (await client.post(url, json=body)).status_code == 401
        payload = principal
        response = await client.post(url, json=body)
        assert response.status_code == 200
        assert response.json()["status"] == "Abandoned"
        assert (await client.post(url, json=body)).status_code == 409
    assert decisions == ["job-a"]
