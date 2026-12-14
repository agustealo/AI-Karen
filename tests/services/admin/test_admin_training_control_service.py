from __future__ import annotations

from ai_karen_engine.core.intelligence.ml.contracts import PredictionTask
from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry
from ai_karen_engine.services.admin.admin_training_control_service import (
    AdminTrainingControlService,
)


def test_training_control_plane_exposes_two_speed_adaptation(tmp_path):
    service = AdminTrainingControlService(
        registry=MLModelRegistry(registry_dir=str(tmp_path / "registry"))
    )

    snapshot = service.snapshot()

    assert snapshot["architecture"]["strategy"] == "two_speed_adaptation"
    assert snapshot["architecture"]["weight_updates_are_immediate"] is False
    assert (
        snapshot["architecture"]["memory_is_training_data_source_not_model_weights"]
        is True
    )
    assert snapshot["registry"]["total_models"] == 0


def test_training_control_plane_includes_advanced_personalization_tasks(tmp_path):
    service = AdminTrainingControlService(
        registry=MLModelRegistry(registry_dir=str(tmp_path / "registry"))
    )

    snapshot = service.snapshot()
    tasks = set(snapshot["prediction_tasks"])

    assert PredictionTask.AFFECT.value in tasks
    assert PredictionTask.PREFERENCE.value in tasks
    assert PredictionTask.OUTCOME_FORECAST.value in tasks
    assert PredictionTask.BEHAVIOR_PATTERN.value in tasks

    lanes = {lane["lane_id"]: lane for lane in snapshot["lanes"]}
    assert lanes["memory_adaptation"]["available"] is True
    assert lanes["reward_learning"]["available"] is True
    assert lanes["continual_learning"]["available"] is True
    assert lanes["proactive_forecasting"]["available"] is True


def test_training_control_plane_requires_shadow_governance(tmp_path):
    service = AdminTrainingControlService(
        registry=MLModelRegistry(registry_dir=str(tmp_path / "registry"))
    )

    snapshot = service.snapshot()

    assert snapshot["governance"]["promotion_path"] == [
        "CANDIDATE",
        "SHADOW",
        "ACTIVE",
    ]
    controls = set(snapshot["governance"]["required_controls"])
    assert "tenant_isolation" in controls
    assert "sensitive_data_filtering" in controls
    assert "held_out_evaluation" in controls
    assert "shadow_evaluation" in controls


def test_admin_training_routes_are_mounted_by_canonical_router_registry():
    """Verify the actual composed core/admin mounts, not only a router tuple."""
    from fastapi import FastAPI
    from fastapi.routing import APIRoute

    from ai_karen_engine.api_routes.admin.training import router as training_router
    from ai_karen_engine.server.admin_endpoints import register_admin_endpoints
    from ai_karen_engine.server.routers import CORE_ROUTERS, _include_specs

    app = FastAPI()
    _include_specs(app, CORE_ROUTERS)
    register_admin_endpoints(app)

    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}
    assert "/api/admin/training/control-plane" in paths
    assert "/api/admin/training/advanced/catalog" in paths
    assert "/api/admin/training/advanced/jobs" in paths

    for source in training_router.routes:
        if not isinstance(source, APIRoute):
            continue
        for method in source.methods:
            mounts = [
                route for route in app.routes
                if isinstance(route, APIRoute)
                and route.path == "/api" + source.path
                and method in route.methods
            ]
            assert len(mounts) == 1, (method, source.path)
            mounted = mounts[0]
            assert mounted.endpoint is source.endpoint
            assert mounted.response_model is source.response_model
            assert [item.call for item in mounted.dependant.dependencies] == [
                item.call for item in source.dependant.dependencies
            ]


def test_training_dataset_routes_are_mandatory_in_canonical_registry():
    from ai_karen_engine.api_routes.training.data import router as data_router
    from ai_karen_engine.server.routers import CORE_ROUTERS, OPTIONAL_ROUTERS

    assert sum(spec.router is data_router for spec in CORE_ROUTERS) == 1
    assert not any("api_routes.training.data" in module for module, *_ in OPTIONAL_ROUTERS)
    paths = {route.path for route in data_router.routes}
    assert "/api/training-data/datasets" in paths
    assert "/api/training-data/datasets/from-curated-memory" in paths


def test_training_dataset_router_imports_without_removed_cortex_module():
    import importlib

    module = importlib.import_module("ai_karen_engine.api_routes.training.data")
    assert any(route.path == "/api/training-data/datasets" for route in module.router.routes)


def test_training_preflight_is_read_only_and_job_submission_remains_privileged():
    """Non-mutating validation uses training:read; dispatch still requires execute."""
    import inspect

    from ai_karen_engine.api_routes.admin.training import router
    from ai_karen_engine.auth.rbac_middleware import Permission

    def required_permission(path: str, method: str):
        route = next(
            route for route in router.routes
            if route.path == path and method in route.methods
        )
        dependency = next(
            entry.call for entry in route.dependant.dependencies
            if entry.call.__name__ == "dependency"
        )
        return inspect.getclosurevars(dependency).nonlocals["target"]

    assert required_permission("/admin/training/control-plane", "GET") == Permission.TRAINING_READ
    assert required_permission("/admin/training/capabilities", "GET") == Permission.TRAINING_READ
    assert required_permission("/admin/training/advanced/catalog", "GET") == Permission.TRAINING_READ
    assert required_permission("/admin/training/advanced/preflight", "POST") == Permission.TRAINING_READ
    assert required_permission("/admin/training/advanced/jobs", "POST") == Permission.TRAINING_EXECUTE


def test_shipped_permissions_allow_training_read_without_execution_for_users():
    """Canonical config must agree with the intended RBAC role inheritance."""
    import json
    from pathlib import Path

    from ai_karen_engine.auth.rbac_middleware import (
        Permission, RBACManager, Role, _default_role_entries,
    )
    from ai_karen_engine.auth.models import UserData

    root = Path(__file__).resolve().parents[3]
    config = json.loads((root / "config_assets/permissions.json").read_text(encoding="utf-8"))
    roles = config["role_permissions"]
    assert roles["user"]["inherits_from"] == Role.READONLY.value
    assert Permission.TRAINING_READ.value in _default_role_entries()[Role.READONLY.value]["permissions"]
    assert Permission.TRAINING_READ.value in roles["admin"]["permissions"]
    assert Permission.TRAINING_EXECUTE.value in roles["admin"]["permissions"]
    assert Permission.TRAINING_EXECUTE.value not in roles["user"]["permissions"]

    manager = RBACManager()
    admin = UserData(user_id="admin", tenant_id="tenant-a", roles=["admin"])
    user = UserData(user_id="user", tenant_id="tenant-a", roles=["user"])
    assert manager.has_permission(admin, Permission.TRAINING_READ)
    assert manager.has_permission(admin, Permission.TRAINING_EXECUTE)
    assert manager.has_permission(user, Permission.TRAINING_READ)
    assert not manager.has_permission(user, Permission.TRAINING_EXECUTE)


def test_signed_permission_claims_survive_user_context_and_rbac():
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.auth.rbac_middleware import Permission, RBACManager

    identity = UserData.from_dict({
        "user_id": "operator", "tenant_id": "tenant-a",
        "roles": [], "permissions": ["training:read"],
    })
    assert identity.to_dict()["permissions"] == ["training:read"]
    assert RBACManager().has_permission(identity, Permission.TRAINING_READ)
    assert not RBACManager().has_permission(identity, Permission.TRAINING_EXECUTE)

    no_grant = UserData.from_dict({
        "user_id": "guest", "tenant_id": "tenant-a",
        "roles": [], "permissions": ["unknown:permission"],
    })
    assert not RBACManager().has_permission(no_grant, Permission.TRAINING_READ)
