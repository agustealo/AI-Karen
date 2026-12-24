"""KAS-02D: saved run results with binding receipts reach the consumer API.

The JobService already persists ``last_results`` (per-step acceptance,
degradation provenance and input binding receipts). The jobs route response
model must surface exactly that recorded evidence, without inventing or
dropping fields the consumer UI renders honestly.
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
        "machine_verification": {
            "status": "passed", "independently_verified": False,
            "reason": "schema matched", "contract_version": "structured-output.v1",
            "scope": "runtime_structured_content_only",
            "contract_sha256": "b" * 64, "output_sha256": "c" * 64,
        },
        "input_bindings": [_binding_receipt()],
    }])
    model = JobDefinitionResponse(**record)
    assert model.last_results[0].accepted is False
    assert model.last_results[0].success is False
    assert model.last_results[0].response is None
    assert model.last_results[0].input_bindings[0]["name"] == "evidence"
    assert model.last_results[0].input_bindings[0]["sha256"] == "a" * 64
    assert model.last_results[0].machine_verification is not None
    assert model.last_results[0].machine_verification.status == "passed"
    assert model.tasks[0].inputs[0].name == "evidence"


def test_response_surfaces_degraded_fallback_provenance():
    record = _record_with_results([{
        "step": "Research news",
        "task_definition_id": "task_research",
        "success": True,
        "accepted": True,
        "status": "degraded",
        "response": "Usable answer from fallback engine",
        "degraded": True,
        "degradation_reason": "provider_fallback",
        "machine_verification": {"status": "not_configured", "independently_verified": False},
        "input_bindings": [],
    }])
    model = JobDefinitionResponse(**record)
    assert model.last_results[0].degraded is True
    assert model.last_results[0].degradation_reason == "provider_fallback"
    assert model.last_results[0].accepted is True


def test_response_defaults_to_empty_results_and_inputs():
    model = JobDefinitionResponse(
        id="job_new12345678", name="Fresh", description="Never run",
        tasks=[{"task_id": "task_a"}], created_at="2026-12-24T08:00:00Z",
    )
    assert model.last_results == []
    assert model.tasks[0].inputs == []


def test_rejects_non_boolean_acceptance():
    record = _record_with_results([{ "step": "Write", "accepted": "yes" }])
    with pytest.raises(ValidationError):
        JobDefinitionResponse(**record)


def test_step_result_defaults_keep_receipts_optional():
    model = JobStepResultResponse(step="Write briefing")
    assert model.accepted is None
    assert model.input_bindings == []
