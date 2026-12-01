"""Canonical read-only generative presentation data validation.

Shared by ChatRuntime and transport projections. No provider selection,
network access, persistence, or action execution occurs here.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


# Match ECMAScript String.prototype.trim() for chart metadata. Python's default
# strip() disagrees on U+FEFF and on certain C0/NEL control characters.
_CHART_JS_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f"
    "\u205f\u3000\ufeff"
)


def _trim_chart_text(value: str) -> str:
    """Apply the host's exact JavaScript trim whitespace set."""
    return value.strip(_CHART_JS_WHITESPACE)



def contains_revocable_code_artifact(value: Any, *, _depth: int = 0) -> bool:
    """Detect revocable source bytes inside nested presentation metadata.

    This single predicate governs both transcript retention and the durable
    AG-UI journal. Unreasonably deep structures fail closed. It never grants
    authorization to render, execute, or replay code.
    """
    if _depth > 12:
        return True
    if isinstance(value, Mapping):
        if value.get("component_type") == "code.artifact":
            return True
        return any(
            contains_revocable_code_artifact(item, _depth=_depth + 1)
            for item in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(
            contains_revocable_code_artifact(item, _depth=_depth + 1)
            for item in value
        )
    return False


def redact_revocable_code_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Withhold revocable artifacts when exposing a saved conversation DTO.

    Authorization for an owned transcript is not renewed authorization for
    source-bearing code. Retain safe unrelated metadata, not persisted source.
    """
    if metadata.get("component_type") == "code.artifact":
        return {}
    return {
        key: value for key, value in metadata.items()
        if not contains_revocable_code_artifact(value)
    }


# One host-enforced component vocabulary. Card Studio proposals can only name
# safe subsets of these existing types; they cannot register a new renderer.
PRESENTATION_COMPONENT_TYPES = frozenset({
    "weather.observation", "weather.comparison", "planner.task_list",
    "time.observation", "date.observation", "time.stopwatch",
    "surface.composition", "search.results", "data.table",
    "chart.bar", "code.artifact", "document.artifact",
})
# Template admission is deliberately narrower than the renderer vocabulary.
# New renderers may expose actions or live state; require explicit review before
# admitting them to the read-only Card Studio contract.
CARD_TEMPLATE_COMPONENT_TYPES = frozenset({
    "weather.observation", "weather.comparison", "planner.task_list",
    "time.observation", "date.observation", "search.results",
    "data.table", "chart.bar",
}) & PRESENTATION_COMPONENT_TYPES


def is_public_source_url(url: Any) -> bool:
    """Existing DNS-only source-link admission shared by read-only surfaces."""
    import re
    from urllib.parse import urlsplit

    if (
        not isinstance(url, str) or not 1 <= len(url) <= 1200
        or any(ch.isspace() or ord(ch) < 32 or ch == chr(92) for ch in url)
    ):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (
            parsed.scheme not in ("http", "https")
            or not host or not parsed.netloc or parsed.username is not None
            or parsed.password is not None or parsed.port == 0
            or host.lower() == "localhost"
            or host.lower().endswith((".localhost", ".local", ".internal"))
        ):
            return False
        # Require a DNS hostname, not a numeric/alternate IP
        # notation that Python and browser URL parsers may interpret
        # differently (hex, octal, shortened, or IPv6 addresses).
        # Public IP links are intentionally omitted from UI.
        if parsed.fragment:
            return False
        labels = host.split(".")
        if (
            len(labels) < 2
            or any(
                not label or len(label) > 63
                or label.startswith("-") or label.endswith("-")
                or not re.fullmatch(r"[a-zA-Z0-9-]+", label)
                for label in labels
            )
            or not any(ch.isalpha() for ch in labels[-1])
        ):
            return False
    except ValueError:
        return False
    return True


def validate_presentation(raw: Any) -> dict[str, Any] | None:
    """Allow only bounded, JSON-native, evidence-referenced UI envelopes.

    The canonical runtime verifies tool authorization separately; this contract
    validates and minimizes UI data without granting execution authority.
    """
    import json

    if not isinstance(raw, Mapping):
        return None
    allowed = {
        "schema_version", "presentation_id", "component_type",
        "data", "evidence_ref", "correlation_id", "display",
    }
    if set(raw) - allowed or raw.get("schema_version") != 1 or type(raw.get("schema_version")) is not int:
        return None
    component_type = raw.get("component_type")
    if not isinstance(component_type, str) or component_type not in PRESENTATION_COMPONENT_TYPES:
        return None
    for key in ("presentation_id", "evidence_ref"):
        value = raw.get(key)
        if not isinstance(value, str) or not 1 <= len(value) <= 160:
            return None
    correlation = raw.get("correlation_id")
    if correlation is not None and (not isinstance(correlation, str) or len(correlation) > 160):
        return None
    display = raw.get("display")
    if display is not None and (
        not isinstance(display, dict)
        or set(display) != {"density"}
        or display.get("density") not in ("compact", "comfortable")
    ):
        return None
    data = raw.get("data")
    if not isinstance(data, (dict, list)):
        return None
    if component_type == "surface.composition":
        # First compositional slice: arrange existing trusted presentation
        # envelopes without creating another source of data or action authority.
        if not isinstance(data, dict) or set(data) not in ({"layout", "items"}, {"layout", "items", "evidence_refs"}):
            return None
        if data["layout"] not in ("stack", "grid"):
            return None
        items = data["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 6:
            return None
        manifest = data.get("evidence_refs")
        if manifest is not None and (
            not isinstance(manifest, list) or not 1 <= len(manifest) <= 6
            or any(not isinstance(ref, str) or not 1 <= len(ref) <= 160 for ref in manifest)
            or len(set(manifest)) != len(manifest)
        ):
            return None
        safe_items = []
        for item in items:
            if not isinstance(item, Mapping) or item.get("component_type") == "surface.composition":
                return None
            # Children must share the parent's authorized evidence reference.
            if manifest is None and item.get("evidence_ref") != raw["evidence_ref"]:
                return None
            if manifest is not None and item.get("evidence_ref") not in manifest:
                return None
            child = validate_presentation(item)
            if child is None:
                return None
            safe_items.append(child)
        if manifest is not None and set(manifest) != {part["evidence_ref"] for part in safe_items}:
            return None
        safe = {key: value for key, value in raw.items() if key != "data"}
        safe["data"] = {"layout": data["layout"], "items": safe_items}
        if manifest is not None:
            safe["data"]["evidence_refs"] = manifest
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "date.observation":
        if not isinstance(data, dict):
            return None
        from datetime import date

        value = data.get("formatted")
        timezone = data.get("timezone")
        if not isinstance(value, str) or len(value) != 10:
            return None
        try:
            if date.fromisoformat(value).isoformat() != value:
                return None
        except ValueError:
            return None
        if timezone is not None and (
            not isinstance(timezone, str) or not 1 <= len(timezone) <= 100
        ):
            return None
        safe = {key: val for key, val in raw.items() if key != "data"}
        safe["data"] = {"formatted": value}
        if timezone:
            safe["data"]["timezone"] = timezone
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "time.observation":
        if not isinstance(data, dict):
            return None
        # Render only verified, already formatted observation values. Never infer
        # a timezone, convert clocks, or synthesize a live time in the UI.
        value = data.get("formatted") or data.get("value") or data.get("time")
        timezone = data.get("timezone") or data.get("resolved_timezone")
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 160:
            return None
        if timezone is not None and (not isinstance(timezone, str) or len(timezone) > 100):
            return None
        safe = {key: val for key, val in raw.items() if key != "data"}
        safe["data"] = {"formatted": value.strip()}
        if timezone:
            safe["data"]["timezone"] = timezone
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "time.stopwatch":
        if not isinstance(data, dict):
            return None
        allowed_fields = {
            "id", "name", "running", "paused",
            "elapsed_ms", "last_updated_at", "pin_requested",
        }
        if set(data) - allowed_fields:
            return None
        running = data.get("running")
        paused = data.get("paused")
        elapsed_ms = data.get("elapsed_ms")
        last_updated_at = data.get("last_updated_at")
        sw_id = data.get("id")
        sw_name = data.get("name")
        pin_requested = data.get("pin_requested")
        if type(running) is not bool or type(paused) is not bool:
            return None
        if type(elapsed_ms) not in (int, float) or elapsed_ms < 0:
            return None
        if last_updated_at is not None and (
            not isinstance(last_updated_at, str) or len(last_updated_at) > 80
        ):
            return None
        if sw_id is not None and (not isinstance(sw_id, str) or not 1 <= len(sw_id) <= 80):
            return None
        if sw_name is not None and (not isinstance(sw_name, str) or not 1 <= len(sw_name) <= 120):
            return None
        if pin_requested is not None and type(pin_requested) is not bool:
            return None
        safe = {key: val for key, val in raw.items() if key != "data"}
        safe["data"] = {
            "id": sw_id or "default",
            "name": sw_name or "Stopwatch",
            "running": running,
            "paused": paused,
            "elapsed_ms": int(elapsed_ms),
            "last_updated_at": last_updated_at,
        }
        if pin_requested:
            safe["data"]["pin_requested"] = True
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "chart.bar":
        # Numerical observations come from runtime-authorized evidence, not
        # text guessed by the UI. A bar chart is read-only and nonnegative.
        import math
        if not isinstance(data, dict) or set(data) not in (
            {"title", "x_label", "y_label", "points"},
            {"title", "x_label", "y_label", "unit", "points"},
        ):
            return None
        for field in ("title", "x_label", "y_label"):
            value = data[field]
            if not isinstance(value, str) or not 1 <= sum(2 if ord(ch) > 0xFFFF else 1 for ch in _trim_chart_text(value)) <= 160:
                return None
        unit = data.get("unit")
        if unit is not None and (not isinstance(unit, str) or sum(2 if ord(ch) > 0xFFFF else 1 for ch in unit) > 32):
            return None
        points = data["points"]
        if not isinstance(points, list) or not 1 <= len(points) <= 20:
            return None
        safe_points = []
        seen = set()
        for point in points:
            if not isinstance(point, dict) or set(point) != {"label", "value"}:
                return None
            label, number = point["label"], point["value"]
            if (not isinstance(label, str) or not 1 <= sum(2 if ord(ch) > 0xFFFF else 1 for ch in _trim_chart_text(label)) <= 80
                or _trim_chart_text(label) in seen or type(number) not in (int, float)
                or not 0 <= number <= 1_000_000_000 or not math.isfinite(number)):
                return None
            seen.add(_trim_chart_text(label))
            safe_points.append({"label": _trim_chart_text(label), "value": number})
        safe = {key: value for key, value in raw.items() if key != "data"}
        safe["data"] = {key: _trim_chart_text(data[key]) for key in ("title", "x_label", "y_label")}
        if unit is not None:
            safe["data"]["unit"] = unit
        safe["data"]["points"] = safe_points
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "document.artifact":
        # A historical creation receipt, NOT permission to read the file.
        # No content, URL, storage key, principal or action is admissible.
        import re
        from uuid import UUID

        if not isinstance(data, dict) or set(data) != {
            "artifact_id", "filename", "mime_type", "size_bytes", "sha256",
        }:
            return None
        artifact_id = data["artifact_id"]
        if not isinstance(artifact_id, str) or len(artifact_id) != 36:
            return None
        try:
            if str(UUID(artifact_id)) != artifact_id:
                return None
        except ValueError:
            return None
        if (
            raw["evidence_ref"] != artifact_id
            or raw["presentation_id"] != f"generated-text:{artifact_id}"
            or data["filename"] != "generated.txt"
            or data["mime_type"] != "text/plain"
            or type(data["size_bytes"]) is not int
            or not 1 <= data["size_bytes"] <= 65536
            or not isinstance(data["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", data["sha256"])
        ):
            return None
        return {**raw, "data": dict(data)}
    if component_type == "code.artifact":
        # This is display-only source text, never executable code.
        import re
        if not isinstance(data, dict) or set(data) != {"filename", "language", "code"}:
            return None
        filename, language, code = data["filename"], data["language"], data["code"]
        if (not isinstance(filename, str) or not 1 <= sum(2 if ord(ch) > 0xFFFF else 1 for ch in filename) <= 160
            or any(ord(ch) < 33 or ch in ("/", "\\") for ch in filename)
            or filename in (".", "..")
            or not isinstance(language, str)
            or not re.fullmatch(r"[a-z][a-z0-9_+.-]{0,31}", language)
            or not isinstance(code, str)
            or not 1 <= sum(2 if ord(ch) > 0xFFFF else 1 for ch in code) <= 12000
            or any(ord(ch) < 32 and ch not in "\n\r\t" for ch in code)):
            return None
        safe = {key: value for key, value in raw.items() if key != "data"}
        safe["data"] = {"filename": filename, "language": language, "code": code}
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "data.table":
        # Read-only structured facts; the runtime must establish source authority
        # before this validator is called. No model-authored links or actions.
        import re

        if not isinstance(data, dict) or set(data) not in (
            {"columns", "rows"}, {"title", "columns", "rows"}
        ):
            return None
        title = data.get("title")
        if title is not None and (
            not isinstance(title, str) or not 1 <= len(title.strip()) <= 160
        ):
            return None
        columns = data["columns"]
        rows = data["rows"]
        if (
            not isinstance(columns, list) or not 1 <= len(columns) <= 6
            or not isinstance(rows, list) or not 1 <= len(rows) <= 20
        ):
            return None
        safe_columns: list[dict[str, str]] = []
        for column in columns:
            if not isinstance(column, Mapping) or set(column) != {"key", "label"}:
                return None
            key, label = column["key"], column["label"]
            if (
                not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key)
                or not isinstance(label, str) or not 1 <= len(label.strip()) <= 80
            ):
                return None
            safe_columns.append({"key": key, "label": label.strip()})
        keys = [column["key"] for column in safe_columns]
        if len(keys) != len(set(keys)):
            return None
        safe_rows: list[dict[str, str | None]] = []
        for row in rows:
            if not isinstance(row, Mapping) or set(row) != set(keys):
                return None
            safe_row: dict[str, str | None] = {}
            for key in keys:
                value = row[key]
                if value is not None and (
                    not isinstance(value, str) or sum(2 if ord(character) > 0xFFFF else 1 for character in value) > 240
                    or any(ord(character) < 32 for character in value)
                ):
                    return None
                safe_row[key] = value
            safe_rows.append(safe_row)
        safe = {key: value for key, value in raw.items() if key != "data"}
        safe_data: dict[str, Any] = {"columns": safe_columns, "rows": safe_rows}
        if title is not None:
            safe_data["title"] = title.strip()
        safe["data"] = safe_data
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "search.results":
        # Search results are extracted only from authorized source receipts by
        # ChatRuntime. Do not accept model-authored HTML, URLs, or claims here.
        if not isinstance(data, dict) or set(data) != {"results"}:
            return None
        entries = data["results"]
        if not isinstance(entries, list) or not 1 <= len(entries) <= 5:
            return None
        clean = []
        seen_urls: set[str] = set()
        for entry in entries:
            if not isinstance(entry, Mapping) or set(entry) - {
                "url", "title", "snippet", "published_at"
            }:
                return None
            url, snippet = entry.get("url"), entry.get("snippet")
            if (
                not isinstance(snippet, str)
                or not 1 <= len(snippet.strip()) <= 600
            ):
                return None
            if not is_public_source_url(url):
                return None
            if url in seen_urls:
                return None
            seen_urls.add(url)
            item = {"url": url, "snippet": snippet.strip()}
            for field, maximum in (("title", 200), ("published_at", 80)):
                if field in entry:
                    value = entry[field]
                    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
                        return None
                    item[field] = value.strip()
            clean.append(item)
        safe = {key: value for key, value in raw.items() if key != "data"}
        safe["data"] = {"results": clean}
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if component_type == "planner.task_list":
        if not isinstance(data, dict):
            return None
        items = data.get("tasks")
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            return None
        statuses = {"todo", "in_progress", "completed", "cancelled"}
        safe_tasks = []
        for item in items:
            if not isinstance(item, dict):
                return None
            task_id, title, status = (item.get(key) for key in ("id", "title", "status"))
            if not isinstance(task_id, str) or not 1 <= len(task_id) <= 160:
                return None
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 240:
                return None
            if not isinstance(status, str) or status not in statuses:
                return None
            safe_tasks.append({"id": task_id, "title": title.strip(), "status": status})
        safe = {key: value for key, value in raw.items() if key != "data"}
        safe["data"] = {"tasks": safe_tasks}
        try:
            encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError):
            return None
        return safe if len(encoded.encode("utf-8")) <= 32768 else None
    if raw["component_type"] == "weather.comparison" and (
        not isinstance(data, list) or not 2 <= len(data) <= 5
    ):
        return None
    if raw["component_type"] == "weather.observation" and not isinstance(data, dict):
        return None
    def weather_observation(item: Any) -> bool:
        if not isinstance(item, Mapping):
            return False
        location = item.get("location")
        if not isinstance(location, str) or not 1 <= len(location.strip()) <= 160:
            return False
        # Source-reported words may be displayed, never converted to WMO
        # weather codes, fabricated icons, or extra meteorological evidence.
        descriptions = [
            item[key].strip() for key in ("conditions", "condition")
            if key in item and isinstance(item[key], str)
        ]
        if any(
            key in item and (
                not isinstance(item[key], str)
                or not 1 <= len(item[key].strip()) <= 120
            )
            for key in ("conditions", "condition")
        ) or len({value.casefold() for value in descriptions}) > 1:
            return False
        temperatures = [
            item.get(key) for key in ("temperature_f", "temperatureF")
            if key in item
        ]
        # A unitless generic temperature must not be relabeled Fahrenheit.
        if not temperatures:
            generic = item.get("temperature")
            if not (isinstance(generic, str) and generic.strip().lower().endswith("f")):
                return False
            temperatures = [generic]
        import re
        values: list[float] = []
        for temperature in temperatures:
            if type(temperature) in (int, float):
                value = float(temperature)
            elif isinstance(temperature, str) and re.fullmatch(
                r"-?\d+(?:\.\d+)?\s*(?:°\s*F)?", temperature.strip(),
                flags=re.IGNORECASE,
            ):
                value = float(re.match(r"-?\d+(?:\.\d+)?", temperature.strip()).group())
            else:
                return False
            if not -150 <= value <= 150:
                return False
            values.append(value)
        return bool(values) and max(values) - min(values) <= 0.15

    observations = data if isinstance(data, list) else [data]
    if not all(weather_observation(item) for item in observations):
        return None
    # Never expose arbitrary tool payload fields (tokens, debug internals,
    # request arguments, personal data) through a presentation renderer.
    allowed_weather_fields = frozenset({
        "location", "temperature_f", "temperatureF", "temperature",
        "high_f", "low_f", "high", "low", "humidity",
        "wind_speed_mph", "windMph", "precipitation_probability",
        "weather_code", "weatherCode", "observed_at", "timezone",
        "provider", "source_url", "conditions", "condition",
    })
    safe_observations = [
        {key: value for key, value in item.items() if key in allowed_weather_fields}
        for item in observations
    ]
    safe = {
        key: value for key, value in raw.items() if key != "data"
    }
    safe["data"] = (
        safe_observations if component_type == "weather.comparison"
        else safe_observations[0]
    )
    try:
        encoded = json.dumps(safe, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError):
        return None
    if len(encoded.encode("utf-8")) > 32768:
        return None
    return safe



def compose_authorized_surface(
    *,
    presentation_id: str,
    evidence_ref: str,
    authorized_parts: list[dict[str, Any]],
    proposed_layout: Any,
    correlation_id: str | None = None,
    authorized_evidence_refs: list[str] | None = None,
) -> dict[str, Any] | None:
    """Admit a presentation plan using only runtime-verified parts.

    An LLM may suggest a layout and ordered part identifiers, but is never
    trusted to supply component props, evidence values, actions, or URLs.
    """
    if not isinstance(proposed_layout, Mapping) or set(proposed_layout) != {"layout", "part_ids"}:
        return None
    layout = proposed_layout["layout"]
    ids = proposed_layout["part_ids"]
    if layout not in ("stack", "grid") or not isinstance(ids, list):
        return None
    if not 1 <= len(ids) <= 6 or any(not isinstance(x, str) for x in ids):
        return None
    if len(set(ids)) != len(ids):
        return None
    permitted_refs = {evidence_ref} if authorized_evidence_refs is None else set(authorized_evidence_refs)
    if not permitted_refs or len(permitted_refs) > 6 or any(
        not isinstance(ref, str) or not 1 <= len(ref) <= 160 for ref in permitted_refs
    ):
        return None
    parts: dict[str, dict[str, Any]] = {}
    for raw in authorized_parts:
        verified = validate_presentation(raw)
        if verified is None or verified["component_type"] == "surface.composition":
            return None
        if verified["evidence_ref"] not in permitted_refs:
            return None
        key = verified["presentation_id"]
        if key in parts:
            return None
        parts[key] = verified
    if any(key not in parts for key in ids):
        return None
    envelope = {
        "schema_version": 1,
        "presentation_id": presentation_id,
        "component_type": "surface.composition",
        "evidence_ref": evidence_ref,
        "data": {"layout": layout, "items": [parts[key] for key in ids]},
    }
    if authorized_evidence_refs is not None:
        envelope["data"]["evidence_refs"] = list(dict.fromkeys(
            parts[key]["evidence_ref"] for key in ids
        ))
    if correlation_id is not None:
        envelope["correlation_id"] = correlation_id
    return validate_presentation(envelope)


def validate_card_template_draft(raw: Any) -> dict[str, Any] | None:
    """Admit an inert, bounded Card Studio layout draft.

    A draft names only host-rendered component types and their positions.
    It deliberately contains no evidence, source data, executable instructions,
    permissions, tenant identity, published revision, or network references.
    This is NOT authorization to persist, execute, publish or replay a card.
    Those operations belong to the canonical runtime and its scoped services.
    """
    import json
    import re

    if not isinstance(raw, Mapping):
        return None
    required = {
        "schema_version", "template_key", "title", "layout",
        "density", "interaction_mode", "slots",
    }
    if not required <= set(raw) or set(raw) - (required | {"description"}):
        return None
    if type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
        return None
    key = raw["template_key"]
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= 64
        or re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", key) is None
    ):
        return None
    title = raw["title"]
    if not isinstance(title, str):
        return None
    title = title.strip()
    if (
        not 1 <= len(title) <= 100
        or any(ord(character) < 32 or ord(character) == 127 or character in "<>" for character in title)
    ):
        return None
    if raw["layout"] not in ("stack", "grid"):
        return None
    if raw["density"] not in ("compact", "comfortable"):
        return None
    if raw["interaction_mode"] != "read_only":
        return None
    slots = raw["slots"]
    if not isinstance(slots, list) or not 1 <= len(slots) <= 6:
        return None
    seen: set[str] = set()
    safe_slots: list[dict[str, str]] = []
    for slot in slots:
        if not isinstance(slot, Mapping) or set(slot) != {"slot_id", "component_type"}:
            return None
        slot_id, component = slot["slot_id"], slot["component_type"]
        if (
            not isinstance(slot_id, str)
            or len(slot_id) > 32
            or re.fullmatch(r"[a-z][a-z0-9_]*", slot_id) is None
            or slot_id in seen
            or not isinstance(component, str)
            or component not in CARD_TEMPLATE_COMPONENT_TYPES
        ):
            return None
        seen.add(slot_id)
        safe_slots.append({"slot_id": slot_id, "component_type": component})
    normalized: dict[str, Any] = {
        "schema_version": 1,
        "template_key": key,
        "title": title,
        "layout": raw["layout"],
        "density": raw["density"],
        "interaction_mode": "read_only",
        "slots": safe_slots,
    }
    if "description" in raw:
        description = raw["description"]
        if not isinstance(description, str):
            return None
        description = description.strip()
        if (
            not 1 <= len(description) <= 240
            or any(ord(character) < 32 or ord(character) == 127 or character in "<>" for character in description)
        ):
            return None
        normalized["description"] = description
    try:
        encoded = json.dumps(normalized, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized if len(encoded.encode("utf-8")) <= 4096 else None


def built_in_card_template_catalog() -> list[dict[str, Any]]:
    """Project immutable system seed descriptions from the host's real types.

    These are inert templates, not a persisted or healthy card inventory.
    Each call returns fresh definitions so callers cannot mutate a global seed.
    """
    catalog: list[dict[str, Any]] = []
    for component in sorted(CARD_TEMPLATE_COMPONENT_TYPES):
        definition = validate_card_template_draft({
            "schema_version": 1,
            "template_key": "system-" + component.replace(".", "-").replace("_", "-"),
            "title": component.replace(".", " ").title(),
            "layout": "stack",
            "density": "comfortable",
            "interaction_mode": "read_only",
            "slots": [{"slot_id": "primary", "component_type": component}],
        })
        if definition is None:
            raise RuntimeError("Canonical system card definition is invalid")
        catalog.append({
            "origin": "system",
            "editable": False,
            "definition": definition,
        })
    return catalog


def compose_card_template_with_verified_parts(
    *,
    template: Any,
    authorized_parts_by_slot: Any,
    presentation_id: str,
    evidence_ref: str,
    correlation_id: str | None = None,
    authorized_evidence_refs: list[str] | None = None,
) -> dict[str, Any] | None:
    """Bind an inert layout to runtime-authorized evidence only.

    Caller MUST supply parts already admitted through the original scoped
    execution plan/receipt. This helper checks shape, type, identity and
    evidence references, and delegates actual presentation admission to
    compose_authorized_surface; it cannot independently authorize sources.
    """
    definition = validate_card_template_draft(template)
    if definition is None or not isinstance(authorized_parts_by_slot, Mapping):
        return None
    slots = definition["slots"]
    if set(authorized_parts_by_slot) != {slot["slot_id"] for slot in slots}:
        return None
    parts = []
    for slot in slots:
        verified = validate_presentation(authorized_parts_by_slot[slot["slot_id"]])
        if verified is None or verified["component_type"] != slot["component_type"]:
            return None
        parts.append(verified)
    if len({part["presentation_id"] for part in parts}) != len(parts):
        return None
    return compose_authorized_surface(
        presentation_id=presentation_id,
        evidence_ref=evidence_ref,
        authorized_parts=parts,
        proposed_layout={
            "layout": definition["layout"],
            "part_ids": [part["presentation_id"] for part in parts],
        },
        correlation_id=correlation_id,
        authorized_evidence_refs=authorized_evidence_refs,
    )
