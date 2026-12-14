from __future__ import annotations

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

    wrapper = create_model("Wrapped", item=(first, ...))

    @app.get("/one", response_model=wrapper)
    async def one():
        return {"item": {"x": 1}}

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
    first_component = report["duplicate_schema_titles"][0]["component_ids"]
    assert all(any(ref.endswith("/" + component) for row in visible for ref in row["schema_refs"])
               for component in first_component)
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
