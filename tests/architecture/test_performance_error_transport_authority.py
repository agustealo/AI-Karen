from __future__ import annotations

import ast
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import StatementError


SECRET = "PRIVATE_PERFORMANCE_BOUND_PARAMETER"
ROOT = Path(__file__).resolve().parents[2]
PERFORMANCE = ROOT / "src/ai_karen_engine/api_routes/monitoring/performance.py"


def _private_error() -> StatementError:
    return StatementError(
        "operation unavailable",
        "SELECT * FROM private_metrics WHERE token=:secret",
        {"secret": SECRET},
        RuntimeError("private database driver"),
    )


def _app(role: str | None = "super_admin") -> FastAPI:
    from ai_karen_engine.api_routes.monitoring import performance
    from ai_karen_engine.auth import rbac_middleware as rbac
    from ai_karen_engine.auth.models import UserData
    from fastapi import HTTPException

    async def authenticated_principal():
        if role is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return UserData(user_id="fixture-actor", tenant_id="fixture-tenant", roles=[role])

    app = FastAPI()
    app.include_router(performance.router)
    app.dependency_overrides[rbac.resolve_current_user] = authenticated_principal
    return app


def _assert_no_secret(response, caplog: pytest.LogCaptureFixture) -> None:
    for value in (SECRET, "token=:secret", "private database driver"):
        assert value not in response.text + caplog.text
    assert all(
        record.exc_info is None for record in caplog.records
        if record.name == "ai_karen_engine.api_routes.monitoring.performance"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/api/performance/dashboard", None),
        ("GET", "/api/performance/metrics", None),
        ("POST", "/api/performance/metrics", {
            "name": "requests", "value": 1.0, "service_name": "api",
            "metric_type": "counter",
        }),
    ],
)
async def test_performance_http_errors_redact_sql(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
    path: str,
    payload: dict | None,
) -> None:
    from ai_karen_engine.api_routes.monitoring import performance

    error = _private_error()
    system = SimpleNamespace(
        get_dashboard_data=AsyncMock(side_effect=error),
        storage=SimpleNamespace(
            get_metrics=AsyncMock(side_effect=error),
            store_metric=AsyncMock(side_effect=error),
        ),
    )
    monkeypatch.setattr(performance, "get_performance_monitoring_system", lambda: system)
    with caplog.at_level(logging.ERROR):
        async with AsyncClient(
            transport=ASGITransport(app=_app(), raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            result = await client.request(method, path, json=payload)

    assert result.status_code == 500
    assert result.json()["detail"] == "Performance operation unavailable"
    _assert_no_secret(result, caplog)


@pytest.mark.asyncio
async def test_optimization_status_reports_canonical_components(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.api_routes.monitoring import performance
    from ai_karen_engine.config import performance_config

    config = SimpleNamespace(
        enable_performance_optimization=True,
        deployment_mode="production",
        to_dict=lambda: {"enable_performance_optimization": True},
    )
    monkeypatch.setattr(performance_config, "get_performance_config", lambda: config)
    monkeypatch.setattr(performance, "get_performance_monitoring_system", lambda: object())
    async with AsyncClient(
        transport=ASGITransport(app=_app(), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        result = await client.get("/api/performance/optimization/status")
    assert result.status_code == 200
    body = result.json()
    assert body["optimization_enabled"] is True
    assert body["components"] == {
        "performance_config": True,
        "performance_monitoring": True,
    }


@pytest.mark.asyncio
async def test_optimization_status_outer_failure_reports_unavailability_without_private_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    from ai_karen_engine.config import performance_config

    def raise_sql():
        raise _private_error()

    monkeypatch.setattr(performance_config, "get_performance_config", raise_sql)
    with caplog.at_level(logging.ERROR):
        async with AsyncClient(
            transport=ASGITransport(app=_app(), raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            response = await client.get("/api/performance/optimization/status")
    assert response.status_code == 200
    assert response.json() == {
        "error": "Performance operation unavailable",
        "optimization_enabled": False,
    }
    _assert_no_secret(response, caplog)


@pytest.mark.asyncio
async def test_placeholder_optimization_routes_are_retired() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=_app(), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        trigger_res = await client.post("/api/performance/optimization/trigger")
        services_res = await client.get("/api/performance/optimization/services")
    assert trigger_res.status_code == 404
    assert services_res.status_code == 404


@pytest.mark.asyncio
async def test_expected_unavailable_config_keeps_http_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config import performance_config

    monkeypatch.setattr(performance_config, "get_performance_config", lambda: None)
    async with AsyncClient(
        transport=ASGITransport(app=_app(), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        result = await client.get("/api/performance/optimization/config")
    assert result.status_code == 503
    assert result.json()["detail"] == "Performance configuration not loaded"


@pytest.mark.asyncio
async def test_invalid_optimization_config_keeps_http_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config import performance_config

    manager = SimpleNamespace(update_config=AsyncMock(return_value=False))
    monkeypatch.setattr(
        performance_config,
        "get_performance_config_manager",
        lambda: manager,
    )
    async with AsyncClient(
        transport=ASGITransport(app=_app(), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        response = await client.post(
            "/api/performance/optimization/config", json={"deployment_mode": "bad"}
        )
    assert response.status_code == 400
    assert response.json()["detail"] == "Failed to update configuration - validation failed"
    manager.update_config.assert_awaited_once_with({"deployment_mode": "bad"})


def test_performance_ingress_contains_no_exception_string_transport() -> None:
    source = PERFORMANCE.read_text(encoding="utf-8")
    parsed = ast.parse(source, filename=str(PERFORMANCE))
    assert isinstance(parsed, ast.Module)
    assert "detail=str(e)" not in source
    assert '"error": str(e)' not in source
    assert 'logger.error(f"' not in source
    assert "traceback.format_exc" not in source


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "expected"), [(None, 401), ("user", 403), ("admin", 403)])
@pytest.mark.parametrize("operation", ["audit", "config"])
async def test_platform_optimization_denied_before_operation(
    monkeypatch: pytest.MonkeyPatch,
    role: str | None,
    expected: int,
    operation: str,
) -> None:
    from ai_karen_engine.config import performance_config

    calls = []

    def unexpected():
        calls.append("resolved")
        raise AssertionError("Denied request resolved an optimization component")

    monkeypatch.setattr(performance_config, "get_performance_config_manager", unexpected)
    auditor_module = ModuleType("tools.performance_auditor")
    auditor_module.PerformanceAuditor = unexpected
    monkeypatch.setitem(sys.modules, auditor_module.__name__, auditor_module)
    async with AsyncClient(
        transport=ASGITransport(app=_app(role), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        result = await client.post(
            f"/api/performance/optimization/{operation}",
            json={"enable_performance_optimization": False} if operation == "config" else None,
        )
    assert result.status_code == expected
    assert calls == []


@pytest.mark.asyncio
async def test_platform_optimization_config_authorized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_karen_engine.config import performance_config

    updates = {"enable_performance_optimization": False}
    manager = SimpleNamespace(
        update_config=AsyncMock(return_value=True),
        get_config=lambda: SimpleNamespace(to_dict=lambda: updates),
    )
    monkeypatch.setattr(performance_config, "get_performance_config_manager", lambda: manager)
    async with AsyncClient(
        transport=ASGITransport(app=_app("super_admin"), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        result = await client.post("/api/performance/optimization/config", json=updates)
    assert result.status_code == 200
    assert result.json()["updated_config"] == updates
    manager.update_config.assert_awaited_once_with(updates)
