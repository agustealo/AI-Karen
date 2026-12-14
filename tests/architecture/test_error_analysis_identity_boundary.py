"""Error analysis cannot accept client authority or reuse private responses."""
from __future__ import annotations

import logging
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.shared import error_response as routes
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services import error_response_service as service_module


@pytest.fixture
def setup_analysis(monkeypatch):
    audit = Mock()
    monkeypatch.setattr(service_module, "get_audit_logger", lambda: audit)
    service = service_module.ErrorResponseService()
    health_lookup = Mock(side_effect=AssertionError("Private provider lookup"))
    monkeypatch.setattr(service, "_get_provider_health", health_lookup)
    monkeypatch.setattr(routes, "get_error_response_service", lambda: service)
    principal = {"user_id": "actor-a", "tenant_id": "tenant-a", "roles": ["user"]}

    async def user():
        return UserData(**principal)

    app = FastAPI()
    app.state.limiter = routes.limiter
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[routes.bypass_user_context_func] = user
    return TestClient(app), principal, service, audit, health_lookup


def test_forged_context_never_reaches_attribution_and_each_request_is_fresh(setup_analysis):
    client, principal, _, audit, health_lookup = setup_analysis
    body = {
        "error_message": "token expired",
        "provider_name": "reported-provider",
        "user_context": {
            "user_id": "forged-actor", "tenant_id": "forged-tenant",
            "roles": ["super_admin"], "permissions": ["*"],
            "correlation_id": "forged-correlation",
        },
    }
    for actor, tenant in (("actor-a", "tenant-a"), ("actor-b", "tenant-b")):
        principal.update(user_id=actor, tenant_id=tenant)
        result = client.post("/api/error-response/analyze", json=body)
        assert result.status_code == 200
        assert result.json()["category"] == "authentication"
        assert result.json()["cached"] is False
        assert result.json()["provider_health"] is None
        recorded = audit.log_error_response_generated.call_args.kwargs
        assert recorded["user_id"] == actor
        assert recorded["tenant_id"] == tenant
        assert recorded["correlation_id"] is None
        assert recorded["provider_name"] is None
        assert recorded["response_cached"] is False
        assert recorded["ai_analysis_used"] is False
    assert audit.log_error_response_generated.call_count == 2
    audit.log_response_cache_event.assert_not_called()
    health_lookup.assert_not_called()


def test_missing_identity_denied_before_analysis(setup_analysis):
    client, principal, _, audit, _ = setup_analysis
    principal["tenant_id"] = ""
    result = client.post("/api/error-response/analyze", json={"error_message": "token expired"})
    assert result.status_code == 401
    audit.log_error_response_generated.assert_not_called()


def test_unclassified_private_error_not_echoed_or_logged(setup_analysis, caplog):
    client, _, _, audit, _ = setup_analysis
    secret = "PRIVATE_UNCLASSIFIED_SENTINEL"
    with caplog.at_level(logging.INFO):
        response = client.post("/api/error-response/analyze", json={"error_message": secret})
    assert response.status_code == 200
    assert response.json()["technical_details"] is None
    assert secret not in response.text + caplog.text
    assert secret not in str(audit.mock_calls)


def test_analysis_failure_is_safe_non_success(setup_analysis, monkeypatch, caplog):
    client, _, service, _, _ = setup_analysis
    private = "PRIVATE_SERVICE_FAILURE"
    monkeypatch.setattr(service, "analyze_error", Mock(side_effect=RuntimeError(private)))
    with caplog.at_level(logging.ERROR):
        response = client.post("/api/error-response/analyze", json={"error_message": "test"})
    assert response.status_code == 503
    assert private not in response.text + caplog.text


def test_tenant_users_cannot_clear_or_inspect_global_cache(setup_analysis, monkeypatch):
    client, principal, _, _, _ = setup_analysis
    monitor = Mock()
    monkeypatch.setattr(routes, "get_health_monitor", lambda: monitor)
    for roles in (["user"], ["admin"]):
        principal["roles"] = roles
        assert client.post("/api/error-response/cache/clear").status_code == 403
        assert client.get("/api/error-response/cache/stats").status_code == 403
    monitor.clear_cache.assert_not_called()
    monitor.get_cache_stats.assert_not_called()


def test_platform_cache_maintenance_reports_retired_response_cache(setup_analysis, monkeypatch):
    client, principal, _, _, _ = setup_analysis
    principal["roles"] = ["super_admin"]
    monitor = Mock()
    monitor.get_cache_stats.return_value = {"total_providers": 2}
    monkeypatch.setattr(routes, "get_health_monitor", lambda: monitor)
    stats = client.get("/api/error-response/cache/stats")
    assert stats.status_code == 200
    assert stats.json()["response_cache"]["enabled"] is False
    assert stats.json()["provider_health_cache"] == {"total_providers": 2}
    cleared = client.post("/api/error-response/cache/clear")
    assert cleared.status_code == 200
    assert cleared.json()["statistics"]["error_response_cache_enabled"] is False
    monitor.clear_cache.assert_called_once()
