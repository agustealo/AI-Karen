"""Bounded job conditions over verified structured task output."""
from typing import Any, Dict, List, Optional


def validate_job_condition(value: Any, index: int, steps: List[Dict[str, Any]],
                           contracts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A bounded forward guard over a required boolean in an unconditional step."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"source_step", "field", "equals"}:
        raise ValueError(f"Job step {index + 1} has an invalid condition")
    source, field, expected = value["source_step"], value["field"], value["equals"]
    if (type(source) is not int or not 0 <= source < index or type(expected) is not bool
            or not isinstance(field, str) or not 1 <= len(field) <= 128
            or steps[source].get("when") is not None):
        raise ValueError(f"Job step {index + 1} must reference an earlier unconditional step")
    schema = (contracts[source] or {}).get("schema") or {}
    prop = (schema.get("properties") or {}).get(field) or {}
    if field not in (schema.get("required") or []) or not isinstance(prop, dict) or prop.get("type") != "boolean":
        raise ValueError(f"Job step {index + 1} requires a declared, required boolean output field")
    return dict(value)


def condition_matches(condition: Dict[str, Any], outputs: Dict[int, Dict[str, Any]]) -> bool:
    """Missing or non-boolean evidence is an error, never a false branch."""
    source = outputs.get(condition["source_step"])
    actual = source.get(condition["field"]) if source is not None else None
    if type(actual) is not bool:
        raise ValueError("Conditional source has no verified boolean output")
    return actual is condition["equals"]
