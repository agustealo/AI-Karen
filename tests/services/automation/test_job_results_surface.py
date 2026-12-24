"""KAS-02D: saved run results with binding receipts reach the consumer API.

The JobService already persists ``last_results`` (per-step acceptance,
degradation provenance and input binding receipts). The jobs route response
model must surface exactly that recorded evidence — including the provider and
model identities the canonical execution receipt records — without inventing or
dropping fields the consumer UI renders honestly. Binding receipts are typed at
the response boundary: only the persisted provenance keys travel, and malformed
receipts fail validation instead of rendering as generic dictionaries.
"""

import pytest
from pydantic import ValidationError

from ai_karen_engine.api_routes.automation.jobs import (
    JobDefinitionResponse,
    JobStepResultResponse,
)


def _binding_receipt() -> dict:
    return {
        "name": "evidence",
        "source_step": 0,
        "field": "answer",
        "type": "string",
        "sha256": "a" * 64,
        "bytes": 1204,
        "required": True,
    }


def _machine_verification(**overrides) -> dict:
    receipt = {"status": "not_configured", "independently_verified": False}
    receipt.update(overrides)
    return receipt


def _record_with_results(results: list) -> dict:
    return {
        "id": "job_brief123456",
        "name": "Daily briefing",
        "description": "Research then synthesize",
        "tasks": [
            {"task_id": "task_research", "inputs": [{
                "name": "evidence", "type": "string",
                "source": {"step": 0, "field": "answer"}, "required": True,
            }]},
            {"task_id": "task_write"},
        ],
        "trigger": "Manual Run",
        "status": "Failed",
        "created_at": "2026-12-24T08:00:00Z",
        "last_results": results,
    }


def test_response_surfaces_binding_receipts_and_acceptance():
    record = _record_with_results([{
        "step": "Write briefing",
        "task_definition_id": "task_write",
        "success": False,
        "accepted": False,
        "runtime_task_id": "job:tok:step:1",
        "status": "ok",
        "response": None,
        "degraded": False,
        "degradation_reason": None,
        "machine_verification": _machine_verification(
            status="passed", reason="schema matched",
            contract_version="structured-output.v1",
            scope="runtime_structured_content_only",
            contract_sha256="b" * 64, output_sha256="c" * 64,
        ),
        "input_bindings": [_binding_receipt()],
    }])
    model = JobDefinitionResponse(**record)
    step = model.last_results[0]
    assert step.accepted is False
    assert step.success is False
    assert step.response is None
    receipt = step.input_bindings[0]
    assert receipt.name == "evidence"
    assert receipt.source_step == 0
    assert receipt.field == "answer"
    assert receipt.type == "string"
    assert receipt.sha256 == "a" * 64
    assert receipt.bytes == 1204
    assert receipt.required is True
    assert receipt.path is None
    assert step.machine_verification is not None
    assert step.machine_verification.status == "passed"
    assert model.tasks[0].inputs[0].name == "evidence"


def test_response_surfaces_provider_model_and_source_provenance():
    record = _record_with_results([{
        "step": "Research news",
        "task_definition_id": "task_research",
        "success": True,
        "accepted": True,
        "status": "degraded",
        "response": "Usable answer from fallback engine",
        "degraded": True,
        "degradation_reason": "provider_fallback",
        "actual_provider": "karen-local-engine",
        "actual_model": "local-7b",
        "source_count": 2,
        "citation_count": 3,
        "sources": [
            {"title": "Briefing notes", "url": "https://example.com/notes"},
            {"title": None, "url": None},
        ],
        "machine_verification": _machine_verification(),
        "input_bindings": [],
    }])
    step = JobDefinitionResponse(**record).last_results[0]
    assert step.actual_provider == "karen-local-engine"
    assert step.actual_model == "local-7b"
    assert step.source_count == 2
    assert step.citation_count == 3
    assert step.sources[0].title == "Briefing notes"
    assert step.sources[0].url == "https://example.com/notes"
    assert step.sources[1].title is None and step.sources[1].url is None
    assert step.degraded is True
    assert step.degradation_reason == "provider_fallback"
    assert step.accepted is True


def test_response_defaults_provenance_results_and_receipts():
    model = JobDefinitionResponse(
        id="job_new12345678", name="Fresh", description="Never run",
        tasks=[{"task_id": "task_a"}], created_at="2026-12-24T08:00:00Z",
    )
    assert model.last_results == []
    assert model.tasks[0].inputs == []
    result = JobStepResultResponse(step="Write briefing")
    assert result.accepted is None
    assert result.actual_provider is None
    assert result.actual_model is None
    assert result.sources == []
    assert result.input_bindings == []


def test_response_rejects_malformed_binding_receipt():
    malformed = _binding_receipt() | {"sha256": "not-a-digest"}
    record = _record_with_results([{"step": "Write", "input_bindings": [malformed]}])
    with pytest.raises(ValidationError):
        JobDefinitionResponse(**record)


def test_response_rejects_unexpected_receipt_keys():
    mutated = _binding_receipt() | {"raw_value": "raw values never travel"}
    record = _record_with_results([{"step": "Write", "input_bindings": [mutated]}])
    with pytest.raises(ValidationError):
        JobDefinitionResponse(**record)


def test_rejects_non_boolean_acceptance():
    record = _record_with_results([{ "step": "Write", "accepted": "yes" }])
    with pytest.raises(ValidationError):
        JobDefinitionResponse(**record)
