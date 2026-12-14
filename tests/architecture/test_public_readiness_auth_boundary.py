"""Exact anonymous /ready authorization across the canonical ASGI boundary.

Execute the actual registered auth middleware implementation while avoiding
imports of unrelated app routers (training, plugins, models). This test runs
with the lean Main Quality dependency set.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from ai_karen_engine.api_routes.monitoring.probes import router as probe_router
from ai_karen_engine.auth.auth_middleware import AuthenticationError, SecureAuthMiddleware
from ai_karen_engine.server.exception_handlers import setup_exception_handlers
from ai_karen_engine.core.runtime.operational_health import OperationalHealthService


ROOT = Path(__file__).resolve().parents[2]
ROUTERS = ROOT / "src/ai_karen_engine/server/routers.py"


def _canonical_auth_configuration(rejecting_auth):
    """Compile the real app middleware function, not its heavy router imports."""
    source = ROUTERS.read_text(encoding="utf-8")
    module = ast.parse(source, filename=str(ROUTERS))
    owned = [
        node
        for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in {"_http_error", "configure_authentication_middleware"}
    ]
    assert len(owned) == 2
    source_module = ast.Module(body=owned, type_ignores=[])
    ast.fix_missing_locations(source_module)

    class UnusedDevConfigError(Exception):
        pass

    scope = {
        "Any": Any,
        "FastAPI": FastAPI,
        "Request": Request,
        "HTTPException": HTTPException,
        "JSONResponse": JSONResponse,
        "CORSMiddleware": CORSMiddleware,
        "get_auth_middleware": lambda: rejecting_auth,
        "auth_config": SimpleNamespace(should_bypass_auth=lambda: False),
        "AuthenticationError": AuthenticationError,
        "DevelopmentIdentityConfigurationError": UnusedDevConfigError,
        "is_native_channel_webhook_path": lambda *_: False,
        "is_personal_pairing_callback_path": lambda *_: False,
        "logger": logging.getLogger("test.public_readiness"),
    }
    exec(compile(source_module, str(ROUTERS), "exec"), scope)
    return scope["configure_authentication_middleware"]


def test_exact_readiness_is_public_but_adjacent_paths_are_private() -> None:
    # No JWT, Redis, training or database initialization required for path policy.
    auth = object.__new__(SecureAuthMiddleware)
    assert auth.is_public_endpoint("/ready") is True
    for path in (
        "/ready/admin", "/readiness", "/api/ready",
        "/private", "/api/conversations",
    ):
        assert auth.is_public_endpoint(path) is False
    assert auth.is_public_endpoint("/health/live") is True


def test_auth_boundary_allows_anonymous_readiness_not_private_routes(monkeypatch) -> None:
    class RejectingAuth:
        def is_public_endpoint(self, path: str, method: str = "GET") -> bool:
            return SecureAuthMiddleware.is_public_endpoint(self, path, method)

        async def authenticate_request(self, request: Request):
            raise HTTPException(status_code=401, detail="Authentication required")

    # Exercise the real readiness owner with only external dependency checks
    # mocked; no external PostgreSQL or Redis connection is needed.
    database_healthy = {"ready": True, "status": "healthy"}
    redis_healthy = {"ready": True, "status": "healthy"}

    async def check_database():
        return database_healthy

    async def check_redis(*, required):
        assert required is True
        return redis_healthy

    monkeypatch.setattr(OperationalHealthService, "_database_check", staticmethod(check_database))
    monkeypatch.setattr(OperationalHealthService, "_redis_check", staticmethod(check_redis))
    monkeypatch.setattr(OperationalHealthService, "redis_required", classmethod(lambda cls: True))
    app = FastAPI()
    app.state.settings = SimpleNamespace(environment="development")
    _canonical_auth_configuration(RejectingAuth())(app)
    app.include_router(probe_router)

    @app.get("/private")
    async def private():
        return {"secret": "only authenticated users"}

    @app.get("/ready/admin")
    async def private_ready():
        return {"secret": "not a public probe"}

    with TestClient(app) as client:
        ready = client.get("/ready")
        assert ready.status_code == 200
        assert ready.json()["ready"] is True
        assert ready.json()["components"] == {
            "configuration": "ready",
            "database": "ready",
            "redis": "ready",
        }
        assert client.get("/health/live").status_code == 200
        assert client.get("/private").status_code == 401
        assert client.get("/ready/admin").status_code == 401

        # Redis unavailability must be visible even if database/config are ready.
        redis_healthy = {"ready": False, "status": "unavailable"}
        redis_unavailable = client.get("/ready")
        assert redis_unavailable.status_code == 503
        assert redis_unavailable.json()["detail"]["components"]["redis"] == "not_ready"
        assert client.get("/health/live").status_code == 200

        # PostgreSQL unavailability must independently fail readiness.
        redis_healthy = {"ready": True, "status": "healthy"}
        database_healthy = {"ready": False, "status": "unavailable"}
        db_unavailable = client.get("/ready")
        assert db_unavailable.status_code == 503
        assert db_unavailable.json()["detail"]["components"]["database"] == "not_ready"


def test_communications_wait_admission_and_dependency_rejections_are_no_store():
    class ControlledAuth:
        failure = None

        def is_public_endpoint(self, path: str, method: str = "GET") -> bool:
            return False

        async def authenticate_request(self, request: Request):
            if self.failure is not None:
                raise self.failure
            return {"user_id": "verified-test-user"}

    auth = ControlledAuth()
    app = FastAPI()
    setup_exception_handlers(app)
    _canonical_auth_configuration(auth)(app)
    dependency_failure = None
    handler_calls = []

    async def admit():
        if dependency_failure is not None:
            raise dependency_failure

    path = "/api/communications-center/inbox/wait"

    @app.get(path)
    async def wait(_=Depends(admit)):
        handler_calls.append(True)
        return {"changed": False}

    @app.get("/unrelated")
    async def unrelated():
        return {"ok": True}

    failures = (
        HTTPException(status_code=401, detail="Authentication required"),
        AuthenticationError("Token has been revoked", 401),
        AuthenticationError("Explicit non-default tenant scope is required", 403),
        AuthenticationError("Session verification unavailable", 503),
    )
    with TestClient(app) as client:
        for failure in failures:
            auth.failure = failure
            response = client.get(path)
            assert response.status_code == failure.status_code
            assert response.headers["cache-control"] == "no-store"
        auth.failure = RuntimeError("private store failure")
        response = client.get(path)
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert "private store failure" not in response.text
        auth.failure = None
        for failure in failures:
            dependency_failure = failure
            response = client.get(path)
            assert response.status_code == failure.status_code
            assert response.headers["cache-control"] == "no-store"
        assert not handler_calls
        dependency_failure = None
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"changed": False}
        assert len(handler_calls) == 1
        assert "cache-control" not in client.get("/unrelated").headers


def test_session_exemptions_are_exact_and_method_bound(monkeypatch):
    auth = object.__new__(SecureAuthMiddleware)
    monkeypatch.setenv("ALLOW_PUBLIC_COPILOT", "true")
    allowed = {
        "GET": (
            "/health/live",
            "/ready",
            "/api/health",
            "/metrics",
            "/docs",
            "/docs/oauth2-redirect",
            "/redoc",
            "/openapi.json",
            "/api/auth/validate-session",
            "/api/auth/health",
            "/api/auth/first-run",
            "/api/public/system/info",
            "/api/public/providers/basic",
            "/api/public/health",
            "/api/public/providers/discovery",
            "/api/public/providers/local/gguf/models",
            "/api/public/providers/local/transformers/models",
            "/api/public/providers/local/spacy/pipelines",
            "/api/public/plugins",
            "/api/public/plugins/",
        ),
        "POST": (
            "/api/auth/login",
            "/api/auth/refresh",
            "/api/auth/first-run/setup",
        ),
    }
    for method, paths in allowed.items():
        for path in paths:
            assert auth.is_public_endpoint(path, method)
            other = "POST" if method == "GET" else "GET"
            assert not auth.is_public_endpoint(path, other)
            for forbidden in ("PUT", "PATCH", "DELETE"):
                assert not auth.is_public_endpoint(path, forbidden)
            assert not auth.is_public_endpoint(path + "/private", method)
            assert not auth.is_public_endpoint(path + "-private", method)
    for path in (
        "/api/health/extensions", "/api/health/nlp-assets",
        "/api/health/nlp-assets/install", "/api/health/degraded-mode",
        "/health/private", "/metrics/private", "/api/public/private",
        "/api/auth/register", "/api/auth/reset-password",
        "/api/copilot/assist", "/api/copilot/start",
        "/api/conversations/ensure-session/example",
        "/api/conversations/by-session/example", "/api/auth/me",
        "/ws/private", "/api/ws/stats",
    ):
        for method in ("GET", "POST"):
            assert not auth.is_public_endpoint(path, method)


def test_canonical_boundary_does_not_reintroduce_prefix_exemptions():
    class RejectingAuth:
        def is_public_endpoint(self, path, method):
            return SecureAuthMiddleware.is_public_endpoint(self, path, method)

        async def authenticate_request(self, request):
            raise AuthenticationError("Authentication required", 401)

    app = FastAPI()
    _canonical_auth_configuration(RejectingAuth())(app)
    calls = []

    async def handler(request: Request):
        calls.append((request.method, request.url.path))
        return {"admitted": True}

    paths = (
        "/health/live", "/ready", "/metrics", "/api/health",
        "/api/auth/login", "/api/auth/first-run/setup",
        "/api/public/providers/discovery",
        "/health/private", "/api/health/extensions",
        "/api/health/nlp-assets/install", "/metrics/private",
        "/api/auth/login-extra", "/api/public/private",
    )
    for path in paths:
        for method in ("GET", "POST"):
            app.add_api_route(path, handler, methods=[method])

    allowed = {
        ("GET", "/health/live"), ("GET", "/ready"), ("GET", "/metrics"),
        ("GET", "/api/health"), ("POST", "/api/auth/login"),
        ("POST", "/api/auth/first-run/setup"),
        ("GET", "/api/public/providers/discovery"),
    }
    with TestClient(app) as client:
        for path in paths:
            for method in ("GET", "POST"):
                response = client.request(method, path)
                assert response.status_code == (200 if (method, path) in allowed else 401)
    assert set(calls) == allowed


def test_cors_preflight_is_terminated_by_transport_not_anonymous_handlers():
    class RejectingAuth:
        def is_public_endpoint(self, path, method):
            return SecureAuthMiddleware.is_public_endpoint(self, path, method)

        async def authenticate_request(self, request):
            raise AuthenticationError("Authentication required", 401)

    calls = []

    async def handler():
        calls.append(True)
        return {"executed": True}

    for with_cors in (True, False):
        app = FastAPI()
        if with_cors:
            app.add_middleware(
                CORSMiddleware, allow_origins=["https://workspace.example"],
                allow_methods=["GET", "POST"], allow_headers=["content-type"],
                allow_credentials=True,
            )
        _canonical_auth_configuration(RejectingAuth())(app)
        app.add_api_route("/api/auth/login", handler, methods=["POST", "OPTIONS"])
        app.add_api_route("/private", handler, methods=["POST", "OPTIONS"])
        headers = {
            "Origin": "https://workspace.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        }
        with TestClient(app) as client:
            for path in ("/api/auth/login", "/private"):
                response = client.options(path, headers=headers)
                assert response.status_code == (200 if with_cors else 401)
                if with_cors:
                    assert response.headers["access-control-allow-origin"] == headers["Origin"]
                denied = client.options(path, headers={**headers, "Origin": "https://denied.example"})
                assert denied.status_code == (400 if with_cors else 401)
                assert client.options(path).status_code == 401
                assert client.options(path, headers={"Origin": headers["Origin"]}).status_code == 401
            assert client.post("/private", headers={"Origin": headers["Origin"]}).status_code == 401
        assert not calls
