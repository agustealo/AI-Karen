"""Read-only census of the canonical application's mounted transport contracts.

This is a diagnostic, not a second registry, an authorization engine, or a
public API. Inspect the mounted list before OpenAPI can collapse duplicates.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
import re
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Route, WebSocketRoute


def _endpoint_name(route: Any) -> str:
    endpoint = route.endpoint
    return f"{endpoint.__module__}.{endpoint.__qualname__}" if hasattr(
        endpoint, "__qualname__"
    ) else f"{type(endpoint).__module__}.{type(endpoint).__qualname__}"


def _schema_refs(value: Any) -> list[str]:
    refs: set[str] = set()

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            ref = item.get("$ref")
            if isinstance(ref, str):
                refs.add(ref)
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return sorted(refs)


def _reachable_refs(operation: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Resolve local component references transitively, including cycles."""
    seen: set[str] = set()
    pending = _schema_refs(operation)
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        if not ref.startswith("#/"):
            continue
        target: Any = spec
        for token in ref[2:].split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, dict) or key not in target:
                break
            target = target[key]
        else:
            pending.extend(_schema_refs(target))
    return sorted(seen)


def build_inventory(app: FastAPI) -> dict[str, Any]:
    """Inspect a fully wired app without invoking endpoint handlers.

    Exact matcher-equivalent collisions are detected even when parameter
    names differ. Arbitrary overlapping dynamic routes are not proven absent.
    Mounted sub-applications and unknown route types are explicitly reported
    as unexpanded boundaries instead of silently treating them as endpoints.
    """
    rows: list[dict[str, Any]] = []
    boundaries: list[dict[str, Any]] = []
    matchers: dict[tuple[str, str], list[int]] = defaultdict(list)
    operations: dict[str, list[int]] = defaultdict(list)
    schema_paths: dict[tuple[str, str], list[int]] = defaultdict(list)

    for order, route in enumerate(app.routes):
        if isinstance(route, WebSocketRoute):
            methods = ["WEBSOCKET"]
        elif isinstance(route, Route):
            methods = sorted(route.methods or ())
        else:
            boundaries.append({
                "order": order,
                "path": getattr(route, "path", None),
                "kind": type(route).__name__,
            })
            continue

        if not methods:
            boundaries.append({
                "order": order, "path": route.path, "kind": "unbounded_methods",
            })
            continue

        # Starlette's named capture groups encode parameter names, not
        # matching semantics. Keep converter patterns and trailing slashes.
        matcher = re.sub(r"\(\?P<[^>]+>", "(?:", route.path_regex.pattern)
        for method in methods:
            api = isinstance(route, APIRoute)
            documented = api and route.include_in_schema
            operation_id = (
                route.operation_id or route.unique_id if documented else None
            )
            schema_path = route.path_format if documented else None
            row = {
                "order": order,
                "method": method,
                "path": route.path,
                "kind": type(route).__name__,
                "endpoint": _endpoint_name(route),
                "name": route.name,
                "include_in_schema": bool(documented),
                "operation_id": operation_id,
                "schema_path": schema_path,
                "schema_refs": [],
                "schema_mapping": "not_in_openapi",
            }
            index = len(rows)
            rows.append(row)
            matchers[(method, matcher)].append(index)
            if operation_id:
                operations[operation_id].append(index)
            if schema_path is not None:
                schema_paths[(schema_path, method.lower())].append(index)

    # Use the application's actual OpenAPI generator. Never dump schema
    # examples, request values, credentials or runtime configuration.
    spec = app.openapi()
    paths = spec.get("paths", {})
    for (path, method), indices in schema_paths.items():
        operation = paths.get(path, {}).get(method)
        for index in indices:
            row = rows[index]
            if len(indices) != 1:
                row["schema_mapping"] = "ambiguous"
            elif not isinstance(operation, dict):
                row["schema_mapping"] = "missing"
            else:
                row["schema_mapping"] = "mapped"
                row["schema_refs"] = _reachable_refs(operation, spec)
                row["published_operation_id"] = operation.get("operationId")

    schemas = spec.get("components", {}).get("schemas", {})
    titles: dict[str, list[str]] = defaultdict(list)
    for component_id, schema in sorted(schemas.items()):
        title = schema.get("title") if isinstance(schema, dict) else None
        if isinstance(title, str):
            titles[title].append(component_id)

    return {
        "openapi_version": spec.get("openapi"),
        "application_version": spec.get("info", {}).get("version"),
        "route_method_count": len(rows),
        "routes": rows,
        "unexpanded_boundaries": boundaries,
        "matcher_collisions": [
            {"method": method, "matcher": matcher, "route_indices": indices}
            for (method, matcher), indices in sorted(matchers.items())
            if len(indices) > 1
        ],
        "duplicate_operation_ids": [
            {"operation_id": key, "route_indices": indices}
            for key, indices in sorted(operations.items()) if len(indices) > 1
        ],
        "ambiguous_or_missing_schema_routes": [
            index for index, row in enumerate(rows)
            if row["schema_mapping"] in {"ambiguous", "missing"}
        ],
        "schema_component_ids": sorted(schemas),
        "duplicate_schema_titles": [
            {"title": title, "component_ids": ids}
            for title, ids in sorted(titles.items()) if len(ids) > 1
        ],
    }


def has_contract_conflicts(report: dict[str, Any]) -> bool:
    """Repeated display titles alone are not contract collisions."""
    return any(report[key] for key in (
        "matcher_collisions",
        "duplicate_operation_ids",
        "ambiguous_or_missing_schema_routes",
        "unexpanded_boundaries",
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail on contract conflicts")
    args = parser.parse_args()
    if os.getenv("KARI_DEFER_ROUTER_WIRING", "false").lower() in {"true", "yes"}:
        parser.error("Disable deferred router wiring before taking a census")

    # Reuse the real factory and its security/recovery guards. Never start
    # lifespan or relax configuration just to obtain a route inventory.
    from ai_karen_engine.app import create_app

    report = build_inventory(create_app())
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(args.check and has_contract_conflicts(report))


if __name__ == "__main__":
    raise SystemExit(main())
