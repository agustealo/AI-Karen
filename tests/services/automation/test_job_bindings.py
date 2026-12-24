"""KAS-02 typed step input and binding resolution tests."""

from types import SimpleNamespace

import pytest

from ai_karen_engine.services.automation.job_bindings import (
    JobBindingError,
    normalize_step_inputs,
    resolve_step_inputs,
)

_CONTRACT = {
    "version": "structured-output.v1",
    "schema": {
        "type": "object",
        "properties": {
            "evidence": {"type": "array"},
            "summary": {"type": "string"},
        },
        "required": ["evidence"],
    },
}


def test_normalize_accepts_builtin_and_structured_bindings():
    builtin = normalize_step_inputs(
        [{"name": "evidence", "type": "string", "source": {"step": 0, "field": "answer"}}],
        step_index=1, step_contracts=[{}],
    )
    assert builtin == [{
        "name": "evidence", "type": "string",
        "source": {"step": 0, "field": "answer"}, "required": True,
    }]

    structured = normalize_step_inputs(
        [{
            "name": "sources", "type": "array",
            "source": {"step": 0, "field": "structured", "path": "evidence"},
        }],
        step_index=1, step_contracts=[_CONTRACT],
    )
    assert structured[0]["source"]["path"] == "evidence"


def test_normalize_rejects_forward_self_and_unknown_paths():
    with pytest.raises(JobBindingError, match="earlier step"):
        normalize_step_inputs(
            [{"name": "x", "type": "string", "source": {"step": 1, "field": "answer"}}],
            step_index=1, step_contracts=[{}, {}],
        )
    with pytest.raises(JobBindingError, match="declared by the source contract"):
        normalize_step_inputs(
            [{"name": "x", "type": "string",
              "source": {"step": 0, "field": "structured", "path": "missing"}}],
            step_index=1, step_contracts=[_CONTRACT],
        )
    with pytest.raises(JobBindingError, match="does not match source schema type"):
        normalize_step_inputs(
            [{"name": "x", "type": "string",
              "source": {"step": 0, "field": "structured", "path": "evidence"}}],
            step_index=1, step_contracts=[_CONTRACT],
        )


def test_resolve_uses_accepted_prior_outputs_and_hashes_values():
    result = SimpleNamespace(
        answer="Kingston headline",
        sources=[],
        citations=[SimpleNamespace(model_dump=lambda mode="json": {"url": "https://example.test/a"})],
        structured_content={"evidence": ["a", "b"]},
    )
    bound, receipts = resolve_step_inputs(
        [
            {"name": "text", "type": "string", "source": {"step": 0, "field": "answer"}},
            {"name": "citations", "type": "array", "source": {"step": 0, "field": "citations"}},
            {"name": "evidence", "type": "array",
             "source": {"step": 0, "field": "structured", "path": "evidence"}},
        ],
        results={0: result}, accepted_steps={0},
    )
    assert bound["text"] == "Kingston headline"
    assert bound["citations"] == [{"url": "https://example.test/a"}]
    assert bound["evidence"] == ["a", "b"]
    assert all(len(receipt["sha256"]) == 64 for receipt in receipts)
    assert [receipt["name"] for receipt in receipts] == ["text", "citations", "evidence"]


def test_resolve_fails_closed_for_missing_unaccepted_and_wrong_types():
    with pytest.raises(JobBindingError, match="no accepted output"):
        resolve_step_inputs(
            [{"name": "x", "type": "string", "source": {"step": 0, "field": "answer"}}],
            results={}, accepted_steps=set(),
        )
    with pytest.raises(JobBindingError, match="missing"):
        resolve_step_inputs(
            [{"name": "x", "type": "string",
              "source": {"step": 0, "field": "structured", "path": "summary"}}],
            results={0: SimpleNamespace(structured_content={})}, accepted_steps={0},
        )
    with pytest.raises(JobBindingError, match="expected array"):
        resolve_step_inputs(
            [{"name": "x", "type": "array", "source": {"step": 0, "field": "answer"}}],
            results={0: SimpleNamespace(answer="text")}, accepted_steps={0},
        )


def test_resolve_rejects_oversized_values():
    with pytest.raises(JobBindingError, match="exceeds"):
        resolve_step_inputs(
            [{"name": "x", "type": "string", "source": {"step": 0, "field": "answer"}}],
            results={0: SimpleNamespace(answer="x" * 9000)}, accepted_steps={0},
        )


def test_resolve_element_path_binds_first_item_when_present():
    # KAS-02D review coverage: a nested array-element path binds the first item
    # only when the runtime list actually has one, and the receipt carries the
    # full element path.
    result = SimpleNamespace(
        answer="text",
        sources=[],
        citations=[],
        structured_content={"evidence": ["first", "second"]},
    )
    bound, receipts = resolve_step_inputs(
        [{"name": "first_item", "type": "string",
          "source": {"step": 0, "field": "structured", "path": "evidence.0"}}],
        results={0: result}, accepted_steps={0},
    )
    assert bound["first_item"] == "first"
    assert receipts[0]["path"] == "evidence.0"
    assert receipts[0]["type"] == "string"


def test_required_element_path_fails_closed_on_empty_array():
    # An empty runtime array means the declared element does not exist: a
    # required binding stops the job instead of inventing a value.
    result = SimpleNamespace(
        answer="text",
        sources=[],
        citations=[],
        structured_content={"evidence": []},
    )
    with pytest.raises(JobBindingError, match="missing"):
        resolve_step_inputs(
            [{"name": "first_item", "type": "string", "required": True,
              "source": {"step": 0, "field": "structured", "path": "evidence.0"}}],
            results={0: result}, accepted_steps={0},
        )


def test_optional_missing_values_skip_without_failing():
    # Optional bindings degrade correctly when the declared value is absent
    # (empty lists, missing structured fields, blank answers); the same
    # situation stays fail-closed for required bindings.
    result = SimpleNamespace(
        answer="",
        sources=[],
        citations=[],
        structured_content={},
    )
    bound, receipts = resolve_step_inputs(
        [
            {"name": "optional_sources", "type": "array", "required": False,
             "source": {"step": 0, "field": "sources"}},
            {"name": "optional_refs", "type": "array", "required": False,
             "source": {"step": 0, "field": "citations"}},
            {"name": "optional_summary", "type": "string", "required": False,
             "source": {"step": 0, "field": "structured", "path": "summary"}},
        ],
        results={0: result}, accepted_steps={0},
    )
    assert bound == {}
    assert receipts == []
    with pytest.raises(JobBindingError, match="missing"):
        resolve_step_inputs(
            [{"name": "required_answer", "type": "string", "required": True,
              "source": {"step": 0, "field": "answer"}}],
            results={0: result}, accepted_steps={0},
        )


def test_normalize_rejects_builtin_field_carrying_path_and_oversized_path():
    # Mirrors the frontend advisory rules added with KAS-02D: only structured
    # bindings carry a path, and the saved path stays within the 256-character
    # contract limit.
    with pytest.raises(JobBindingError, match="Only structured bindings accept a path"):
        normalize_step_inputs(
            [{"name": "x", "type": "string",
              "source": {"step": 0, "field": "answer", "path": "oops"}}],
            step_index=1, step_contracts=[{}, {}],
        )
    with pytest.raises(JobBindingError):
        normalize_step_inputs(
            [{"name": "x", "type": "string",
              "source": {"step": 0, "field": "structured", "path": "a" * 257}}],
            step_index=1, step_contracts=[_CONTRACT],
        )


def test_normalize_rejects_more_than_eight_bindings():
    with pytest.raises(JobBindingError, match="exceeds 8 input bindings"):
        normalize_step_inputs(
            [{"name": f"input_{index}", "type": "string",
              "source": {"step": 0, "field": "answer"}} for index in range(9)],
            step_index=2, step_contracts=[{}, {}, {}],
        )


def test_normalize_rejects_duplicate_names_and_unsupported_types():
    with pytest.raises(JobBindingError, match="repeats the input name"):
        normalize_step_inputs(
            [
                {"name": "x", "type": "string", "source": {"step": 0, "field": "answer"}},
                {"name": "x", "type": "string", "source": {"step": 0, "field": "answer"}},
            ],
            step_index=1, step_contracts=[{}, {}],
        )
    with pytest.raises(JobBindingError, match="Unsupported input type"):
        normalize_step_inputs(
            [{"name": "x", "type": "tensor", "source": {"step": 0, "field": "answer"}}],
            step_index=1, step_contracts=[{}, {}],
        )
