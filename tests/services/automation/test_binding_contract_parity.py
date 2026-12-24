"""KAS-02D: the visual binding editor must mirror the canonical backend contract.

The advisory editor checks in ``JobWorkflowCanvas.tsx`` intentionally duplicate
rules that ``job_bindings.py`` owns; JobService revalidates every binding at
save time. Duplicated rules can drift: the editor would then accept what the
backend rejects, or block what the backend allows. This test pins the mirrored
frontend constants to the Python contract by reading the TypeScript source, so
drift fails in CI instead of in a user's browser.
"""

import re
from pathlib import Path

from ai_karen_engine.services.automation import job_bindings

REPO_ROOT = Path(__file__).resolve().parents[3]
CANVAS_PATH = (
    REPO_ROOT / "src" / "ui_launchers" / "Karen-AI-Theme"
    / "src" / "components" / "automation" / "JobWorkflowCanvas.tsx"
)


def _canvas_source() -> str:
    return CANVAS_PATH.read_text(encoding="utf-8")


def _match(pattern: str, source: str, description: str) -> "re.Match[str]":
    found = re.search(pattern, source)
    assert found, f"frontend binding contract drifted: {description} not found"
    return found


def test_step_input_limit_matches_backend():
    frontend = int(_match(
        r"export const MAX_STEP_INPUTS = (\d+);", _canvas_source(), "MAX_STEP_INPUTS",
    ).group(1))
    assert frontend == job_bindings.MAX_STEP_INPUTS


def test_supported_input_types_match_backend():
    listed = _match(
        r"const SUPPORTED_INPUT_TYPES = new Set\(\[([^\]]*)\]\);",
        _canvas_source(), "SUPPORTED_INPUT_TYPES",
    )
    frontend = set(re.findall(r'"([^"]+)"', listed.group(1)))
    assert frontend == set(job_bindings.SUPPORTED_TYPES)


def test_builtin_field_types_match_backend():
    mapping = _match(
        r"const BINDING_FIELD_TYPES: Record<string, string> = \{([^}]*)\};",
        _canvas_source(), "BINDING_FIELD_TYPES",
    )
    frontend = dict(re.findall(r'(\w+): "(\w+)"', mapping.group(1)))
    backend = {
        field: value for field, value in job_bindings.BUILTIN_FIELDS.items()
        if field != "structured"
    }
    assert frontend == backend


def test_input_name_pattern_and_limit_match_backend():
    source = _canvas_source()
    pattern = _match(r"const INPUT_NAME_PATTERN = /(.+?)/;", source, "INPUT_NAME_PATTERN").group(1)
    name_field = job_bindings.StepInput.model_fields["name"]
    assert pattern == name_field.pattern
    frontend_limit = int(_match(r"input.name.length > (\d+)", source, "name length check").group(1))
    assert frontend_limit == name_field.max_length


def test_structured_path_length_matches_backend():
    frontend_limit = int(_match(
        r"source.path.length > (\d+)", _canvas_source(), "structured path length check",
    ).group(1))
    assert frontend_limit == job_bindings.BindingSource.model_fields["path"].max_length
