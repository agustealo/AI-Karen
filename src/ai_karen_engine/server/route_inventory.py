"""Read-only census of the canonical application's mounted transport contracts.

This is a diagnostic, not a second registry, an authorization engine, or a
public API. Inspect the mounted list before OpenAPI can collapse duplicates.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import hashlib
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


def _canonical_sha256(value: Any) -> str:
    """Hash deterministic JSON, not a claim of semantic compatibility."""
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _resolve_ref(spec: dict[str, Any], ref: str) -> tuple[bool, Any]:
    """Resolve local JSON pointers only; never fetch external references."""
    from urllib.parse import unquote

    if not ref.startswith("#/"):
        return False, None
    target: Any = spec
    for token in unquote(ref[2:]).split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and key in target:
            target = target[key]
        elif isinstance(target, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            if len(key) > 12 or int(key) >= len(target):
                return False, None
            target = target[int(key)]
        else:
            return False, None
    return True, target


def _reachable_refs(value: Any, spec: dict[str, Any]) -> list[str]:
    """Resolve local references transitively, including cycles."""
    seen: set[str] = set()
    pending = _schema_refs(value)
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        resolved, target = _resolve_ref(spec, ref)
        if resolved:
            pending.extend(_schema_refs(target))
    return sorted(seen)


def _fingerprint(value: Any, spec: dict[str, Any]) -> dict[str, Any]:
    refs = _reachable_refs(value, spec)
    targets: dict[str, Any] = {}
    unresolved = []
    for ref in refs:
        found, target = _resolve_ref(spec, ref)
        if found:
            targets[ref] = target
        else:
            unresolved.append(ref)
    return {
        "sha256": _canonical_sha256(value),
        "closure_sha256": _canonical_sha256({"value": value, "references": targets,
                                             "unresolved": unresolved}),
        "refs": refs,
        "unresolved_refs": unresolved,
        "reference_closure_complete": not unresolved,
    }


def _component_id(ref: str) -> str | None:
    """Identify the component owning a local pointer, including subpaths."""
    from urllib.parse import unquote

    if not ref.startswith("#/"):
        return None
    parts = unquote(ref[2:]).split("/")
    if len(parts) < 3 or parts[:2] != ["components", "schemas"]:
        return None
    return parts[2].replace("~1", "/").replace("~0", "~")


def _operation_contract(
    path_item: dict[str, Any], operation: dict[str, Any], spec: dict[str, Any]
) -> dict[str, Any]:
    """Include path-level parameters and inherited security in the digest.

    Preserve their raw definitions rather than pretending to resolve all
    OpenAPI override semantics. Include security scheme definitions explicitly:
    Security Requirement Objects name schemes without a JSON reference.
    """
    security = operation.get("security", spec.get("security", []))
    schemes = spec.get("components", {}).get("securitySchemes", {})
    names = {
        name for requirement in security if isinstance(requirement, dict)
        for name in requirement
    } if isinstance(security, list) else set()
    return {
        "operation": operation,
        "path_parameters": path_item.get("parameters", []),
        "effective_security": security,
        "security_schemes": {name: schemes[name] for name in sorted(names)
                             if name in schemes},
        "undefined_security_schemes": sorted(names.difference(schemes)),
        "servers": operation.get("servers", path_item.get("servers", spec.get("servers", []))),
    }


def _component_usage(
    path_item: dict[str, Any], operation: dict[str, Any], spec: dict[str, Any]
) -> dict[str, list[str]]:
    sections = {
        "request": operation.get("requestBody"),
        "response": operation.get("responses"),
        "parameters": [path_item.get("parameters"), operation.get("parameters")],
        "callbacks": operation.get("callbacks"),
    }
    usage: dict[str, set[str]] = defaultdict(set)
    for role, value in sections.items():
        for ref in _reachable_refs(value, spec):
            component = _component_id(ref)
            if component is not None:
                usage[component].add(role)
    return {component: sorted(roles) for component, roles in sorted(usage.items())}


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
    component_uses: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (path, method), indices in schema_paths.items():
        path_item = paths.get(path, {})
        operation = path_item.get(method)
        for index in indices:
            row = rows[index]
            if len(indices) != 1:
                row["schema_mapping"] = "ambiguous"
            elif not isinstance(operation, dict):
                row["schema_mapping"] = "missing"
            else:
                row["schema_mapping"] = "mapped"
                contract = _operation_contract(path_item, operation, spec)
                fingerprint = _fingerprint(contract, spec)
                row["schema_refs"] = fingerprint["refs"]
                row["contract_fingerprint"] = fingerprint
                row["published_operation_id"] = operation.get("operationId")
                row["undefined_security_schemes"] = contract["undefined_security_schemes"]
                usage = _component_usage(path_item, operation, spec)
                for component in sorted({c for ref in fingerprint["refs"]
                                         if (c := _component_id(ref)) is not None}):
                    component_uses[component].append({
                        "route_index": index,
                        "method": row["method"],
                        "path": row["path"],
                        "operation_id": row["published_operation_id"],
                        "handler": row["endpoint"],
                        "roles": usage.get(component, ["other"]),
                    })

    schemas = spec.get("components", {}).get("schemas", {})
    titles: dict[str, list[str]] = defaultdict(list)
    for component_id, schema in sorted(schemas.items()):
        title = schema.get("title") if isinstance(schema, dict) else None
        if isinstance(title, str):
            titles[title].append(component_id)

    lineage = []
    for component_id, schema in sorted(schemas.items()):
        fingerprint = _fingerprint(schema, spec)
        lineage.append({
            "component_id": component_id,
            "title": schema.get("title") if isinstance(schema, dict) else None,
            "ref": "#/components/schemas/" + _pointer_token(component_id),
            "fingerprint": fingerprint,
            "mounted_operation_uses": component_uses.get(component_id, []),
            "consumer_evidence": "not_assessed",
            "definition_owner_evidence": "not_assessed",
        })

    return {
        "inventory_format_version": 2,
        "openapi_sha256": _canonical_sha256(spec),
        "schema_lineage": lineage,
        "unresolved_reference_routes": [
            index for index, row in enumerate(rows)
            if row.get("contract_fingerprint", {}).get("unresolved_refs")
            or row.get("undefined_security_schemes")
        ],
        "unresolved_reference_components": [
            item["component_id"] for item in lineage
            if item["fingerprint"]["unresolved_refs"]
        ],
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
        "unresolved_reference_routes",
        "unresolved_reference_components",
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
