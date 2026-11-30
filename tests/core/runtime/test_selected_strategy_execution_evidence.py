"""KCOG-01C1B2B1: observed selected execution is not dual-action evidence.

No invented providers, model calls, strategy propensities, reviewer labels, or
policy promotion. Source tests use typed gateway receipts; hardware and
independent answer-correctness acceptance remain separate release gates.
"""

from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.contracts import (
    ExecutionTopology,
    ResponseProvenance,
    ResponseSource,
)
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    RiskLevel,
)
from ai_karen_engine.platform.observability.context import (
    CorrelationContext,
    reset_correlation_context,
    set_correlation_context,
)


CORRELATION_ID = "kcog-b2b1-corr"
POLICY_ID = "kcog-b2b1-policy"


def _decision(*, verification: bool = False) -> ExecutionDecision:
    return ExecutionDecision(
        topology=(
            ExecutionTopology.REASONING if verification
            else ExecutionTopology.DIRECT
        ),
        reasoning_modes=["verification"] if verification else [],
        policy_decision_id=POLICY_ID,
        policy_version="b2b-v1",
        risk_level=RiskLevel.LOW,
        max_model_calls=4,
    )


def _receipt(*, verification: bool = False) -> dict:
    result = {
        "response_source": "model",
        "actual_provider": "ollama",
        "actual_model": "measured-local-model",
        "fallback_level": 0,
        "degraded_mode": False,
        "provenance": ResponseProvenance(
            response_source=ResponseSource.MODEL,
            provider="ollama",
            model="measured-local-model",
            engine="ollama",
            correlation_id=CORRELATION_ID,
            decision_id=POLICY_ID,
        ),
    }
    if verification:
        result.update({
            "reasoning_id": "reason-real-executor",
            "reasoning_status": "abstained",
            "reasoning_activation": "core_defaults",
            "reasoning_generation_mode": "model_after_authorized_reasoning",
            "reasoning_model_calls": 0,
            "reasoning_model_attribution_status": "not_executed",
            "verification_strategy_executed": True,
            "reasoning_steps": 2,
            "reasoning_modes": ["verification"],
        })
    return result


def _inspect(
    *,
    verification: bool = False,
    receipt: dict | None = None,
    decision: ExecutionDecision | None = None,
    correlation: str | None = CORRELATION_ID,
    complete: bool = True,
    success: bool = True,
    transcript_status: str = "persisted",
    calls: int = 1,
):
    return ChatRuntime._inspect_selected_strategy_execution(
        decision or _decision(verification=verification),
        _receipt(verification=verification) if receipt is None else receipt,
        response_completed=complete,
        success=success,
        transcript_status=transcript_status,
        observed_model_calls=calls,
        correlation_id=correlation,
    )


@pytest.mark.parametrize("verification", [False, True])
def test_selected_path_accepts_genuine_provider_runtime_source(
    verification: bool,
) -> None:
    receipt = _receipt(verification=verification)
    receipt["response_source"] = "provider_runtime"
    observed = _inspect(verification=verification, receipt=receipt)
    assert observed is not None
    assert observed["status"] == "selected_runtime_path_observed"
    assert observed["provider_receipt_observed"] is True
    assert observed["ope_eligible"] is False


@pytest.mark.parametrize("verification", [False, True])
def test_only_chosen_runtime_path_can_be_observed(verification: bool) -> None:
    observed = _inspect(verification=verification)
    assert observed is not None
    assert observed["status"] == "selected_runtime_path_observed"
    assert observed["selected_action"] == (
        "verify_then_respond" if verification else "respond_direct"
    )
    assert observed["provider_receipt_observed"] is True
    assert observed["transcript_durable"] is True
    assert observed["policy_decision_id"] == POLICY_ID
    assert observed["actual_provider"] == "ollama"
    assert observed["actual_model"] == "measured-local-model"
    if verification:
        assert observed["reasoning_status"] == "abstained"
        assert observed["reasoning_id"] == "reason-real-executor"
    else:
        assert observed["reasoning_status"] == "not_applicable"
    assert observed["execution_observation_only"] is True
    assert observed["independent_verification_proven"] is False
    assert observed["dual_action_eligibility_established"] is False
    assert observed["randomized_selection"] is False
    assert observed["ope_eligible"] is False
    assert "action_probabilities" not in observed
    assert "candidate_probabilities" not in observed


@pytest.mark.parametrize(
    "field,value",
    [
        ("actual_provider", "forged-provider"),
        ("actual_model", "forged-model"),
        ("response_source", "reasoning"),
        ("response_source", "fallback_provider_runtime"),
        ("response_source", "model_unavailable"),
        ("fallback_level", 1),
        ("degraded_mode", True),
    ],
)
def test_provider_metadata_cannot_substitute_for_gateway_receipt(
    field: str, value: object,
) -> None:
    metadata = _receipt(verification=True)
    metadata[field] = value
    evidence = _inspect(verification=True, receipt=metadata)
    assert evidence is not None
    assert evidence["status"] == "unverified"
    assert evidence["provider_receipt_observed"] is False
    assert evidence["actual_provider"] is None
    assert evidence["actual_model"] is None
    assert "model_generation_receipt_unverified" in evidence["reason_codes"]


@pytest.mark.parametrize(
    "forgery",
    [
        {"provider": "other-provider"},
        {"model": "other-model"},
        {"decision_id": "other-policy"},
        {"correlation_id": "other-correlation"},
        {"response_source": ResponseSource.CACHED},
    ],
)
def test_forged_typed_provenance_never_proves_execution(forgery: dict) -> None:
    metadata = _receipt(verification=True)
    original = metadata["provenance"]
    metadata["provenance"] = replace(original, **forgery)
    observed = _inspect(verification=True, receipt=metadata)
    assert observed is not None
    assert observed["status"] == "unverified"
    assert observed["provider_receipt_observed"] is False


@pytest.mark.parametrize("changed", [
    {"reasoning_id": None},
    {"reasoning_status": "failed"},
    {"reasoning_activation": "runtime_composed"},
    {"reasoning_generation_mode": "unverified"},
    {"reasoning_model_calls": 1},
    {"reasoning_model_attribution_status": "unverified"},
    {"reasoning_steps": 0},
    {"reasoning_modes": ["unapproved"]},
    {"verification_strategy_executed": False},
    {"verification_strategy_executed": None},
])
def test_reasoning_receipt_must_match_actual_authorized_chain(changed: dict) -> None:
    metadata = _receipt(verification=True)
    metadata.update(changed)
    evidence = _inspect(verification=True, receipt=metadata)
    assert evidence is not None
    assert evidence["status"] == "unverified"
    assert "reasoning_execution_receipt_unverified" in evidence["reason_codes"]


@pytest.mark.parametrize("kwargs", [
    {"correlation": None},
    {"correlation": "wrong-correlation"},
    {"complete": False},
    {"success": False},
    {"transcript_status": "failed"},
    {"transcript_status": "skipped"},
    {"calls": 0},
])
def test_no_outcome_without_complete_scoped_durable_execution(
    kwargs: dict,
) -> None:
    evidence = _inspect(verification=True, **kwargs)
    assert evidence is not None
    assert evidence["status"] == "unverified"
    assert evidence["ope_eligible"] is False


@pytest.mark.parametrize("change", [
    {"risk_level": RiskLevel.HIGH},
    {"requires_human_gate": True},
    {"tool_requirements": ["web"]},
    {"plugin_candidates": ["telegram"]},
    {"requires_agent_delegation": True},
    {"reasoning_modes": ["causal", "verification"]},
    {"policy_decision_id": None},
    {"topology": ExecutionTopology.WORKFLOW},
])
def test_noncomparable_or_unauthorized_plans_get_no_strategy_receipt(
    change: dict,
) -> None:
    decision = replace(_decision(verification=True), **change)
    assert _inspect(verification=True, decision=decision) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("verification", [False, True])
async def test_canonical_outcome_recorder_gets_scoped_non_ope_receipt(
    verification: bool,
) -> None:
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._outcome_recorder = SimpleNamespace(
        record_execution_outcome_async=AsyncMock(),
    )
    token = set_correlation_context(CorrelationContext(
        correlation_id=CORRELATION_ID,
        tenant_id="tenant-scope",
        user_id="user-scope",
        request_id="request-scope",
    ))
    try:
        await runtime._record_execution_outcome(
            trajectory_id="trajectory-scope",
            decision=_decision(verification=verification),
            decision_observation_id="chosen-decision",
            text="Canonical gateway response.",
            start=time.time() - 0.01,
            meter=SimpleNamespace(
                model_calls=1, tool_calls=0, reasoning_steps=2,
            ),
            memory_meta={},
            success=True,
            transcript_meta={"transcript_persistence_status": "persisted"},
            provider_meta=_receipt(verification=verification),
        )
    finally:
        reset_correlation_context(token)
    kwargs = runtime._outcome_recorder.record_execution_outcome_async.await_args.kwargs
    assert kwargs["trajectory_id"] == "trajectory-scope"
    assert kwargs["decision_observation_id"] == "chosen-decision"
    observation = kwargs["metadata"]["selected_strategy_execution"]
    assert observation["status"] == "selected_runtime_path_observed"
    assert observation["ope_eligible"] is False
    assert observation["independent_verification_proven"] is False
    assert observation["randomized_selection"] is False


@pytest.mark.asyncio
async def test_durable_outcome_does_not_claim_missing_provider_receipt() -> None:
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._outcome_recorder = SimpleNamespace(
        record_execution_outcome_async=AsyncMock(),
    )
    token = set_correlation_context(CorrelationContext(
        correlation_id=CORRELATION_ID, tenant_id="tenant-scope",
        user_id="user-scope", request_id="request-scope",
    ))
    try:
        await runtime._record_execution_outcome(
            trajectory_id="trajectory-scope",
            decision=_decision(verification=True),
            decision_observation_id="chosen-decision",
            text="Reasoning-only text.",
            start=time.time() - 0.01,
            meter=SimpleNamespace(
                model_calls=0, tool_calls=0, reasoning_steps=2,
            ),
            memory_meta={},
            success=True,
            transcript_meta={"transcript_persistence_status": "persisted"},
            provider_meta={
                "response_source": "reasoning",
                "actual_provider": "pretend-model",
                "actual_model": "pretend-model",
                "reasoning_id": "reason-only",
                "reasoning_status": "success",
            },
        )
    finally:
        reset_correlation_context(token)
    kwargs = runtime._outcome_recorder.record_execution_outcome_async.await_args.kwargs
    evidence = kwargs["metadata"]["selected_strategy_execution"]
    assert evidence["status"] == "unverified"
    assert evidence["provider_receipt_observed"] is False
    assert evidence["actual_provider"] is None
    assert evidence["ope_eligible"] is False


@pytest.mark.parametrize("verification", [False, True])
@pytest.mark.parametrize(
    ("field", "value", "typed"),
    [
        ("fallback_level", 1, True),
        ("degradation_reason", "provider_changed", True),
        ("requested_provider", "unauthorized-provider", False),
        ("requested_model", "unselected-model", False),
        ("used_fallback", True, False),
        ("generation_error", True, False),
    ],
)
def test_b2c1_contradictory_provider_or_fallback_evidence_is_unverified(
    verification: bool, field: str, value: object, typed: bool,
) -> None:
    """Neither a typed receipt nor metadata may hide actual execution drift."""
    receipt = _receipt(verification=verification)
    if typed:
        receipt["provenance"] = replace(receipt["provenance"], **{field: value})
    else:
        receipt[field] = value
    observed = _inspect(verification=verification, receipt=receipt)
    assert observed is not None
    assert observed["status"] == "unverified"
    assert observed["provider_receipt_observed"] is False
    assert observed["actual_provider"] is None
    assert observed["actual_model"] is None
    assert "model_generation_receipt_unverified" in observed["reason_codes"]
    assert observed["independent_verification_proven"] is False
    assert observed["ope_eligible"] is False


@pytest.mark.parametrize("verification", [False, True])
def test_b2c1_cancelled_or_incomplete_execution_never_becomes_observed(
    verification: bool,
) -> None:
    observed = _inspect(
        verification=verification, success=False, complete=False,
        transcript_status="skipped",
    )
    assert observed is not None
    assert observed["status"] == "unverified"
    assert "response_execution_incomplete" in observed["reason_codes"]
    assert "transcript_persistence_unverified" in observed["reason_codes"]
    assert observed["dual_action_eligibility_established"] is False
    assert observed["ope_eligible"] is False


@pytest.mark.parametrize("verification", [False, True])
def test_b2c1_canonical_requested_provider_alias_is_not_provider_drift(
    verification: bool,
) -> None:
    """A real configured Ollama request may resolve to the registry's ID."""
    receipt = _receipt(verification=verification)
    receipt["requested_provider"] = "ollama"
    receipt["actual_provider"] = "ollama-local"
    receipt["provenance"] = replace(
        receipt["provenance"], provider="ollama-local",
    )
    observed = _inspect(verification=verification, receipt=receipt)
    assert observed is not None
    assert observed["status"] == "selected_runtime_path_observed"
    assert observed["provider_receipt_observed"] is True
    assert observed["actual_provider"] == "ollama-local"
    assert observed["ope_eligible"] is False


@pytest.mark.parametrize("verification", [False, True])
def test_b2c1_registry_does_not_collapse_unrelated_provider_drift(
    verification: bool,
) -> None:
    receipt = _receipt(verification=verification)
    receipt["requested_provider"] = "lmstudio"
    receipt["actual_provider"] = "ollama-local"
    receipt["provenance"] = replace(
        receipt["provenance"], provider="ollama-local",
    )
    observed = _inspect(verification=verification, receipt=receipt)
    assert observed is not None
    assert observed["status"] == "unverified"
    assert observed["provider_receipt_observed"] is False
    assert observed["ope_eligible"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("verification", [False, True])
async def test_b2c3b_observed_outcome_links_actual_persisted_strategy(
    verification: bool,
) -> None:
    """Typed selected execution binds the exact durable strategy, not topology."""
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._outcome_recorder = SimpleNamespace(
        record_execution_outcome_async=AsyncMock(),
    )
    decision = _decision(verification=verification)
    selected = "verify_then_respond" if verification else "respond_direct"
    link = {
        "schema_version": "selected_strategy_decision_observation_v1",
        "decision_observation_id": "persisted-strategy-observation",
        "trajectory_id": "trajectory-scope",
        "feature_snapshot_id": "persisted-decision-features",
        "policy_decision_id": decision.policy_decision_id,
        "policy_version": decision.policy_version,
        "selected_action": selected,
        "ope_eligible": False,
    }
    token = set_correlation_context(CorrelationContext(
        correlation_id=CORRELATION_ID,
        tenant_id="tenant-scope",
        user_id="user-scope",
        request_id="request-scope",
    ))
    try:
        await runtime._record_execution_outcome(
            trajectory_id="trajectory-scope",
            decision=decision,
            decision_observation_id="topology-observation",
            text="Observed response.",
            start=time.time() - 0.01,
            meter=SimpleNamespace(
                model_calls=1, tool_calls=0, reasoning_steps=2,
            ),
            memory_meta={},
            success=True,
            transcript_meta={"transcript_persistence_status": "persisted"},
            provider_meta=_receipt(verification=verification),
            selected_strategy_decision=link,
        )
    finally:
        reset_correlation_context(token)

    written = runtime._outcome_recorder.record_execution_outcome_async.await_args.kwargs
    assert written["decision_observation_id"] == "persisted-strategy-observation"
    assert written["metadata"]["topology_decision_observation_id"] == "topology-observation"
    assert written["metadata"]["selected_strategy_execution"]["selected_action"] == selected
    assert written["metadata"]["selected_strategy_execution"]["ope_eligible"] is False
    assert written["metadata"]["selected_strategy_execution"]["randomized_selection"] is False
    assert "reward" not in written["metadata"]
    assert "candidate_probabilities" not in written["metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [
    "no_strategy_record",
    "missing_strategy_id",
    "same_as_topology_id",
    "wrong_trajectory",
    "missing_feature_snapshot",
    "wrong_policy_decision",
    "wrong_policy_version",
    "wrong_selected_action",
    "ope_eligible",
    "wrong_schema",
    "unexpected_metadata",
    "unverified_provider",
    "fallback",
    "failed_transcript",
    "no_model_calls",
])
async def test_b2c3b_noncomparable_or_unverified_path_retains_topology_link(
    fault: str,
) -> None:
    """No arbitrary strategy reference, positive outcome or propensity."""
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._outcome_recorder = SimpleNamespace(
        record_execution_outcome_async=AsyncMock(),
    )
    decision = _decision(verification=True)
    link = {
        "schema_version": "selected_strategy_decision_observation_v1",
        "decision_observation_id": "strategy-observation",
        "trajectory_id": "trajectory-scope",
        "feature_snapshot_id": "persisted-decision-features",
        "policy_decision_id": decision.policy_decision_id,
        "policy_version": decision.policy_version,
        "selected_action": "verify_then_respond",
        "ope_eligible": False,
    }
    provider_meta = _receipt(verification=True)
    transcript_status = "persisted"
    calls = 1
    if fault == "no_strategy_record":
        link = None
    elif fault == "missing_strategy_id":
        link["decision_observation_id"] = ""
    elif fault == "same_as_topology_id":
        link["decision_observation_id"] = "topology-observation"
    elif fault == "wrong_trajectory":
        link["trajectory_id"] = "other-trajectory"
    elif fault == "missing_feature_snapshot":
        link["feature_snapshot_id"] = ""
    elif fault == "wrong_policy_decision":
        link["policy_decision_id"] = "another-policy"
    elif fault == "wrong_policy_version":
        link["policy_version"] = "other-version"
    elif fault == "wrong_selected_action":
        link["selected_action"] = "respond_direct"
    elif fault == "ope_eligible":
        link["ope_eligible"] = True
    elif fault == "wrong_schema":
        link["schema_version"] = "not-strategy"
    elif fault == "unexpected_metadata":
        link["reward"] = 1.0
    elif fault == "unverified_provider":
        provider_meta["actual_provider"] = "contradictory-provider"
    elif fault == "fallback":
        provider_meta["fallback_level"] = 1
    elif fault == "failed_transcript":
        transcript_status = "failed"
    elif fault == "no_model_calls":
        calls = 0

    token = set_correlation_context(CorrelationContext(
        correlation_id=CORRELATION_ID,
        tenant_id="tenant-scope",
        user_id="user-scope",
        request_id="request-scope",
    ))
    try:
        await runtime._record_execution_outcome(
            trajectory_id="trajectory-scope",
            decision=decision,
            decision_observation_id="topology-observation",
            text="Possibly incomplete answer.",
            start=time.time() - 0.01,
            meter=SimpleNamespace(
                model_calls=calls, tool_calls=0, reasoning_steps=2,
            ),
            memory_meta={},
            success=True,
            transcript_meta={"transcript_persistence_status": transcript_status},
            provider_meta=provider_meta,
            selected_strategy_decision=link,
        )
    finally:
        reset_correlation_context(token)

    written = runtime._outcome_recorder.record_execution_outcome_async.await_args.kwargs
    assert written["decision_observation_id"] == "topology-observation"
    assert "topology_decision_observation_id" not in written["metadata"]
    assert "reward" not in written["metadata"]
    observed = written["metadata"].get("selected_strategy_execution")
    if observed is not None:
        assert observed["ope_eligible"] is False
        assert observed["randomized_selection"] is False


def _assessment_delivery_metadata(text: str) -> dict:
    from hashlib import sha256

    return {
        **_receipt(verification=True),
        "premise_assessment_status": "supported",
        "premise_assessment_candidate_sha256": sha256(text.encode("utf-8")).hexdigest(),
        "premise_assessment_input_sha256": "a" * 64,
    }


@pytest.mark.parametrize("transcript_status", ["persisted", "already_persisted"])
def test_bound_assessment_delivery_is_not_execution_proof(transcript_status):
    text = "Conditional conclusion."
    metadata = _assessment_delivery_metadata(text)
    observed = ChatRuntime._inspect_premise_assessment_delivery(
        _decision(verification=True), metadata, text=text, success=True,
        transcript_status=transcript_status,
    )
    assert observed == {
        "schema_version": "premise_assessment_delivery_v1",
        "policy_decision_id": POLICY_ID,
        "candidate_sha256": metadata["premise_assessment_candidate_sha256"],
        "input_sha256": metadata["premise_assessment_input_sha256"],
        "assessment_status": "supported",
        "transcript_durable": True,
        "independent_verification_proven": False,
        "assessment_execution_receipt_proven": False,
    }
    assert text not in observed.values()


@pytest.mark.parametrize("fault", [
    "direct", "failed", "not_persisted", "missing_policy", "empty_text",
    "changed_text", "contradicted", "unavailable", "degraded", "fallback",
    "missing_candidate_digest", "foreign_candidate_digest", "missing_input_digest",
    "short_input_digest", "nonhex_input_digest", "nonstring_input_digest",
])
def test_invalid_assessment_delivery_never_produces_observation(fault):
    text = "Conditional conclusion."
    metadata = _assessment_delivery_metadata(text)
    decision = _decision(verification=True)
    success = True
    transcript_status = "persisted"
    if fault == "direct":
        decision = _decision()
    elif fault == "failed":
        success = False
    elif fault == "not_persisted":
        transcript_status = "failed"
    elif fault == "missing_policy":
        decision = replace(decision, policy_decision_id=None)
    elif fault == "empty_text":
        text = ""
    elif fault == "changed_text":
        text += " Altered."
    elif fault in {"contradicted", "unavailable"}:
        metadata["premise_assessment_status"] = fault
    elif fault == "degraded":
        metadata["degraded_mode"] = True
    elif fault == "fallback":
        metadata["fallback_level"] = 1
    elif fault == "missing_candidate_digest":
        metadata.pop("premise_assessment_candidate_sha256")
    elif fault == "foreign_candidate_digest":
        metadata["premise_assessment_candidate_sha256"] = "b" * 64
    elif fault == "missing_input_digest":
        metadata.pop("premise_assessment_input_sha256")
    elif fault == "short_input_digest":
        metadata["premise_assessment_input_sha256"] = "a" * 63
    elif fault == "nonhex_input_digest":
        metadata["premise_assessment_input_sha256"] = "z" * 64
    elif fault == "nonstring_input_digest":
        metadata["premise_assessment_input_sha256"] = 123
    assert ChatRuntime._inspect_premise_assessment_delivery(
        decision, metadata, text=text, success=success,
        transcript_status=transcript_status,
    ) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_binding", [True, False])
async def test_outcome_recorder_preserves_only_bound_delivery_observation(valid_binding):
    runtime = ChatRuntime.__new__(ChatRuntime)
    runtime._outcome_recorder = SimpleNamespace(
        record_execution_outcome_async=AsyncMock(),
    )
    text = "Conditional conclusion."
    metadata = _assessment_delivery_metadata(text)
    if not valid_binding:
        metadata["premise_assessment_candidate_sha256"] = "b" * 64
    token = set_correlation_context(CorrelationContext(
        correlation_id=CORRELATION_ID, tenant_id="tenant-scope",
        user_id="user-scope", request_id="request-scope",
    ))
    try:
        await runtime._record_execution_outcome(
            trajectory_id="trajectory-scope",
            decision=_decision(verification=True),
            decision_observation_id="chosen-decision",
            text=text, start=time.time() - 0.01,
            meter=SimpleNamespace(model_calls=2, tool_calls=0, reasoning_steps=3),
            memory_meta={}, success=True,
            transcript_meta={"transcript_persistence_status": "persisted"},
            provider_meta=metadata,
        )
    finally:
        reset_correlation_context(token)
    runtime._outcome_recorder.record_execution_outcome_async.assert_awaited_once()
    written = runtime._outcome_recorder.record_execution_outcome_async.await_args.kwargs
    outcome = written["metadata"]
    assert outcome["selected_strategy_execution"]["independent_verification_proven"] is False
    assert outcome["selected_strategy_execution"]["ope_eligible"] is False
    if valid_binding:
        delivery = outcome["premise_assessment_delivery"]
        assert delivery["assessment_execution_receipt_proven"] is False
        assert delivery["independent_verification_proven"] is False
        assert delivery["candidate_sha256"] == metadata["premise_assessment_candidate_sha256"]
    else:
        assert "premise_assessment_delivery" not in outcome
