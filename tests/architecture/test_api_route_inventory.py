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


def test_schema_lineage_tracks_nested_request_response_and_unreferenced_components() -> None:
    from fastapi import FastAPI
    from pydantic import create_model
    from ai_karen_engine.server.route_inventory import build_inventory

    item = create_model("Item", value=(int, ...))
    wrapper = create_model("Envelope", item=(item, ...))
    app = FastAPI()

    async def exchange(payload):
        return payload

    # The fixture model is local; postponed annotations would resolve it
    # outside its scope during FastAPI/Pydantic schema generation.
    exchange.__annotations__["payload"] = wrapper
    app.add_api_route("/exchange", exchange, methods=["POST"], response_model=wrapper)

    spec = app.openapi()
    spec["components"]["schemas"]["Unused"] = {"type": "string"}
    report = build_inventory(app)
    lineage = {row["component_id"]: row for row in report["schema_lineage"]}
    item_rows = [row for row in lineage.values() if row["title"] == "Item"]
    assert item_rows
    roles = {role for row in item_rows for use in row["mounted_operation_uses"]
             for role in use["roles"]}
    assert roles == {"request", "response"}
    assert lineage["Unused"]["mounted_operation_uses"] == []
    assert lineage["Unused"]["consumer_evidence"] == "not_assessed"
    assert all(row["definition_owner_evidence"] == "not_assessed" for row in lineage.values())
    assert report["inventory_format_version"] == 2


def test_fingerprints_are_deterministic_and_transitive_without_exporting_values() -> None:
    from fastapi import FastAPI
    from pydantic import create_model
    from ai_karen_engine.server.route_inventory import build_inventory
    import json

    child = create_model("Child", value=(int, ...))
    parent = create_model("Parent", child=(child, ...))
    app = FastAPI()

    @app.get("/parent", response_model=parent)
    async def get_parent():
        return {"child": {"value": 1}}

    spec = app.openapi()
    spec["components"]["schemas"]["Child"]["examples"] = ["private-example-sentinel"]
    before = build_inventory(app)
    assert "private-example-sentinel" not in json.dumps(before)
    assert before == build_inventory(app)
    rows = {row["component_id"]: row for row in before["schema_lineage"]}
    spec["components"]["schemas"]["Child"]["properties"]["value"]["minimum"] = 2
    after = build_inventory(app)
    changed = {row["component_id"]: row for row in after["schema_lineage"]}
    assert before["openapi_sha256"] != after["openapi_sha256"]
    assert rows["Parent"]["fingerprint"]["sha256"] == changed["Parent"]["fingerprint"]["sha256"]
    assert rows["Parent"]["fingerprint"]["closure_sha256"] != changed["Parent"]["fingerprint"]["closure_sha256"]
    old = next(row for row in before["routes"] if row["path"] == "/parent")
    new = next(row for row in after["routes"] if row["path"] == "/parent")
    assert old["contract_fingerprint"]["closure_sha256"] != new["contract_fingerprint"]["closure_sha256"]


def test_reference_closure_cycles_pointer_escaping_and_missing_refs() -> None:
    from ai_karen_engine.server.route_inventory import _fingerprint

    spec = {"components": {"schemas": {
        "A/B~C": {"$ref": "#/components/schemas/Other"},
        "Other": {"allOf": [{"$ref": "#/components/schemas/A~1B~0C"},
                            {"$ref": "#/components/schemas/Missing"},
                            {"$ref": "https://example.invalid/external"}]},
    }}}
    value = {"$ref": "#/components/schemas/A~1B~0C"}
    result = _fingerprint(value, spec)
    assert result["refs"] == sorted([
        "#/components/schemas/A~1B~0C", "#/components/schemas/Other",
        "#/components/schemas/Missing", "https://example.invalid/external",
    ])
    assert not result["reference_closure_complete"]
    assert result["unresolved_refs"] == [
        "#/components/schemas/Missing", "https://example.invalid/external",
    ]
    assert result == _fingerprint(value, spec)


def test_operation_hash_captures_inherited_security_and_path_parameters() -> None:
    from fastapi import FastAPI
    from ai_karen_engine.server.route_inventory import build_inventory, has_contract_conflicts

    app = FastAPI()

    @app.get("/resource")
    async def get_resource():
        return {}

    spec = app.openapi()
    spec["security"] = [{"api_key": []}]
    spec["components"] = {"securitySchemes": {
        "api_key": {"type": "apiKey", "in": "header", "name": "X-Key"},
    }}
    def row():
        return next(row for row in build_inventory(app)["routes"] if row["path"] == "/resource")

    before = row()["contract_fingerprint"]["sha256"]
    spec["components"]["securitySchemes"]["api_key"]["name"] = "X-Other-Key"
    after = row()["contract_fingerprint"]["sha256"]
    assert before != after
    spec["paths"]["/resource"]["parameters"] = [
        {"name": "limit", "in": "query", "schema": {"type": "integer"}}
    ]
    assert after != row()["contract_fingerprint"]["sha256"]
    del spec["components"]["securitySchemes"]["api_key"]
    report = build_inventory(app)
    assert has_contract_conflicts(report)
    assert report["unresolved_reference_routes"]


def test_missing_schema_reference_is_not_clean() -> None:
    from fastapi import FastAPI
    from ai_karen_engine.server.route_inventory import build_inventory, has_contract_conflicts

    app = FastAPI()

    @app.get("/resource")
    async def resource():
        return {}

    spec = app.openapi()
    spec["paths"]["/resource"]["get"]["responses"]["200"]["content"]["application/json"]["schema"] = {
        "$ref": "#/components/schemas/Absent"
    }
    report = build_inventory(app)
    assert has_contract_conflicts(report)
    assert report["unresolved_reference_routes"]
