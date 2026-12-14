from __future__ import annotations

from pathlib import Path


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


def test_mounted_inventory_detects_collisions_hidden_by_openapi() -> None:
    import warnings

    from fastapi import APIRouter, FastAPI

    from ai_karen_engine.server.route_inventory import (
        build_inventory,
        has_contract_conflicts,
    )

    app = FastAPI()
    router = APIRouter()

    @router.get("/training")
    async def training():
        return {}

    @router.websocket("/events")
    async def events(websocket):
        pass

    app.include_router(router, prefix="/api")
    app.include_router(router, prefix="/api")

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Duplicate Operation ID.*")
        report = build_inventory(app)

    assert has_contract_conflicts(report)
    assert {item["method"] for item in report["matcher_collisions"]} == {
        "GET", "WEBSOCKET"
    }
    assert len(report["duplicate_operation_ids"]) == 1
    assert len(report["ambiguous_or_missing_schema_routes"]) == 2
    assert "/api/training" in app.openapi()["paths"]


def test_inventory_distinguishes_schema_titles_from_component_ids() -> None:
    from fastapi import FastAPI
    from pydantic import create_model

    from ai_karen_engine.server.route_inventory import (
        build_inventory,
        has_contract_conflicts,
    )

    first = create_model("SharedTitle", __module__="domain_one", x=(int, ...))
    second = create_model("SharedTitle", __module__="domain_two", y=(str, ...))
    app = FastAPI()

    @app.get("/one", response_model=first)
    async def one():
        return {"x": 1}

    @app.get("/two", response_model=second)
    async def two():
        return {"y": "two"}

    @app.get("/hidden", include_in_schema=False)
    async def hidden():
        return {}

    report = build_inventory(app)
    assert not has_contract_conflicts(report)
    assert report["duplicate_schema_titles"][0]["title"] == "SharedTitle"
    assert len(report["duplicate_schema_titles"][0]["component_ids"]) == 2
    visible = [r for r in report["routes"] if r["path"] in {"/one", "/two"}]
    assert len(visible) == 2
    assert all(r["schema_mapping"] == "mapped" for r in visible)
    assert visible[0]["schema_refs"] != visible[1]["schema_refs"]
    assert any(r["path"] == "/hidden" and not r["include_in_schema"]
               for r in report["routes"])
    assert report == build_inventory(app)


def test_inventory_reports_unexpanded_mounts_and_equivalent_matchers() -> None:
    from fastapi import FastAPI

    from ai_karen_engine.server.route_inventory import (
        build_inventory,
        has_contract_conflicts,
    )

    app = FastAPI()
    app.mount("/nested", FastAPI())

    @app.get("/items/{first_id:int}")
    async def first(first_id: int):
        return first_id

    @app.get("/items/{second_id:int}")
    async def second(second_id: int):
        return second_id

    @app.get("/items/{name}")
    async def name(name: str):
        return name

    report = build_inventory(app)
    assert has_contract_conflicts(report)
    assert report["unexpanded_boundaries"][0]["path"] == "/nested"
    assert len(report["matcher_collisions"]) == 1
    indices = report["matcher_collisions"][0]["route_indices"]
    assert len(indices) == 2
