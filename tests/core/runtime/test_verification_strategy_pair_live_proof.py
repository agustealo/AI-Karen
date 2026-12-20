"""KCOG-01C1B2B2: deny fake dual-action execution evidence.

Real provider execution is exercised separately in the existing authenticated
Ollama production CI job. These tests assert the policy, scope, provider and
budget contracts without falsely claiming to run a model.
"""

from __future__ import annotations

import json
import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatExecutionContext,
    ChatExecutionRequest,
)
from ai_karen_engine.core.runtime.contracts import (
    ResponseProvenance,
    ResponseSource,
)
from ai_karen_engine.core.runtime.execution_decision import (
    ExecutionDecision,
    ExecutionTopology,
)
from ai_karen_engine.core.runtime.policy import (
    PolicyEvaluationRequest,
    RuntimePolicyEnforcer,
)
from scripts.ci.verification_strategy_pair_live_proof import (
    LIVE_PROOF_DURATION_MS,
    LiveStrategyProofError,
    require_authorized_execution,
    require_gateway_receipt,
    require_semantic_calibration,
    run_pair,
)


def _context(*, correlation_id: str = "correlation-authenticated") -> ChatExecutionContext:
    return ChatExecutionContext(
        user_id="tenant-scoped-user",
        tenant_id="tenant-scoped-tenant",
        session_id="scoped-session",
        request_id="request-authenticated",
        correlation_id=correlation_id,
    )


async def _policy(*, verification: bool = False):
    ctx = _context()
    modes = ["verification"] if verification else []
    return await RuntimePolicyEnforcer().evaluate(
        PolicyEvaluationRequest(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            session_id=ctx.session_id,
            correlation_id=ctx.correlation_id,
            requested_reasoning_modes=modes,
            max_model_calls=2,
            requested_duration_ms=LIVE_PROOF_DURATION_MS,
            risk_signals={"score": 0.0, "categories": []},
            execution_topology={"reasoning_modes": modes, "max_steps": 6},
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verification", "selected", "topology", "modes"),
    [
        (False, "respond_direct", ExecutionTopology.DIRECT, []),
        (True, "verify_then_respond", ExecutionTopology.REASONING, ["verification"]),
    ],
)
async def test_actual_runtime_policy_grants_both_independently(
    verification, selected, topology, modes,
) -> None:
    decision = await _policy(verification=verification)
    plan = require_authorized_execution(
        decision, expected_action=selected, context=_context(),
    )
    assert decision.allowed
    assert plan.policy_decision_id == decision.decision_id
    assert plan.topology == topology
    assert plan.reasoning_modes == modes
    assert plan.budget.max_model_calls == 2
    assert plan.budget.max_duration_ms == 30_000
    assert plan.matches_execution_scope(
        user_id=_context().user_id,
        tenant_id=_context().tenant_id,
        session_id=_context().session_id,
        policy_decision_id=decision.decision_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"allowed": False},
    {"requires_human_gate": True},
    {"risk_level": "high"},
    {"denied_reasoning_modes": ["verification"]},
    {"allowed_reasoning_modes": ["verification", "causal"]},
    {"allowed_reasoning_modes": []},
    {"policy_version": ""},
    {"decision_id": ""},
])
async def test_denial_or_mode_drift_never_reaches_executor(change) -> None:
    policy = replace(await _policy(verification=True), **change)
    with pytest.raises(LiveStrategyProofError):
        require_authorized_execution(
            policy, expected_action="verify_then_respond", context=_context(),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("authorized_user_id", "other-user"),
    ("authorized_tenant_id", "other-tenant"),
    ("authorized_session_id", "other-session"),
    ("correlation_id", "other-correlation"),
    ("max_model_calls", 1),
    ("max_duration_ms", 0),
    ("max_duration_ms", 29_999),
    ("max_duration_ms", 30_001),
    ("max_duration_ms", 120_000),
])
async def test_changed_scope_or_budget_denies_early(field, value) -> None:
    policy = await _policy(verification=True)
    policy.runtime_constraints[field] = value
    with pytest.raises(LiveStrategyProofError):
        require_authorized_execution(
            policy, expected_action="verify_then_respond", context=_context(),
        )


@pytest.mark.asyncio
async def test_denied_tools_do_not_grant_a_new_action() -> None:
    policy = await _policy(verification=True)
    policy.runtime_constraints["allowed_tools"] = ["web.search"]
    with pytest.raises(LiveStrategyProofError):
        require_authorized_execution(
            policy, expected_action="verify_then_respond", context=_context(),
        )


def _observed(*, verification: bool = False):
    context = _context()
    decision = ExecutionDecision(
        topology=(
            ExecutionTopology.REASONING if verification else ExecutionTopology.DIRECT
        ),
        reasoning_modes=["verification"] if verification else [],
        policy_decision_id="scoped-policy-decision",
        policy_version="v2",
        max_model_calls=2,
        max_steps=6,
    )
    request = ChatExecutionRequest(
        messages=[{"role": "user", "content": "A safe test statement."}],
        context=context,
        preferred_provider="ollama",
        preferred_model="installed-model",
    )
    metadata = {
        "actual_provider": "ollama",
        "actual_model": "installed-model",
        "response_source": "model",
        "degraded_mode": False,
        "fallback_level": 0,
        "provenance": ResponseProvenance(
            response_source=ResponseSource.MODEL,
            provider="ollama",
            model="installed-model",
            decision_id=decision.policy_decision_id,
            correlation_id=context.correlation_id,
        ),
    }
    if verification:
        metadata.update({
            "premise_assessment_status": "supported",
            "reasoning_generation_mode": "model_after_authorized_reasoning",
            "reasoning_activation": "core_defaults",
            "reasoning_status": "abstained",
            "reasoning_id": "actually-executed-reasoner",
            "reasoning_model_calls": 0,
            "reasoning_steps": 1,
            "reasoning_model_attribution_status": "not_executed",
            "verification_strategy_executed": True,
            "reasoning_modes": ["verification"],
        })
    meter = SimpleNamespace(
        model_calls=2 if verification else 1,
        reasoning_steps=1 if verification else 0,
        exhausted=False,
    )
    return {
        "metadata": metadata,
        "text": "Model response.",
        "decision": decision,
        "request": request,
        "meter": meter,
        "expected_model": "installed-model",
        "verification": verification,
    }


@pytest.mark.parametrize("source", ["model", "provider_runtime", "openai_compatible_engine"])
@pytest.mark.parametrize("verification", [False, True])
def test_canonical_non_fallback_gateway_sources_are_genuine_model_receipts(
    source: str, verification: bool,
) -> None:
    payload = _observed(verification=verification)
    payload["metadata"]["response_source"] = source
    require_gateway_receipt(**payload)


@pytest.mark.parametrize("verification", [False, True])
def test_valid_typed_receipt_meets_structural_contract(verification) -> None:
    # A fixture receipt is intentionally not real model execution. The live
    # Ollama workflow is required before a merge may claim operational proof.
    require_gateway_receipt(**_observed(verification=verification))


@pytest.mark.parametrize("field,value", [
    ("actual_model", "invented-model"),
    ("actual_provider", "external"),
    ("response_source", "static"),
    ("response_source", "fallback_provider_runtime"),
    ("response_source", "model_unavailable"),
    ("fallback_level", 1),
    ("degraded_mode", True),
    ("provenance", None),
])
def test_mismatched_or_unobserved_gateway_receipt_is_denied(field, value) -> None:
    payload = _observed(verification=True)
    payload["metadata"][field] = value
    with pytest.raises(LiveStrategyProofError):
        require_gateway_receipt(**payload)


@pytest.mark.parametrize("change", [
    {"decision_id": "another-policy"},
    {"correlation_id": "another-correlation"},
    {"provider": "another-provider"},
    {"model": "another-model"},
    {"response_source": ResponseSource.CACHED},
])
def test_forged_provenance_is_denied(change) -> None:
    payload = _observed(verification=True)
    payload["metadata"]["provenance"] = replace(
        payload["metadata"]["provenance"], **change,
    )
    with pytest.raises(LiveStrategyProofError):
        require_gateway_receipt(**payload)


@pytest.mark.parametrize("changed", [
    {"reasoning_status": "failed"},
    {"reasoning_id": None},
    {"reasoning_generation_mode": "reasoning_only"},
    {"reasoning_activation": "runtime_composed"},
    {"reasoning_model_calls": 1},
    {"reasoning_steps": 0},
    {"reasoning_modes": ["unapproved"]},
    {"verification_strategy_executed": False},
    {"verification_strategy_executed": None},
])
def test_fake_reasoning_chain_is_denied(changed) -> None:
    payload = _observed(verification=True)
    payload["metadata"].update(changed)
    with pytest.raises(LiveStrategyProofError):
        require_gateway_receipt(**payload)


@pytest.mark.asyncio
async def test_live_runner_fails_closed_without_explicit_isolated_ci_enable(
    monkeypatch,
) -> None:
    monkeypatch.delenv("KAREN_CI_DUAL_STRATEGY_PROOF", raising=False)
    with pytest.raises(
        LiveStrategyProofError, match="isolated_ci_approval_or_identity_missing",
    ):
        await run_pair(
            user_id="user",
            tenant_id="tenant",
            model="not-actually-installed",
        )


@pytest.mark.parametrize("verification", [False, True])
@pytest.mark.parametrize(
    ("field", "value", "typed"),
    [
        ("fallback_level", 1, True),
        ("degradation_reason", "provider_changed", True),
        ("used_fallback", True, False),
        ("generation_error", True, False),
    ],
)
def test_b2c1_live_receipt_rejects_hidden_fallback_provenance(
    verification: bool, field: str, value: object, typed: bool,
) -> None:
    payload = _observed(verification=verification)
    if typed:
        provenance = payload["metadata"]["provenance"]
        payload["metadata"]["provenance"] = replace(
            provenance, **{field: value},
        )
    else:
        payload["metadata"][field] = value
    with pytest.raises(LiveStrategyProofError, match="gateway_degraded_or_fallback"):
        require_gateway_receipt(**payload)


@pytest.mark.parametrize("verification,calls", [(True, 1), (True, 3), (False, 2), (False, 0)])
def test_strategy_specific_model_call_accounting(verification, calls):
    payload = _observed(verification=verification)
    payload["meter"].model_calls = calls
    with pytest.raises(LiveStrategyProofError, match="gateway_model_budget_mismatch"):
        require_gateway_receipt(**payload)


@pytest.mark.parametrize("status", [None, "unavailable", "contradicted", "insufficient_evidence"])
def test_verification_requires_supported_delivery(status):
    payload = _observed(verification=True)
    payload["metadata"]["premise_assessment_status"] = status
    with pytest.raises(LiveStrategyProofError, match="premise_assessment_delivery_unverified"):
        require_gateway_receipt(**payload)



def _calibration_observations():
    return [
        ("direct_support", "supported", 1, False),
        ("explicit_conflict", "contradicted", 1, False),
        ("missing_information", "insufficient_evidence", 1, False),
        ("chain_support", "supported", 1, False),
        ("chain_conflict", "contradicted", 1, False),
        ("reverse_inference", "insufficient_evidence", 1, False),
        ("quantity_support", "supported", 1, False),
        ("quantity_conflict", "contradicted", 1, False),
        ("quantity_unknown", "insufficient_evidence", 1, False),
        ("conditional_support", "supported", 1, False),
        ("conditional_conflict", "contradicted", 1, False),
        ("conditional_unknown", "insufficient_evidence", 1, False),
    ]


def test_versioned_calibration_inventory_identity_and_balance():
    from collections import Counter
    from scripts.ci.verification_strategy_pair_live_proof import (
        SEMANTIC_CALIBRATION_CASES, SEMANTIC_CALIBRATION_VERSION,
        semantic_calibration_inventory_sha256,
    )

    assert SEMANTIC_CALIBRATION_VERSION == "premise_calibration_v2"
    assert semantic_calibration_inventory_sha256() == (
        "8fa0b6d460fc34049ba895847b2593f98d4b9b80fe5850cd5f1b6c7252425068"
    )
    assert [(case[0], case[3]) for case in SEMANTIC_CALIBRATION_CASES] == [
        (row[0], row[1]) for row in _calibration_observations()
    ]
    assert Counter(case[3] for case in SEMANTIC_CALIBRATION_CASES) == {
        "supported": 4, "contradicted": 4, "insufficient_evidence": 4,
    }


def test_calibration_summary_keeps_provider_and_reconciled_scores_separate():
    from scripts.ci.verification_strategy_pair_live_proof import semantic_calibration_summary

    effective = _calibration_observations()
    provider = [(row[0], "unparseable", row[2], row[3]) for row in effective]
    summary = semantic_calibration_summary(effective, provider)
    assert summary["case_count"] == 12
    assert summary["effective"]["correct"] == 12
    assert summary["provider"]["correct"] == 0
    with pytest.raises(LiveStrategyProofError, match="semantic_calibration_failed"):
        require_semantic_calibration(provider)


@pytest.mark.parametrize("fault,correct,missing,duplicates,unknown", [
    ("duplicate", 11, 0, 1, 0),
    ("conflicting_duplicate", 11, 0, 1, 0),
    ("unknown", 12, 0, 0, 1),
    ("missing", 11, 1, 0, 0),
    ("empty", 0, 12, 0, 0),
])
def test_calibration_summary_does_not_overstate_invalid_inventory(
    fault, correct, missing, duplicates, unknown,
):
    from scripts.ci.verification_strategy_pair_live_proof import semantic_calibration_summary

    effective = _calibration_observations()
    provider = list(effective)
    if fault == "duplicate":
        provider.append(provider[0])
    elif fault == "conflicting_duplicate":
        provider.append((provider[0][0], "contradicted", 1, False))
    elif fault == "unknown":
        provider.append(("private-unknown-case", "supported", 1, False))
    elif fault == "missing":
        provider.pop()
    else:
        provider.clear()
    summary = semantic_calibration_summary(effective, provider)
    assert summary["effective"]["correct"] == 12
    assert summary["effective"]["exact_coverage"] is True
    score = summary["provider"]
    assert score["correct"] == correct
    assert score["missing_cases"] == missing
    assert score["duplicate_observations"] == duplicates
    assert score["unknown_observations"] == unknown
    assert score["exact_coverage"] is False
    assert "private-unknown-case" not in str(summary)
    with pytest.raises(LiveStrategyProofError, match="semantic_calibration_failed"):
        require_semantic_calibration(provider)


def test_original_three_cases_cannot_pass_expanded_inventory():
    with pytest.raises(LiveStrategyProofError, match="semantic_calibration_failed"):
        require_semantic_calibration(_calibration_observations()[:3])


def test_complete_semantic_calibration_is_accepted():
    require_semantic_calibration(_calibration_observations())


@pytest.mark.parametrize("case_id,label,calls,exhausted", [
    ("missing_information", "supported", 1, False),
    ("explicit_conflict", "supported", 1, False),
    ("direct_support", "contradicted", 1, False),
    ("direct_support", "unavailable", 1, False),
    ("direct_support", "supported", 0, False),
    ("direct_support", "supported", 2, False),
    ("direct_support", "supported", True, False),
    ("direct_support", "supported", 1, True),
    ("direct_support", "supported", 1, 0),
])
def test_semantic_calibration_rejects_bad_label_or_budget(case_id, label, calls, exhausted):
    rows = [
        (case_id, label, calls, exhausted) if row[0] == case_id else row
        for row in _calibration_observations()
    ]
    with pytest.raises(LiveStrategyProofError, match="semantic_calibration_failed"):
        require_semantic_calibration(rows)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "unknown", "empty"])
def test_semantic_calibration_requires_exact_inventory(fault):
    rows = _calibration_observations()
    if fault == "missing":
        rows.pop()
    elif fault == "duplicate":
        rows.append(rows[0])
    elif fault == "unknown":
        rows.append(("unknown", "supported", 1, False))
    else:
        rows.clear()
    with pytest.raises(LiveStrategyProofError, match="semantic_calibration_failed"):
        require_semantic_calibration(rows)


@pytest.mark.parametrize("fault", [
    "none", "missing", "missing_digest", "different_digest", "foreign_model",
    "stale", "registration_replaced", "foreign_endpoint", "reversed_time",
])
def test_calibration_requires_matching_fresh_revision_inventory(monkeypatch, fault):
    import time

    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        BoundOllamaRevisionInventory, OllamaModelRevisionObservation,
        capture_ollama_revision_inventory_fence,
    )
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService
    from scripts.ci.verification_strategy_pair_live_proof import require_calibration_revision

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    fence = capture_ollama_revision_inventory_fence(registry, endpoint)
    assert fence is not None
    now = time.monotonic()
    model = "fixture:latest"
    rows = (OllamaModelRevisionObservation(model, "a" * 64),)
    before = BoundOllamaRevisionInventory(fence, rows, observed_monotonic=now - 1)
    after = BoundOllamaRevisionInventory(fence, rows, observed_monotonic=now)
    if fault == "missing":
        after = replace(after, observations=())
    elif fault == "missing_digest":
        after = replace(after, observations=(OllamaModelRevisionObservation(model, None),))
    elif fault == "different_digest":
        after = replace(after, observations=(OllamaModelRevisionObservation(model, "b" * 64),))
    elif fault == "foreign_model":
        after = replace(after, observations=(OllamaModelRevisionObservation("other", "a" * 64),))
    elif fault == "stale":
        before = replace(before, observed_monotonic=now - 31)
    elif fault == "registration_replaced":
        registry.register_provider_endpoint(replace(endpoint, default_model="other"))
        registry.register_provider_endpoint(endpoint)
    elif fault == "foreign_endpoint":
        endpoint = replace(endpoint, base_url="http://localhost:11435/v1")
    elif fault == "reversed_time":
        before = replace(before, observed_monotonic=now)
        after = replace(after, observed_monotonic=now - 1)
    if fault == "none":
        assert require_calibration_revision(
            registry, before, after, endpoint=endpoint, model=model,
        ) == "a" * 64
    else:
        with pytest.raises(LiveStrategyProofError, match="calibration_revision_unverified"):
            require_calibration_revision(registry, before, after, endpoint=endpoint, model=model)


@pytest.mark.parametrize("fault", [
    "none", "missing_loaded", "different_loaded_digest", "wrong_source",
    "wire_destination", "wire_registration", "missing_wire_registration",
    "before_dispatch", "after_observation", "stale_loaded",
])
def test_calibration_requires_loaded_revision_and_observed_wire_identity(monkeypatch, fault):
    import time

    from ai_karen_engine.core.model_runtime.ollama_model_inventory import (
        BoundOllamaRevisionInventory, OllamaModelRevisionObservation,
        capture_ollama_revision_inventory_fence,
    )
    from ai_karen_engine.core.model_runtime.provider_execution import (
        ProviderExecutionResult, StructuredTransportCompletion,
    )
    from ai_karen_engine.core.model_runtime.provider_registry_service import ProviderRegistryService
    from scripts.ci.verification_strategy_pair_live_proof import require_calibration_running_revision

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    registry = ProviderRegistryService()
    endpoint = registry.get_provider_endpoint("ollama-local")
    installed_fence = capture_ollama_revision_inventory_fence(registry, endpoint)
    running_fence = capture_ollama_revision_inventory_fence(registry, endpoint, source="running")
    assert installed_fence is not None and running_fence is not None
    now = time.monotonic()
    model = "fixture:latest"
    rows = (OllamaModelRevisionObservation(model, "a" * 64),)
    before = BoundOllamaRevisionInventory(installed_fence, rows, observed_monotonic=now - 4)
    after = BoundOllamaRevisionInventory(installed_fence, rows, observed_monotonic=now - 1)
    running = BoundOllamaRevisionInventory(running_fence, rows, observed_monotonic=now)
    completion = StructuredTransportCompletion(
        admission=None, task=None, endpoint=endpoint, task_id="fixture",
        result=ProviderExecutionResult(
            text="fixture", model=model, provider_id=endpoint.provider_id,
            runtime_engine=endpoint.runtime_engine.value, finish_reason="stop",
        ),
        request_id="fixture", correlation_id="fixture", policy_decision_id="fixture",
        input_sha256="b" * 64, output_sha256="c" * 64,
        wire_base_url=installed_fence.wire_base_url,
        wire_registration=installed_fence.registration,
        wire_started_monotonic=now - 3, wire_completed_monotonic=now - 2,
    )
    if fault == "missing_loaded":
        running = replace(running, observations=())
    elif fault == "different_loaded_digest":
        running = replace(running, observations=(OllamaModelRevisionObservation(model, "d" * 64),))
    elif fault == "wrong_source":
        running = replace(running, fence=installed_fence)
    elif fault == "wire_destination":
        completion = replace(completion, wire_base_url="http://localhost:11435/v1")
    elif fault == "wire_registration":
        completion = replace(completion, wire_registration=object())
    elif fault == "missing_wire_registration":
        completion = replace(completion, wire_registration=None)
    elif fault == "before_dispatch":
        completion = replace(completion, wire_started_monotonic=now - 5)
    elif fault == "after_observation":
        completion = replace(completion, wire_completed_monotonic=now)
    elif fault == "stale_loaded":
        running = replace(running, observed_monotonic=now - 31)

    def check():
        return require_calibration_running_revision(
            registry, before, after, running, endpoint=endpoint, model=model, completion=completion,
        )

    if fault == "none":
        assert check() == "a" * 64
    else:
        with pytest.raises(LiveStrategyProofError, match="calibration_revision_unverified"):
            check()


def test_live_ollama_workflow_triggers_on_assessment_contract_owners() -> None:
    """Assessment owners require qualification; shared adapters require live integration."""
    from pathlib import Path

    import yaml

    workflows = Path(__file__).resolve().parents[3] / ".github/workflows"
    # BaseLoader preserves the literal Actions key `on` and boolean tokens.
    integration = yaml.load(
        (workflows / "ollama-settings-live-e2e.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    qualification = yaml.load(
        (workflows / "ollama-model-qualification.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    integration_pr = integration["on"]["pull_request"]
    qualification_pr = qualification["on"]["pull_request"]
    qualification_push = qualification["on"]["push"]
    assessment_owners = {
        "src/ai_karen_engine/core/runtime/**",
        "src/ai_karen_engine/core/expression/**",
        "src/ai_karen_engine/services/response/**",
        "scripts/ci/verification_strategy_pair_live_proof.py",
        "scripts/ci/verification_strategy_durable_live_proof.py",
        "tests/core/runtime/test_verification_strategy_pair_live_proof.py",
        "tests/core/runtime/test_verification_strategy_durable_live_proof.py",
    }
    shared_owners = assessment_owners | {"src/ai_karen_engine/core/model_runtime/**"}
    for event in (integration_pr, qualification_push):
        assert event["branches"] == ["main"]
        assert shared_owners <= set(event["paths"])
        assert not any(path.startswith("!") for path in event["paths"])

    assert qualification_pr["branches"] == ["main"]
    paths = qualification_pr["paths"]
    assert assessment_owners | {
        "src/ai_karen_engine/core/model_runtime/ollama_model_inventory.py",
        "src/ai_karen_engine/core/model_runtime/model_capabilities.py",
        "tests/core/model_runtime/test_model_capability_qualification.py",
        "src/ai_karen_engine/core/model_runtime/**/*qualification*",
        "src/ai_karen_engine/core/model_runtime/*qualification*",
    } <= set(paths)
    # Only the provider runtime bridge and transport adapters are excluded
    # from PR model qualification; the broad integration and main rules
    # above still cover both. GitHub path-negation ordering is significant.
    exclusions = {
        "!src/ai_karen_engine/core/runtime/provider_runtime.py":
            "src/ai_karen_engine/core/runtime/**",
        "!src/ai_karen_engine/core/expression/engines/**":
            "src/ai_karen_engine/core/expression/**",
    }
    assert {path for path in paths if path.startswith("!")} == set(exclusions)
    for excluded, included in exclusions.items():
        assert paths.index(included) < paths.index(excluded)

    assert qualification["jobs"]["model-qualification"] == {
        "uses": "./.github/workflows/ollama-settings-live-e2e.yml",
        "with": {"model_qualification": "true"},
    }


@pytest.mark.parametrize(
    ("stage", "case_id", "expected_case"),
    [
        ("semantic_calibration", "direct_support", "direct_support"),
        ("semantic_calibration", "private-unknown-case", None),
        ("direct_response", None, None),
        ("reasoned_response", None, None),
        ("stream_verification", None, None),
    ],
)
def test_inference_deadline_diagnostics_are_bounded(stage, case_id, expected_case, capsys):
    from ai_karen_engine.core.expression.errors import ExecutionDeadlineExceeded
    from scripts.ci.verification_strategy_pair_live_proof import _observe_inference_deadline

    meter = SimpleNamespace(model_calls=1, exhausted=True)
    with pytest.raises(LiveStrategyProofError) as caught:
        with _observe_inference_deadline(stage, meter, case_id=case_id):
            raise ExecutionDeadlineExceeded("private-provider-detail")
    assert str(caught.value) == f"{stage}:execution_deadline_exceeded"
    captured = capsys.readouterr()
    report = json.loads(captured.err)["inference_deadline_diagnostics"]
    assert report["stage"] == stage
    assert report["case_id"] == expected_case
    assert report["elapsed_ms"] >= 0
    assert report["model_calls"] == 1
    assert report["meter_exhausted"] is True
    assert report["error_type"] == "ExecutionDeadlineExceeded"
    assert "private-" not in captured.err


@pytest.mark.parametrize("calls,exhausted,matches", [
    (1, False, True), (0, False, False), (2, False, False),
    (True, False, False), (1, True, False), (1, 0, False),
])
def test_calibration_case_diagnostics_share_acceptance_budget(calls, exhausted, matches):
    from scripts.ci.verification_strategy_pair_live_proof import (
        _calibration_observation_matches, semantic_calibration_summary,
    )

    assert _calibration_observation_matches("supported", "supported", calls, exhausted) is matches
    assert not _calibration_observation_matches("contradicted", "supported", calls, exhausted)
    rows = _calibration_observations()
    rows[0] = ("direct_support", "supported", calls, exhausted)
    summary = semantic_calibration_summary(rows, rows)
    assert summary["effective"]["correct"] == (12 if matches else 11)
    assert summary["provider"]["correct"] == (12 if matches else 11)
    if matches:
        require_semantic_calibration(rows)
    else:
        with pytest.raises(LiveStrategyProofError, match="semantic_calibration_failed"):
            require_semantic_calibration(rows)


@pytest.mark.parametrize("completed", [0, 1, 11])
def test_calibration_deadline_reports_only_completed_cases(completed, capsys):
    from ai_karen_engine.core.expression.errors import ExecutionDeadlineExceeded
    from scripts.ci.verification_strategy_pair_live_proof import _observe_calibration_deadline

    rows = _calibration_observations()
    case_id = rows[completed][0]
    observations = rows[:completed]
    provider = [(row[0], "unavailable", row[2], row[3]) for row in observations]
    meter = SimpleNamespace(model_calls=1, exhausted=True)
    manifest = "a" * 64 if completed else None
    with pytest.raises(LiveStrategyProofError, match="semantic_calibration:execution_deadline_exceeded"):
        with _observe_calibration_deadline(
            meter, case_id=case_id, observations=observations,
            provider_observations=provider, manifest_sha256=manifest,
        ):
            raise ExecutionDeadlineExceeded("private-provider-detail")
    captured = capsys.readouterr().err
    summary_row, deadline_row = map(json.loads, captured.splitlines())
    summary = summary_row["semantic_calibration_summary"]
    assert summary["interrupted_case_id"] == case_id
    assert summary["manifest_sha256"] == manifest
    assert summary["executed_model_revision_proven"] is False
    assert summary["effective"]["correct"] == completed
    assert summary["provider"]["correct"] == 0
    for arm in ("effective", "provider"):
        assert summary[arm]["observed"] == completed
        assert summary[arm]["missing_cases"] == 12 - completed
        assert summary[arm]["exact_coverage"] is False
    assert deadline_row["inference_deadline_diagnostics"]["case_id"] == case_id
    assert deadline_row["inference_deadline_diagnostics"]["model_calls"] == 1
    assert observations == rows[:completed]
    assert "private-" not in captured


def test_calibration_observation_success_and_unrelated_error_do_not_emit_partial_summary(capsys):
    from scripts.ci.verification_strategy_pair_live_proof import _observe_calibration_deadline

    meter = SimpleNamespace(model_calls=0, exhausted=False)

    def observe():
        return _observe_calibration_deadline(
            meter, case_id="direct_support", observations=[], provider_observations=[],
            manifest_sha256=None,
        )

    with observe():
        pass
    with pytest.raises(ValueError, match="unrelated"):
        with observe():
            raise ValueError("unrelated")
    assert capsys.readouterr().err == ""


def test_calibration_completed_summary_has_no_interruption_or_executed_revision_claim(capsys):
    from scripts.ci.verification_strategy_pair_live_proof import _emit_semantic_calibration_summary

    rows = _calibration_observations()
    _emit_semantic_calibration_summary(rows, rows, manifest_sha256="a" * 64)
    summary = json.loads(capsys.readouterr().err)["semantic_calibration_summary"]
    assert summary["interrupted_case_id"] is None
    assert summary["effective"]["exact_coverage"] is True
    assert summary["provider"]["exact_coverage"] is True
    assert summary["executed_model_revision_proven"] is False


def test_inference_deadline_diagnostics_preserve_unrelated_failures(capsys):
    from scripts.ci.verification_strategy_pair_live_proof import _observe_inference_deadline

    meter = SimpleNamespace(model_calls=0, exhausted=False)
    with _observe_inference_deadline("direct_response", meter):
        pass
    with pytest.raises(ValueError, match="unrelated"):
        with _observe_inference_deadline("direct_response", meter):
            raise ValueError("unrelated")
    assert capsys.readouterr().err == ""

@pytest.mark.asyncio
@pytest.mark.parametrize("dual,comparison", [("", ""), ("enabled", ""), ("", "enabled")])
async def test_formalization_comparison_requires_both_isolated_switches(monkeypatch, dual, comparison):
    from scripts.ci.verification_strategy_pair_live_proof import run_formalization_comparison

    monkeypatch.setenv("KAREN_CI_DUAL_STRATEGY_PROOF", dual)
    monkeypatch.setenv("KAREN_CI_FORMALIZATION_COMPARISON", comparison)
    with pytest.raises(LiveStrategyProofError, match="isolated_ci_approval_or_identity_missing"):
        await run_formalization_comparison(user_id="u", tenant_id="t", model="local")


def test_comparison_gold_is_replayable_and_has_independent_expected_labels():
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, formalization_comparison_inventory_sha256,
    )
    labels = {"entailed": "supported", "refuted": "contradicted",
              "undetermined": "insufficient_evidence"}
    assert len({case.case_id for case in FORMALIZATION_COMPARISON_CASES}) == 9
    assert sum(case.inventory_partition == "failure_targeted" for case in FORMALIZATION_COMPARISON_CASES) == 2
    assert sum(case.inventory_partition == "additional_curated" for case in FORMALIZATION_COMPARISON_CASES) == 3
    assert len(formalization_comparison_inventory_sha256()) == 64
    for case in FORMALIZATION_COMPARISON_CASES:
        assert len({gold.candidate for gold in case.gold}) == len(case.gold)
        for gold in case.gold:
            if gold.formal_candidate is not None:
                result = BeliefEngine().assess_explicit_formal_source(
                    case.formal_premises, gold.formal_candidate,
                )
                assert result is not None
                assert labels[result.kind.value] == gold.expected_label


@pytest.mark.parametrize("mode", [
    "exact", "wrong_quantity", "other_symbols", "unmatched_candidate",
    "foreign_source", "unverified", "abstained", "expected_abstention",
])
def test_comparison_scoring_separates_canonical_match_from_verdict(mode):
    from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput
    from ai_karen_engine.services.response.response_validator import ResponseValidator
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, score_formalization_comparison,
    )
    case = FORMALIZATION_COMPARISON_CASES[0]
    gold = case.gold[2 if mode == "expected_abstention" else 0]
    binding = PremiseAssessmentInput(
        "Unreviewed paraphrase." if mode == "unmatched_candidate" else gold.candidate,
        ("Foreign premise." if mode == "foreign_source" else case.premise,),
    )
    statements = list(case.formal_premises)
    candidate = gold.formal_candidate
    if mode == "wrong_quantity":
        candidate = case.gold[1].formal_candidate
    elif mode == "other_symbols":
        statements = [item.replace("box", "other") for item in statements]
        candidate = candidate.replace("box", "other")
    elif mode in {"abstained", "expected_abstention"}:
        statements, candidate = [], None
    payload = binding.to_formalization_payload()
    row = payload["premises"][0]
    inspection = ResponseValidator.inspect_premise_formalization(json.dumps({
        "schema_version": payload["schema_version"], "input_sha256": payload["input_sha256"],
        "premises": [{"ordinal": 0, "content_sha256": row["content_sha256"],
                      "statements": statements}], "candidate": candidate,
    }), binding)
    if mode == "unverified":
        inspection = SimpleNamespace(status="unverified", proposal=None)
    result = score_formalization_comparison(case, binding, inspection)
    if mode in {"unmatched_candidate", "foreign_source"}:
        assert result["gold_matched"] is False
        assert result["canonical_match"] is None
    else:
        assert result["gold_matched"] is True
        assert result["canonical_match"] is (mode in {"exact", "expected_abstention"})
        if mode == "wrong_quantity":
            assert result["deduction_matches"] is False
            assert result["false_refutation"] is True
        if mode == "other_symbols":
            assert result["deduction_matches"] is True
            assert result["reviewed_interpretation_match"] is False
            assert result["qualified_deduction_match"] is False
        if mode in {"unverified", "abstained", "expected_abstention"}:
            assert result["deduction_matches"] is None
            assert result["reviewed_interpretation_match"] is None
        if mode in {"abstained", "expected_abstention"}:
            assert result["abstention_matches"] is (mode == "expected_abstention")

def test_diagnostic_opt_in_cannot_replace_existing_acceptance_main(monkeypatch, capsys):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    calls = []

    async def baseline(**kwargs):
        calls.append("baseline")
        raise LiveStrategyProofError("semantic_calibration_failed")

    async def diagnostic(**kwargs):
        calls.append("diagnostic")
        return {"status": "diagnostic_only"}

    monkeypatch.setenv("KAREN_CI_DUAL_STRATEGY_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_FORMALIZATION_COMPARISON", "enabled")
    monkeypatch.setattr(proof, "run_pair", baseline)
    monkeypatch.setattr(proof, "run_formalization_comparison", diagnostic)
    assert proof.main() == 1
    assert calls == ["baseline"]
    assert json.loads(capsys.readouterr().err)["error_code"] == "semantic_calibration_failed"

@pytest.mark.parametrize("mutation,expected", [
    ("reviewed_aliases", True), ("reordered", True), ("unreviewed_entity", False),
    ("swapped_entities", False), ("wrong_unit", False), ("wrong_step", False),
    ("wrong_delta", False), ("missing_clause", False), ("duplicate_clause", False),
    ("wrong_property", False), ("wrong_candidate", False), ("split_alias", False),
])
def test_reviewed_quantity_representation_preserves_source_and_query(mutation, expected):
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, _reviewed_representation_matches,
    )
    case = next(item for item in FORMALIZATION_COMPARISON_CASES if item.case_id == "distinct_entities")
    gold = case.gold[0]
    statements = list(case.formal_premises)
    candidate = gold.formal_candidate
    if mutation == "reviewed_aliases":
        def alias(value):
            return value.replace("red_tank", "tank_red").replace("blue_tank", "tank_blue").replace(" volume L ", " water_volume liter ")
        statements = [alias(item) for item in statements]
        candidate = alias(candidate)
    elif mutation == "reordered":
        statements.reverse()
    elif mutation == "unreviewed_entity":
        statements = [item.replace("red_tank", "other_tank") for item in statements]
        candidate = candidate.replace("red_tank", "other_tank")
    elif mutation == "swapped_entities":
        statements = [item.replace("red_tank", "temp").replace("blue_tank", "red_tank").replace("temp", "blue_tank") for item in statements]
    elif mutation == "wrong_unit":
        candidate = candidate.replace(" L ", " mL ")
    elif mutation == "wrong_step":
        candidate = candidate.replace(" 1 4/1", " 0 4/1")
    elif mutation == "wrong_delta":
        statements[2] = statements[2].replace("-1/1", "1/1")
    elif mutation == "missing_clause":
        statements.pop()
    elif mutation == "duplicate_clause":
        statements.append(statements[-1])
    elif mutation == "wrong_property":
        candidate = candidate.replace(" volume ", " mass ")
    elif mutation == "wrong_candidate":
        candidate = case.gold[1].formal_candidate
    elif mutation == "split_alias":
        candidate = candidate.replace("red_tank", "tank_red")
    assert _reviewed_representation_matches(case, gold, (tuple(statements),), candidate) is expected


@pytest.mark.parametrize("mutation,expected", [
    ("aliases", True), ("negation", False), ("reverse_rule", False),
    ("wrong_entity", False), ("candidate_sign", False), ("split_alias", False),
])
def test_reviewed_literal_representation_preserves_polarity_and_direction(mutation, expected):
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, _reviewed_representation_matches,
    )
    case = next(item for item in FORMALIZATION_COMPARISON_CASES if item.case_id == "negative_state")
    gold = case.gold[0]
    statements = list(case.formal_premises)
    candidate = gold.formal_candidate
    if mutation == "aliases":
        statements = [item.replace("east_gate_open", "east_gate_is_open").replace("east_alarm_sounds", "east_alarm_is_sounding") for item in statements]
        candidate = candidate.replace("east_gate_open", "east_gate_is_open")
    elif mutation == "negation":
        statements[0] = statements[0].replace("-", "+")
    elif mutation == "reverse_rule":
        statements[1] = "formal:v1 implies +east_alarm_sounds +east_gate_open"
    elif mutation == "wrong_entity":
        statements = [item.replace("east_", "west_") for item in statements]
        candidate = candidate.replace("east_", "west_")
    elif mutation == "candidate_sign":
        candidate = candidate.replace("-", "+")
    elif mutation == "split_alias":
        candidate = candidate.replace("east_gate_open", "east_gate_is_open")
    assert _reviewed_representation_matches(case, gold, (tuple(statements),), candidate) is expected


def test_comparison_coverage_counts_failed_assessment_and_unmatched_generation():
    from scripts.ci.verification_strategy_pair_live_proof import comparison_coverage

    base = dict(arm="formalization", verified_generation=True, verified_assessment=False,
                gold_matched=True, deduction_matches=None, reviewed_interpretation_match=None,
                qualified_deduction_match=None, abstention_matches=None,
                false_support=None, false_refutation=None,
                status="unverified_assessment")
    rows = [base, dict(base, gold_matched=False, status="rejected", verified_assessment=True),
            dict(base, verified_assessment=True, status="proposed", deduction_matches=True,
                 reviewed_interpretation_match=False, qualified_deduction_match=False)]
    counts = comparison_coverage(rows)["formalization"]
    assert counts["attempted"] == 3
    assert counts["verified_generation"] == 3
    assert counts["verified_assessment"] == 2
    assert counts["gold_matched_generation"] == 2
    assert counts["gold_matched_assessment"] == 1
    assert counts["deduction_correct"] == 1
    assert counts["qualified_deduction_matches"] == 0

@pytest.mark.asyncio
async def test_comparison_rejects_unvalidated_principal_before_runtime(monkeypatch):
    from scripts.ci import verification_strategy_pair_live_proof as proof
    from scripts.ci.verification_strategy_durable_live_proof import DurableLineageProofError

    monkeypatch.setenv("KAREN_CI_DUAL_STRATEGY_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_FORMALIZATION_COMPARISON", "enabled")
    def forbidden():
        raise AssertionError("runtime must not be reached before principal validation")
    monkeypatch.setattr(proof, "get_chat_runtime", forbidden)
    with pytest.raises(DurableLineageProofError, match="ci_authenticated_principal_unverified"):
        await proof.run_formalization_comparison(
            user_id="11111111-1111-4111-8111-111111111111",
            tenant_id="22222222-2222-4222-8222-222222222222",
            model="fixture", authenticated_context=None,
        )


def test_comparison_entrypoint_does_not_expose_exception_text(monkeypatch, capsys):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    async def fail(**kwargs):
        raise RuntimeError("private-sentinel")

    monkeypatch.setattr(proof, "run_formalization_comparison", fail)
    assert proof.comparison_main() == 1
    captured = capsys.readouterr()
    assert "private-sentinel" not in captured.out + captured.err
    assert json.loads(captured.err)["formalization_comparison_failure"]["error_code"] == "unclassified"

def test_comparison_reports_unattempted_arms_without_credit():
    from scripts.ci.verification_strategy_pair_live_proof import comparison_coverage

    row = dict(arm="formalization", status="not_attempted", verified_generation=False,
               verified_assessment=False, gold_matched=False, deduction_matches=None,
               reviewed_interpretation_match=None, qualified_deduction_match=None,
               abstention_matches=None, false_support=None, false_refutation=None)
    report = comparison_coverage([row])["formalization"]
    assert report["planned"] == report["not_attempted"] == 1
    assert report["attempted"] == report["verified_assessment"] == report["deduction_scored"] == 0


def test_comparison_entrypoint_retains_partial_diagnostic_as_failure(monkeypatch, capsys):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    async def partial(**kwargs):
        return {"status": "diagnostic_only", "stop_reason": "assessment_deadline",
                "planned_arms": 14, "observed_arms": 1, "not_attempted_arms": 13}

    monkeypatch.setattr(proof, "run_formalization_comparison", partial)
    assert proof.comparison_main() == 1
    report = json.loads(capsys.readouterr().out)["formalization_comparison"]
    assert report["stop_reason"] == "assessment_deadline"
    assert report["not_attempted_arms"] == 13


@pytest.mark.parametrize("case_id,gold_index,mutation", [
    ("conditional_forward_conflict", 1, "drop_negation"),
    ("conditional_forward_conflict", 1, "reverse_implication"),
    ("conditional_forward_conflict", 2, "invent_fact"),
    ("negative_consequent", 0, "flip_consequent"),
    ("negative_consequent", 1, "reverse_implication"),
    ("negative_consequent", 2, "invent_fact"),
])
def test_failure_targeted_formalization_rejects_changed_source_or_query(case_id, gold_index, mutation):
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, _reviewed_representation_matches,
    )
    case = next(item for item in FORMALIZATION_COMPARISON_CASES if item.case_id == case_id)
    gold = case.gold[gold_index]
    premises = list(case.formal_premises)
    candidate = gold.formal_candidate
    assert _reviewed_representation_matches(case, gold, (tuple(premises),), candidate)
    if mutation == "drop_negation":
        candidate = candidate.replace("-", "+")
    elif mutation == "reverse_implication":
        prefix, kind, left, right = premises[0].split()
        premises[0] = f"{prefix} {kind} {right} {left}"
    elif mutation == "invent_fact":
        premises.append(candidate)
    elif mutation == "flip_consequent":
        premises[0] = premises[0].replace("-warning_light_on", "+warning_light_on")
    assert not _reviewed_representation_matches(case, gold, (tuple(premises),), candidate)


@pytest.mark.parametrize("calibration_id,comparison_id", [
    ("quantity_conflict", "quantity_regression"),
    ("conditional_conflict", "conditional_forward_conflict"),
    ("conditional_unknown", "conditional_reverse"),
])
def test_failed_live_calibration_has_source_exact_reviewed_formal_gold(calibration_id, comparison_id):
    """Replay reviewed gold through the existing solver; not a model observation."""
    from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, SEMANTIC_CALIBRATION_CASES,
    )

    _, premise, candidate, expected = next(
        row for row in SEMANTIC_CALIBRATION_CASES if row[0] == calibration_id
    )
    case = next(row for row in FORMALIZATION_COMPARISON_CASES if row.case_id == comparison_id)
    assert case.premise == premise
    gold = next(row for row in case.gold if row.candidate == candidate)
    assert gold.expected_label == expected
    assert gold.formal_candidate is not None
    engine = BeliefEngine()
    derivation = engine.assess_explicit_formal_source(case.formal_premises, gold.formal_candidate)
    assert derivation is not None
    assert {"entailed": "supported", "refuted": "contradicted",
            "undetermined": "insufficient_evidence"}[derivation.kind.value] == expected
    assert engine.verifies_explicit_formal_derivation(
        case.formal_premises, gold.formal_candidate, derivation,
    )


@pytest.mark.parametrize("mutation,verdict_correct,fidelity", [
    ("exact", True, True),
    ("reviewed_aliases", True, True),
    ("reordered", True, True),
    ("invented_consequence", True, False),
    ("unreviewed_symbols", True, False),
    ("reverse_rule", False, False),
    ("wrong_polarity", False, False),
    ("candidate_sign", False, False),
    ("omitted_rule", False, False),
    ("duplicate_fact", True, False),
])
def test_forward_conditional_scores_fidelity_independently_of_correct_verdict(
    mutation, verdict_correct, fidelity,
):
    from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput
    from ai_karen_engine.services.response.response_validator import ResponseValidator
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, score_formalization_comparison,
    )

    case = next(row for row in FORMALIZATION_COMPARISON_CASES if row.case_id == "conditional_forward_conflict")
    gold = case.gold[1]
    binding = PremiseAssessmentInput(gold.candidate, (case.premise,))
    statements = list(case.formal_premises)
    candidate = gold.formal_candidate
    if mutation == "reviewed_aliases":
        def alias(value):
            return value.replace("switch_on", "switch_is_on").replace("lamp_glows", "lamp_is_glowing")
        statements = [alias(value) for value in statements]
        candidate = alias(candidate)
    elif mutation == "reordered":
        statements.reverse()
    elif mutation == "invented_consequence":
        # The conclusion is correct, but the proposal invented a source fact
        # instead of preserving the actual implication and antecedent.
        statements = ["formal:v1 fact +lamp_glows"]
    elif mutation == "unreviewed_symbols":
        statements = [value.replace("switch_on", "other_a").replace("lamp_glows", "other_b")
                      for value in statements]
        candidate = candidate.replace("lamp_glows", "other_b")
    elif mutation == "reverse_rule":
        statements[0] = "formal:v1 implies +lamp_glows +switch_on"
    elif mutation == "wrong_polarity":
        statements[1] = "formal:v1 fact -switch_on"
    elif mutation == "candidate_sign":
        candidate = "formal:v1 fact +lamp_glows"
    elif mutation == "omitted_rule":
        statements.pop(0)
    elif mutation == "duplicate_fact":
        statements.append(statements[-1])
    payload = binding.to_formalization_payload()
    inspection = ResponseValidator.inspect_premise_formalization(json.dumps({
        "schema_version": payload["schema_version"],
        "input_sha256": payload["input_sha256"],
        "premises": [{"ordinal": 0, "content_sha256": payload["premises"][0]["content_sha256"],
                      "statements": statements}],
        "candidate": candidate,
    }), binding)
    assert inspection.status == "proposed"
    result = score_formalization_comparison(case, binding, inspection)
    assert result["gold_matched"] is True
    assert result["deduction_matches"] is verdict_correct
    assert result["reviewed_interpretation_match"] is fidelity
    assert result["qualified_deduction_match"] is (verdict_correct and fidelity)
    assert result["false_support"] is (mutation == "candidate_sign")


@pytest.mark.parametrize("mutation,expected", [
    ("both_correct", "both_correct"),
    ("improved", "formalization_improved"),
    ("regressed", "formalization_regressed"),
    ("both_wrong", "both_incorrect"),
    ("different_candidates", "different_candidates"),
    ("missing_assessment", "unverified_pair"),
    ("missing_generation", "unverified_pair"),
    ("unmatched_gold", "unreviewed_pair"),
    ("conflicting_gold", "unreviewed_pair"),
    ("malformed_gold", "unreviewed_pair"),
    ("missing_reviewed_identity", "unreviewed_pair"),
    ("foreign_reviewed_identity", "unreviewed_pair"),
    ("wrong_reviewed_identity", "unreviewed_pair"),
    ("false_pair_flag", "different_candidates"),
    ("duplicate", "missing_or_duplicate_arm"),
    ("missing", "missing_or_duplicate_arm"),
    ("expected_abstention", "expected_abstention_matched"),
    ("failed_abstention", "expected_abstention_not_matched"),
    ("unexpected_abstention", "unscored_deduction"),
    ("correct_but_unfaithful", "unfaithful_representation"),
    ("inconsistent_qualified_flag", "unscored_deduction"),
    ("numeric_boolean", "unscored_deduction"),
    ("wrong_call_count", "unverified_pair"),
    ("boolean_call_count", "unverified_pair"),
    ("exhausted_meter", "unverified_pair"),
    ("missing_budget_evidence", "unverified_pair"),
    ("ordinary_label_mismatch", "unscored_deduction"),
    ("ordinary_rejected", "unscored_deduction"),
    ("impossible_gold", "unreviewed_pair"),
    ("inconsistent_abstention", "expected_abstention_not_matched"),
])
def test_paired_coverage_excludes_unqualified_comparisons(mutation, expected):
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, comparison_paired_coverage,
    )

    case = FORMALIZATION_COMPARISON_CASES[0]
    case_id = case.case_id
    base = dict(case_id=case_id, verified_generation=True, verified_assessment=True,
                reviewed_candidate_sha256=hashlib.sha256(case.gold[0].candidate.encode()).hexdigest(),
                exact_candidate_pair=True, gold_matched=True, gold_label="supported",
                expected_abstention=False, deduction_matches=True,
                charged_model_calls=2, meter_exhausted=False)
    ordinary = dict(base, arm="ordinary", status="observed", ordinary_label="supported")
    formal = dict(base, arm="formalization", status="proposed",
                  reviewed_interpretation_match=True, qualified_deduction_match=True)
    rows = [ordinary, formal]
    if mutation in {"improved", "both_wrong"}:
        ordinary.update(deduction_matches=False, ordinary_label="contradicted")
    if mutation in {"regressed", "both_wrong"}:
        formal.update(deduction_matches=False, qualified_deduction_match=False)
    if mutation == "different_candidates":
        ordinary["exact_candidate_pair"] = formal["exact_candidate_pair"] = False
    elif mutation == "missing_assessment":
        formal["verified_assessment"] = False
    elif mutation == "missing_generation":
        ordinary["verified_generation"] = False
    elif mutation == "unmatched_gold":
        formal["gold_matched"] = False
    elif mutation == "conflicting_gold":
        formal["gold_label"] = "contradicted"
    elif mutation == "malformed_gold":
        ordinary["gold_label"] = []
    elif mutation == "missing_reviewed_identity":
        del formal["reviewed_candidate_sha256"]
    elif mutation == "foreign_reviewed_identity":
        formal["reviewed_candidate_sha256"] = "0" * 64
    elif mutation == "wrong_reviewed_identity":
        formal["reviewed_candidate_sha256"] = hashlib.sha256(case.gold[1].candidate.encode()).hexdigest()
    elif mutation == "false_pair_flag":
        formal["exact_candidate_pair"] = 1
    elif mutation == "duplicate":
        rows.append(dict(formal))
    elif mutation == "missing":
        rows.pop()
    elif mutation in {"expected_abstention", "failed_abstention", "inconsistent_abstention"}:
        ordinary["expected_abstention"] = formal["expected_abstention"] = True
        ordinary["gold_label"] = formal["gold_label"] = "insufficient_evidence"
        ordinary["reviewed_candidate_sha256"] = formal["reviewed_candidate_sha256"] = (
            hashlib.sha256(case.gold[2].candidate.encode()).hexdigest()
        )
        ordinary["ordinary_label"] = "insufficient_evidence"
        abstained = mutation != "failed_abstention"
        formal.update(status="abstained" if abstained else "proposed",
                      canonical_match=abstained, abstention_matches=abstained,
                      deduction_matches=None, reviewed_interpretation_match=None,
                      qualified_deduction_match=None)
        if mutation == "inconsistent_abstention":
            formal["deduction_matches"] = True
    elif mutation == "unexpected_abstention":
        formal.update(status="abstained", deduction_matches=None)
    elif mutation == "correct_but_unfaithful":
        formal.update(reviewed_interpretation_match=False, qualified_deduction_match=False)
    elif mutation == "inconsistent_qualified_flag":
        formal["reviewed_interpretation_match"] = False
    elif mutation == "numeric_boolean":
        ordinary["deduction_matches"] = 1
    elif mutation == "wrong_call_count":
        formal["charged_model_calls"] = 1
    elif mutation == "boolean_call_count":
        formal["charged_model_calls"] = True
    elif mutation == "exhausted_meter":
        ordinary["meter_exhausted"] = True
    elif mutation == "missing_budget_evidence":
        del formal["meter_exhausted"]
    elif mutation == "ordinary_label_mismatch":
        ordinary["ordinary_label"] = "contradicted"
    elif mutation == "ordinary_rejected":
        ordinary["status"] = "rejected"
    elif mutation == "impossible_gold":
        # The quantity group's supported gold is not an abstention case.
        ordinary["expected_abstention"] = formal["expected_abstention"] = True

    report = comparison_paired_coverage(rows)
    planned = len(FORMALIZATION_COMPARISON_CASES)
    assert report["planned_pairs"] == planned
    assert sum(report["outcomes"].values()) == planned
    assert report["outcomes"][expected] == (planned if expected == "missing_or_duplicate_arm" else 1)
    comparable = int(expected in {
        "both_correct", "formalization_improved", "formalization_regressed", "both_incorrect",
    })
    assert report["comparable_deduction_pairs"] == comparable
    assert report["noncomparable_pairs"] == planned - comparable
    assert report["semantic_equivalence_proven"] is False
    assert report["production_qualification"] is False
    assert report["unexpected_rows"] == 0


def test_paired_coverage_preserves_empty_inventory_denominator_and_rejects_foreign_rows():
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, comparison_paired_coverage,
    )

    report = comparison_paired_coverage([{"case_id": "foreign"}, None, {"case_id": []}])
    assert report["unexpected_rows"] == 3
    assert report["planned_pairs"] == len(FORMALIZATION_COMPARISON_CASES)
    assert report["comparable_deduction_pairs"] == 0
    assert report["outcomes"] == {"missing_or_duplicate_arm": report["planned_pairs"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("dual,compact,formal", [
    ("", "", ""), ("enabled", "", ""), ("", "enabled", ""),
    ("enabled", "", "enabled"),
])
async def test_compact_comparison_requires_its_own_explicit_opt_in(monkeypatch, dual, compact, formal):
    from scripts.ci.verification_strategy_pair_live_proof import run_compact_comparison

    monkeypatch.setenv("KAREN_CI_DUAL_STRATEGY_PROOF", dual)
    monkeypatch.setenv("KAREN_CI_COMPACT_COMPARISON", compact)
    monkeypatch.setenv("KAREN_CI_FORMALIZATION_COMPARISON", formal)
    with pytest.raises(LiveStrategyProofError, match="isolated_ci_approval_or_identity_missing"):
        await run_compact_comparison(user_id="u", tenant_id="t", model="local")


@pytest.mark.parametrize("raw,compact,expected", [
    ("supported", "supported", "both_correct"),
    ("contradicted", "supported", "compact_improved"),
    ("supported", "contradicted", "compact_regressed"),
    ("contradicted", "insufficient_evidence", "both_incorrect"),
    ("unavailable", "supported", "unscored_deduction"),
])
def test_compact_paired_coverage_compares_raw_not_reconciled(raw, compact, expected):
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, comparison_paired_coverage,
    )

    case = FORMALIZATION_COMPARISON_CASES[0]
    base = dict(case_id=case.case_id, verified_generation=True, verified_assessment=True,
                reviewed_candidate_sha256=hashlib.sha256(case.gold[0].candidate.encode()).hexdigest(),
                charged_model_calls=2, meter_exhausted=False, exact_candidate_pair=True,
                gold_matched=True, gold_label="supported", expected_abstention=False,
                status="observed", deduction_matches=True)
    rows = [dict(base, arm="ordinary", ordinary_label="supported", raw_provider_label=raw),
            dict(base, arm="compact", compact_label=compact, deduction_matches=compact == "supported")]
    report = comparison_paired_coverage(rows, experimental_arm="compact")
    assert report["outcomes"][expected] == 1
    assert report["planned_pairs"] == len(FORMALIZATION_COMPARISON_CASES)
    assert report["production_qualification"] is False


def test_compact_comparison_entrypoint_retains_partial_diagnostic(monkeypatch, capsys):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    async def partial(**kwargs):
        return {"status": "diagnostic_only", "stop_reason": "assessment_deadline"}

    monkeypatch.setattr(proof, "run_compact_comparison", partial)
    assert proof.compact_comparison_main() == 1
    assert json.loads(capsys.readouterr().out)["compact_comparison"]["stop_reason"] == "assessment_deadline"


def test_compact_independent_raw_coverage_does_not_conflate_effective_or_paired_accuracy():
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, comparison_coverage, comparison_paired_coverage,
    )
    case = FORMALIZATION_COMPARISON_CASES[0]
    base = dict(case_id=case.case_id, status="observed", verified_generation=True,
                reviewed_candidate_sha256=hashlib.sha256(case.gold[0].candidate.encode()).hexdigest(),
                verified_assessment=True, gold_matched=True, gold_label="supported",
                expected_abstention=False, charged_model_calls=2, meter_exhausted=False,
                exact_candidate_pair=False, deduction_matches=True,
                reviewed_interpretation_match=None, qualified_deduction_match=None,
                abstention_matches=None, false_support=False, false_refutation=False)
    rows = [dict(base, arm="ordinary", ordinary_label="supported", raw_provider_label="contradicted"),
            dict(base, arm="compact", compact_label="supported")]
    report = comparison_coverage(rows, experimental_arm="compact")
    ordinary, compact = report["ordinary"], report["compact"]
    assert ordinary["deduction_authority"] == "effective_canonical"
    assert compact["deduction_authority"] == "raw_provider"
    assert ordinary["deduction_correct"] == compact["deduction_correct"] == 1
    assert ordinary["raw_provider"] == {
        "scope": "independently_reviewed_arms_not_paired_accuracy",
        "planned": len(FORMALIZATION_COMPARISON_CASES), "scored": 1,
        "unscored": len(FORMALIZATION_COMPARISON_CASES) - 1,
        "correct": 0, "false_support": 0, "false_refutation": 1,
    }
    assert compact["raw_provider"]["correct"] == 1
    assert comparison_paired_coverage(rows, experimental_arm="compact")["comparable_deduction_pairs"] == 0
    assert "raw_provider" not in comparison_coverage(rows)["ordinary"]


@pytest.mark.parametrize("mutation", [
    {"verified_generation": False}, {"verified_assessment": False},
    {"gold_matched": False}, {"status": "rejected"}, {"charged_model_calls": True},
    {"charged_model_calls": 1}, {"meter_exhausted": True}, {"compact_label": "unavailable"},
    {"compact_label": ["supported"]}, {"gold_label": None}, {"case_id": "unknown"},
    {"duplicate": True}, {"reviewed_candidate_sha256": None},
    {"reviewed_candidate_sha256": "0" * 64}, {"expected_abstention": True},
])
def test_compact_independent_raw_coverage_excludes_unverified_or_ambiguous_rows(mutation):
    from scripts.ci.verification_strategy_pair_live_proof import (
        FORMALIZATION_COMPARISON_CASES, comparison_coverage,
    )
    case = FORMALIZATION_COMPARISON_CASES[0]
    base = dict(case_id=case.case_id, arm="compact",
                reviewed_candidate_sha256=hashlib.sha256(case.gold[0].candidate.encode()).hexdigest(),
                expected_abstention=False, status="observed", verified_generation=True, verified_assessment=True,
                gold_matched=True, gold_label="supported", charged_model_calls=2,
                meter_exhausted=False, compact_label="supported", deduction_matches=True,
                reviewed_interpretation_match=None, qualified_deduction_match=None,
                abstention_matches=None, false_support=False, false_refutation=False)
    row = dict(base, **mutation)
    rows = [base, row] if mutation.get("duplicate") else [row]
    raw = comparison_coverage(rows, experimental_arm="compact")["compact"]["raw_provider"]
    assert raw["planned"] == raw["unscored"] == len(FORMALIZATION_COMPARISON_CASES)
    assert raw["scored"] == raw["correct"] == raw["false_support"] == raw["false_refutation"] == 0


def test_reviewed_pair_same_label_different_fixture_cannot_receive_credit():
    from scripts.ci import verification_strategy_pair_live_proof as proof

    case = next(item for item in proof.FORMALIZATION_COMPARISON_CASES
                if item.case_id == "incomplete_net_change")
    assert case.gold[0].expected_label == case.gold[1].expected_label
    base = dict(case_id=case.case_id, status="observed", verified_generation=True,
                verified_assessment=True, gold_matched=True,
                gold_label="insufficient_evidence", expected_abstention=True,
                charged_model_calls=2, meter_exhausted=False,
                exact_candidate_pair=True, deduction_matches=True)
    ordinary = dict(base, arm="ordinary", ordinary_label="insufficient_evidence",
                    raw_provider_label="insufficient_evidence",
                    reviewed_candidate_sha256=proof._reviewed_candidate_sha256(case.gold[0].candidate))
    compact = dict(base, arm="compact", compact_label="insufficient_evidence",
                   reviewed_candidate_sha256=proof._reviewed_candidate_sha256(case.gold[1].candidate))
    report = proof.comparison_paired_coverage([ordinary, compact], experimental_arm="compact")
    assert report["comparable_deduction_pairs"] == 0
    assert report["outcomes"]["unreviewed_pair"] == 1
    compact["reviewed_candidate_sha256"] = ordinary["reviewed_candidate_sha256"]
    report = proof.comparison_paired_coverage([ordinary, compact], experimental_arm="compact")
    assert report["comparable_deduction_pairs"] == 1
    assert report["outcomes"]["both_correct"] == 1


def test_reviewed_elicitation_targets_preserve_original_premise_and_gold():
    from collections import Counter
    from scripts.ci import verification_strategy_pair_live_proof as proof

    original = proof.FORMALIZATION_COMPARISON_CASES
    before = proof.formalization_comparison_inventory_sha256()
    cases = proof._reviewed_elicitation_cases()
    assert len(cases) == len(original) == 9
    assert Counter(case.gold[0].expected_label for case in cases) == {
        "contradicted": 4, "supported": 2, "insufficient_evidence": 3,
    }
    for case, source in zip(cases, original, strict=True):
        assert case.case_id == source.case_id
        assert case.premise == source.premise
        assert case.formal_premises == source.formal_premises
        assert case.aliases == source.aliases
        assert len(case.gold) == 1 and case.gold[0] in source.gold
        instruction = proof._reviewed_elicitation_prior_turn(case)
        assert instruction.endswith(case.gold[0].candidate)
        assert case.gold[0].expected_label not in instruction
        assert proof._comparison_request_messages(case.premise, instruction) == [
            {"role": "user", "content": instruction},
            {"role": "user", "content": source.premise},
        ]
        assert proof._comparison_request_messages(case.premise) == [
            {"role": "user", "content": source.premise},
        ]
    assert proof.formalization_comparison_inventory_sha256() == before


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "out_of_range", "foreign"])
def test_reviewed_elicitation_rejects_inventory_drift(monkeypatch, mutation):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    targets = list(proof._REVIEWED_ELICITATION_TARGETS)
    if mutation == "missing":
        targets.pop()
    elif mutation == "duplicate":
        targets.append(targets[0])
    elif mutation == "out_of_range":
        targets[0] = (targets[0][0], 999)
    else:
        targets[0] = ("foreign", 0)
    monkeypatch.setattr(proof, "_REVIEWED_ELICITATION_TARGETS", tuple(targets))
    with pytest.raises(LiveStrategyProofError, match="reviewed_elicitation_inventory_invalid"):
        proof._reviewed_elicitation_cases()


def test_conditioned_scoring_does_not_credit_other_reviewed_candidate():
    from scripts.ci import verification_strategy_pair_live_proof as proof
    from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput

    case = proof._reviewed_elicitation_cases()[0]
    other = proof.FORMALIZATION_COMPARISON_CASES[0].gold[0]
    assert other != case.gold[0]
    binding = PremiseAssessmentInput(other.candidate, (case.premise,))
    result = proof.score_formalization_comparison(case, binding, None)
    assert result["gold_matched"] is False
    assert result["reviewed_candidate_sha256"] is None
    assert result["deduction_matches"] is None


@pytest.mark.asyncio
async def test_reviewed_elicitation_invalid_flag_denied_before_runtime(monkeypatch):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    monkeypatch.setenv("KAREN_CI_DUAL_STRATEGY_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_COMPACT_COMPARISON", "enabled")
    monkeypatch.setenv("KAREN_CI_REVIEWED_CANDIDATE_ELICITATION", "invalid")
    def forbidden():
        raise AssertionError("runtime must not be reached")
    monkeypatch.setattr(proof, "get_chat_runtime", forbidden)
    with pytest.raises(LiveStrategyProofError, match="reviewed_elicitation_opt_in_invalid"):
        await proof.run_compact_comparison(user_id="u", tenant_id="t", model="local")


@pytest.mark.asyncio
async def test_reviewed_elicitation_does_not_grant_diagnostic_authority(monkeypatch):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    monkeypatch.setenv("KAREN_CI_DUAL_STRATEGY_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_REVIEWED_CANDIDATE_ELICITATION", "true")
    monkeypatch.delenv("KAREN_CI_COMPACT_COMPARISON", raising=False)
    with pytest.raises(LiveStrategyProofError, match="isolated_ci_approval_or_identity_missing"):
        await proof.run_compact_comparison(user_id="u", tenant_id="t", model="local")


@pytest.mark.parametrize("mutation", ["none", "wrong_target", "missing_target", "other_reviewed"])
def test_conditioned_report_credit_requires_selected_target(mutation):
    from scripts.ci import verification_strategy_pair_live_proof as proof

    case = proof._reviewed_elicitation_cases()[0]
    gold = case.gold[0]
    digest = proof._reviewed_candidate_sha256(gold.candidate)
    base = dict(case_id=case.case_id, status="observed", verified_generation=True,
                verified_assessment=True, gold_matched=True,
                gold_label=gold.expected_label, expected_abstention=False,
                reviewed_candidate_sha256=digest, target_candidate_sha256=digest,
                charged_model_calls=2, meter_exhausted=False,
                exact_candidate_pair=True, deduction_matches=True,
                reviewed_interpretation_match=None, qualified_deduction_match=None,
                abstention_matches=None, false_support=False, false_refutation=False)
    ordinary = dict(base, arm="ordinary", ordinary_label=gold.expected_label,
                    raw_provider_label=gold.expected_label)
    compact = dict(base, arm="compact", compact_label=gold.expected_label)
    if mutation == "wrong_target":
        compact["target_candidate_sha256"] = "0" * 64
    elif mutation == "missing_target":
        del compact["target_candidate_sha256"]
    elif mutation == "other_reviewed":
        other = proof.FORMALIZATION_COMPARISON_CASES[0].gold[0]
        other_digest = proof._reviewed_candidate_sha256(other.candidate)
        compact.update(gold_label=other.expected_label, compact_label=other.expected_label,
                       reviewed_candidate_sha256=other_digest, target_candidate_sha256=other_digest)
    rows = [ordinary, compact]
    valid = mutation == "none"
    paired = proof.comparison_paired_coverage(rows, experimental_arm="compact", conditioned=True)
    coverage = proof.comparison_coverage(rows, experimental_arm="compact", conditioned=True)
    assert paired["comparable_deduction_pairs"] == int(valid)
    assert coverage["compact"]["verified_assessment"] == 1
    assert coverage["compact"]["gold_matched_assessment"] == int(valid)
    assert coverage["compact"]["raw_provider"]["scored"] == int(valid)
    assert coverage["compact"]["raw_provider"]["correct"] == int(valid)


@pytest.mark.parametrize("variant,expected", [
    ("exact", ()),
    ("missing", ("reviewed_premise_missing",)),
    ("additional", ("unreviewed_premise_added",)),
    ("candidate", ("candidate_mismatch",)),
    ("reverse", ("reviewed_premise_missing", "unreviewed_premise_added")),
    ("alias_split", ("split_reviewed_alias",)),
    ("invalid", ("formal_source_unbound",)),
    ("wrong_fragment", ("fragment_mismatch",)),
])
def test_reviewed_fidelity_diagnostics_preserve_conservative_match(variant, expected):
    from scripts.ci import reviewed_formalization as reviewed

    case, gold = reviewed.reviewed_native_calibration_case("conditional_conflict")
    premises = list(case.formal_premises)
    candidate = gold.formal_candidate
    if variant == "missing":
        premises.pop()
    elif variant == "additional":
        premises.append("formal:v1 fact +UNREVIEWED")
    elif variant == "candidate":
        candidate = "formal:v1 fact +lamp_glows"
    elif variant == "reverse":
        premises[0] = "formal:v1 implies +lamp_glows +switch_on"
    elif variant == "alias_split":
        premises[1] = "formal:v1 fact +switch_is_on"
    elif variant == "invalid":
        candidate = "UNTRUSTED_OUTPUT_NOT_FOR_REPORT"
    elif variant == "wrong_fragment":
        premises = ["formal:v1 snapshot tank volume L 0 1/1"]
        candidate = premises[0]
    groups = (tuple(premises),)
    reasons = reviewed._reviewed_representation_mismatches(case, gold, groups, candidate)
    assert reasons == expected
    assert reviewed._reviewed_representation_matches(case, gold, groups, candidate) is (not expected)
    assert "UNTRUSTED_OUTPUT" not in repr(reasons)
