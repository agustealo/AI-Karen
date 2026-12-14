from __future__ import annotations

import builtins
import importlib.util
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ENTRYPOINT = REPO_ROOT / "src" / "ai_karen_engine" / "app.py"
APPLICATION_RUNTIME = REPO_ROOT / "src" / "ai_karen_engine" / "server" / "application_runtime.py"
STARTUP = REPO_ROOT / "src" / "ai_karen_engine" / "server" / "startup.py"
LEGACY_SERVER_APP = REPO_ROOT / "server" / "app.py"


def test_canonical_application_owns_lifespan_selection() -> None:
    source = APP_ENTRYPOINT.read_text(encoding="utf-8")

    assert "create_application_lifespan" in source
    assert "lifespan=create_application_lifespan(settings)" in source
    assert "from server import app as legacy_app" not in source


def test_application_runtime_owns_runtime_shutdown_before_service_shutdown() -> None:
    source = APPLICATION_RUNTIME.read_text(encoding="utf-8")

    assert "await shutdown_application_runtime(app)" in source
    assert "await on_shutdown(app)" in source
    assert source.index("await shutdown_application_runtime(app)") < source.index(
        "await on_shutdown(app)"
    )


def test_database_shutdown_is_owned_by_canonical_application_runtime() -> None:
    source = APPLICATION_RUNTIME.read_text(encoding="utf-8")

    assert "get_database_config(settings)" in source
    assert "await database_config.cleanup()" in source
    assert source.index("await database_config.cleanup()") < source.index(
        "await on_shutdown(app)"
    )


def test_legacy_server_app_has_no_lifecycle_or_shutdown_authority() -> None:
    source = LEGACY_SERVER_APP.read_text(encoding="utf-8")

    assert "@app.on_event" not in source
    assert "async def _shutdown_database" not in source
    assert "db_config.cleanup" not in source
    assert "create_lifespan" not in source
    assert "FastAPI(" not in source


def test_canonical_entrypoint_does_not_create_database_shutdown_authority() -> None:
    source = APP_ENTRYPOINT.read_text(encoding="utf-8")

    assert "get_database_config" not in source
    assert "db_config.cleanup" not in source


def test_canonical_startup_does_not_run_legacy_ai_startup_manager() -> None:
    source = STARTUP.read_text(encoding="utf-8")

    start = source.index("async def on_startup(")
    end = source.index("\n\nasync def on_shutdown(", start)
    startup_source = source[start:end]

    assert "await init_database(app)" in startup_source
    assert "await init_crawl4ai_service(app)" in startup_source
    assert "init_security(settings)" in startup_source
    assert "init_ai_services(" not in startup_source
    assert "optimized_startup_sequence" not in startup_source
    assert "MinimalStartupMode" not in startup_source


def test_recovery_hold_precedes_application_and_database_acquisition() -> None:
    app = APP_ENTRYPOINT.read_text(encoding="utf-8")
    lifecycle = APPLICATION_RUNTIME.read_text(encoding="utf-8")
    engine = (REPO_ROOT / "src/ai_karen_engine/persistence/postgres/engine.py").read_text(encoding="utf-8")
    factory = app.split("def create_app()", 1)[1]
    assert factory.index("require_database_recovery_not_held()") < factory.index("wire_routers(app, settings)")
    router_import = "from ai_karen_engine.server.routers import wire_routers"
    assert router_import not in app.split("def create_app()", 1)[0]
    assert factory.index("require_database_recovery_not_held()") < factory.index("_validate_environment()") < factory.index(router_import)
    security_import = "from ai_karen_engine.server.security import validate_environment_security"
    assert security_import not in app.split("def _validate_environment()", 1)[0]
    assert security_import in app.split("def _validate_environment()", 1)[1].split("def _register_canonical_routes", 1)[0]
    lifespan = lifecycle.split("async def lifespan(app: FastAPI):", 1)[1]
    assert lifespan.index("require_database_recovery_not_held()") < lifespan.index("await on_startup(settings, app)")
    assert "attach_recovery_checkout_guard(self._engine)" in engine
    assert "attach_recovery_checkout_guard(self._async_engine.sync_engine)" in engine
    assert 'event.listen(engine, "checkout", _guard_recovery_checkout)' in engine


def test_recovery_hold_is_forwarded_through_production_compose_environment() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    api = compose.split("\n  api:", 1)[1].split("\n  web:", 1)[0]
    assert 'KAREN_DATABASE_RECOVERY_MODE: "${KAREN_DATABASE_RECOVERY_MODE-normal}"' in api
    overlay = (REPO_ROOT / "deploy/compose/docker-compose.prod.yml").read_text(encoding="utf-8")
    api_override = overlay.split("\n  api:", 1)[1].split("\n  web:", 1)[0]
    assert "env_file: !reset []" in api_override
    assert "KAREN_DATABASE_RECOVERY_MODE:" not in api_override


def test_legacy_application_and_startup_reuse_recovery_authority() -> None:
    legacy = (REPO_ROOT / "src/ai_karen_engine/server/app.py").read_text(encoding="utf-8")
    assert legacy.index("require_database_recovery_not_held()") < legacy.index("from fastapi import")
    factory = legacy.split("def create_app()", 1)[1]
    assert factory.index("require_database_recovery_not_held()") < factory.index("validate_environment_security()")
    startup = STARTUP.read_text(encoding="utf-8")
    for name in ("on_startup", "on_startup_with_extensions"):
        body = startup.split(f"async def {name}(", 1)[1]
        assert body.index("require_database_recovery_not_held()") < body.index("await init_database(app)")


def test_independent_pool_owners_reuse_canonical_checkout_guard() -> None:
    extension = (REPO_ROOT / "src/ai_karen_engine/extensions/platform/core/registry/database_service.py").read_text(encoding="utf-8")
    isolated = (REPO_ROOT / "server/service_isolated_database.py").read_text(encoding="utf-8")
    assert "attach_recovery_checkout_guard(self.engine.sync_engine)" in extension
    assert "attach_recovery_checkout_guard(self.engines[service_type])" in isolated
    assert "attach_recovery_checkout_guard(self.async_engines[service_type].sync_engine)" in isolated
    assert "@contextmanager\n    def get_session_scope" in isolated



def test_admin_training_has_one_registration_owner() -> None:
    """The canonical factory invokes both groups; only admin owns training."""
    routers = (REPO_ROOT / "src/ai_karen_engine/server/routers.py").read_text(
        encoding="utf-8"
    )
    admin = (REPO_ROOT / "src/ai_karen_engine/server/admin_endpoints.py").read_text(
        encoding="utf-8"
    )
    assert "admin_training_router" not in routers
    assert admin.count('app.include_router(admin_training_router, prefix="/api"') == 1


_OPTIMIZATION_STARTUP = STARTUP.with_name("optimized_startup.py")
_OPTIMIZATION_IMPORTS = {
    "ai_karen_engine.core.services.service_lifecycle_manager",
    "ai_karen_engine.core.runtime.lazy_loading_controller",
    "ai_karen_engine.core.runtime.async_task_orchestrator",
    "ai_karen_engine.core.runtime.gpu_compute_offloader",
    "ai_karen_engine.core.runtime.resource_monitor",
    "ai_karen_engine.core.observability.performance_metrics",
    "ai_karen_engine.core.services.classified_service_registry",
    "tools.performance_auditor",
    "ai_karen_engine.config.deployment_config_manager",
}
_REQUIRED_OPTIMIZATION_IMPLEMENTATIONS = (
    "ServiceLifecycleManager",
    "LazyLoadingController",
    "AsyncTaskOrchestrator",
    "GPUComputeOffloader",
    "ResourceMonitor",
    "PerformanceMetrics",
    "ClassifiedServiceRegistry",
    "DeploymentConfigManager",
)
_OPTIMIZATION_GETTERS = (
    "get_lifecycle_manager",
    "get_lazy_controller",
    "get_task_orchestrator",
    "get_gpu_offloader",
    "get_resource_monitor",
    "get_performance_metrics",
    "get_classified_registry",
    "get_deployment_config",
)


@pytest.fixture
def optimization_module_without_dependencies(monkeypatch):
    """Exercise actual module initialization with unavailable dependencies."""
    original_import = builtins.__import__

    def unavailable_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "fastapi" or name.startswith("fastapi."):
            raise AssertionError("Optimization component assembly must not import the HTTP framework")
        if name in _OPTIMIZATION_IMPORTS:
            raise ImportError("fixture: dependency unavailable")
        return original_import(name, globals, locals, fromlist, level)

    spec = importlib.util.spec_from_file_location(
        "_optimization_startup_regression", _OPTIMIZATION_STARTUP
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", unavailable_import)
        spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_missing_optimization_imports_never_create_fake_components(
    optimization_module_without_dependencies,
):
    module = optimization_module_without_dependencies
    for name in (*_REQUIRED_OPTIMIZATION_IMPLEMENTATIONS, "PerformanceAuditor"):
        assert getattr(module, name) is None

    with pytest.raises(RuntimeError, match="Required optimization components unavailable"):
        await module.initialize_optimization_components({})

    for name in _OPTIMIZATION_GETTERS:
        assert getattr(module, name)() is None

    assert await module.run_startup_audit({}) == {"error": "Performance audit unavailable"}
    await module.cleanup_optimization_components()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", _REQUIRED_OPTIMIZATION_IMPLEMENTATIONS)
async def test_optimization_assembly_checks_all_dependencies_before_allocation(
    optimization_module_without_dependencies, monkeypatch, missing,
):
    module = optimization_module_without_dependencies
    allocations = []

    def unexpected_constructor(*args, **kwargs):
        allocations.append(True)
        raise AssertionError("Incomplete assembly must not allocate components")

    for name in _REQUIRED_OPTIMIZATION_IMPLEMENTATIONS:
        monkeypatch.setattr(module, name, None if name == missing else unexpected_constructor)

    with pytest.raises(RuntimeError, match="Required optimization components unavailable"):
        await module.initialize_optimization_components({})

    assert allocations == []
    assert all(getattr(module, name)() is None for name in _OPTIMIZATION_GETTERS)
