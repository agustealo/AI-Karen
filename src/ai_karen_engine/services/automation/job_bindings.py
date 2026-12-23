"""Typed inputs for job steps (KAS-02).

A step may consume named values produced by an earlier step. Bindings are
validated when the job is saved and resolved from the in-memory runtime result
before the consuming step is dispatched. Only provenance receipts (hashes and
sizes) are persisted; raw values stay in memory. No new executor or schema
authority is introduced.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

MAX_STEP_INPUTS = 8
MAX_BINDING_BYTES = 8 * 1024
MAX_TOTAL_BINDING_BYTES = 16 * 1024
SUPPORTED_TYPES = frozenset({"string", "number", "boolean", "object", "array"})
BUILTIN_FIELDS = {
    "answer": "string",
    "sources": "array",
    "citations": "array",
    "structured": "structured",
}


class JobBindingError(ValueError):
    """A step input declaration or a resolved value is invalid."""


class BindingSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    step: StrictInt = Field(..., ge=0)
    field: str = Field(..., min_length=1, max_length=32)
    path: Optional[str] = Field(None, max_length=256)


class StepInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    type: str = Field(..., min_length=1, max_length=16)
    source: BindingSource
    required: StrictBool = True

    @model_validator(mode="after")
    def _supported(self) -> "StepInput":
        if self.type not in SUPPORTED_TYPES:
            raise ValueError(f"Unsupported input type: {self.type}")
        if self.source.field not in BUILTIN_FIELDS:
            raise ValueError(f"Unsupported source field: {self.source.field}")
        if self.source.field == "structured" and not self.source.path:
            raise ValueError("Structured bindings require a path")
        if self.source.field != "structured" and self.source.path:
            raise ValueError("Only structured bindings accept a path")
        return self


def _schema_type(schema: Any) -> Optional[str]:
    if not isinstance(schema, dict):
        return None
    value = schema.get("type")
    return value if isinstance(value, str) else None


def _schema_at_path(schema: Any, path: str) -> Optional[dict]:
    current = schema
    for part in path.split("."):
        if not part:
            return None
        if part.isdigit():
            current = (current or {}).get("items")
        else:
            current = ((current or {}).get("properties") or {}).get(part)
        if not isinstance(current, dict):
            return None
    return current


def _normalize_type(value_type: str) -> str:
    return "number" if value_type == "integer" else value_type


def normalize_step_inputs(
    raw_inputs: Any, *, step_index: int,
    step_contracts: list[Mapping[str, Any]],
) -> list[dict]:
    """Validate and canonicalize a saved job step's input declarations."""
    if raw_inputs is None:
        return []
    if not isinstance(raw_inputs, list):
        raise JobBindingError(f"Job step {step_index + 1} inputs must be a list")
    if len(raw_inputs) > MAX_STEP_INPUTS:
        raise JobBindingError(
            f"Job step {step_index + 1} exceeds {MAX_STEP_INPUTS} input bindings"
        )
    normalized: list[dict] = []
    names: set[str] = set()
    for raw in raw_inputs:
        try:
            binding = StepInput.model_validate(raw)
        except ValueError as exc:
            raise JobBindingError(
                f"Job step {step_index + 1} has an invalid input binding: {exc}"
            ) from exc
        if binding.name in names:
            raise JobBindingError(
                f"Job step {step_index + 1} repeats the input name {binding.name!r}"
            )
        names.add(binding.name)
        if binding.source.step >= step_index:
            raise JobBindingError(
                f"Job step {step_index + 1} input {binding.name!r} must reference "
                "an earlier step"
            )
        if binding.source.field == "structured":
            contract = step_contracts[binding.source.step] if binding.source.step < len(step_contracts) else {}
            schema = (contract or {}).get("schema")
            target = _schema_at_path(schema, binding.source.path or "")
            target_type = _normalize_type(_schema_type(target) or "")
            if target is None or not target_type:
                raise JobBindingError(
                    f"Job step {step_index + 1} input {binding.name!r} path "
                    f"{binding.source.path!r} is not declared by the source contract"
                )
            if target_type != binding.type:
                raise JobBindingError(
                    f"Job step {step_index + 1} input {binding.name!r} type "
                    f"{binding.type!r} does not match source schema type {target_type!r}"
                )
        else:
            expected = BUILTIN_FIELDS[binding.source.field]
            if expected != binding.type:
                raise JobBindingError(
                    f"Job step {step_index + 1} input {binding.name!r} of field "
                    f"{binding.source.field!r} must be {expected!r}"
                )
        normalized.append(binding.model_dump(exclude_none=True))
    return normalized


def _value_for_field(result: Any, field: str, path: Optional[str]) -> Any:
    if field == "answer":
        return getattr(result, "answer", None)
    if field in {"sources", "citations"}:
        items = getattr(result, field, None) or []
        return [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else item
            for item in items
        ]
    if field == "structured":
        content = getattr(result, "structured_content", None)
        current = content
        for part in (path or "").split("."):
            if not part:
                return None
            if isinstance(current, list) and part.isdigit():
                index = int(part)
                if index >= len(current):
                    return None
                current = current[index]
            elif isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None
        return current
    return None


def _type_matches(value: Any, declared: str) -> bool:
    if declared == "string":
        return isinstance(value, str)
    if declared == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared == "boolean":
        return isinstance(value, bool)
    if declared == "array":
        return isinstance(value, list)
    if declared == "object":
        return isinstance(value, dict)
    return False


def canonical_binding(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def resolve_step_inputs(
    inputs: list[Mapping[str, Any]], *, results: Mapping[int, Any],
    accepted_steps: set[int],
) -> tuple[dict[str, Any], list[dict]]:
    """Resolve bindings from earlier runtime results; never invent a value."""
    resolved: dict[str, Any] = {}
    receipts: list[dict] = []
    total_bytes = 0
    for binding in inputs or []:
        name = str(binding.get("name") or "")
        source = binding.get("source") or {}
        source_step = int(source.get("step", -1))
        field = str(source.get("field") or "")
        path = source.get("path")
        required = bool(binding.get("required", True))
        declared = str(binding.get("type") or "")
        if source_step not in results or source_step not in accepted_steps:
            if required:
                raise JobBindingError(
                    f"Required input {name!r} has no accepted output from step {source_step + 1}"
                )
            continue
        value = _value_for_field(results[source_step], field, path)
        if value is None or value == "" or value == []:
            if required:
                raise JobBindingError(
                    f"Required input {name!r} is missing from step {source_step + 1}"
                )
            continue
        if not _type_matches(value, declared):
            raise JobBindingError(
                f"Input {name!r} resolved to {type(value).__name__}, expected {declared}"
            )
        encoded = canonical_binding(value)
        size = len(encoded.encode("utf-8"))
        if size > MAX_BINDING_BYTES:
            raise JobBindingError(f"Input {name!r} exceeds {MAX_BINDING_BYTES} bytes")
        total_bytes += size
        if total_bytes > MAX_TOTAL_BINDING_BYTES:
            raise JobBindingError("Resolved step inputs exceed the total size bound")
        resolved[name] = value
        receipts.append({
            "name": name,
            "source_step": source_step,
            "field": field,
            **({"path": path} if path else {}),
            "type": declared,
            "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            "bytes": size,
            "required": required,
        })
    return resolved, receipts


__all__ = [
    "MAX_STEP_INPUTS",
    "MAX_BINDING_BYTES",
    "MAX_TOTAL_BINDING_BYTES",
    "JobBindingError",
    "StepInput",
    "BindingSource",
    "normalize_step_inputs",
    "resolve_step_inputs",
    "canonical_binding",
]
