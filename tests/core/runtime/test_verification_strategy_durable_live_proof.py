"""KCOG-01C1B2C3C adversarial source proof for durable real-model lineage.

These tests exercise only the readback validator. The Ollama production-image
workflow separately executes real authenticated inference and PostgreSQL reads.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationSnapshot,
)
from ai_karen_engine.services.database.repositories import Conversation, Message
from scripts.ci.verification_strategy_durable_live_proof import (
    DurableLineageProofError,
    verify_persisted_chain,
)

TENANT = "11111111-1111-4111-8111-111111111111"
USER = "22222222-2222-4222-8222-222222222222"
SESSION = "kcog_c3c_0123456789abcdef0123456789abcdef"
MODEL = "installed-test-model"


def _evidence(*, verify: bool = False) -> dict:
    action = "verify_then_respond" if verify else "respond_direct"
    topology = "reasoning" if verify else "direct"
    trajectory = SimpleNamespace(
        trajectory_id="traj-original",
        request_id="req-original",
        correlation_id="corr-original",
        conversation_id="33333333-3333-4333-8333-333333333333",
        policy_decision_id="policy-original",
        tenant_id=TENANT,
        user_id=USER,
        session_id=SESSION,
        execution_status="success",
        executed_topology=topology,
        completed_at=datetime.now(timezone.utc),
        error_code=None,
        actual_provider="ollama",
        actual_model=MODEL,
        degraded_mode=False,
        fallback_level=0,
        plugin_actions=[],
        metadata={
            "selected_strategy_decision_observation_v1": {
                "schema_version": "selected_strategy_decision_observation_v1",
                "decision_observation_id": "strategy-original",
                "trajectory_id": "traj-original",
                "feature_snapshot_id": "features-original",
                "policy_decision_id": "policy-original",
                "policy_version": "policy-v1",
                "selected_action": action,
                "ope_eligible": False,
            }
        },
    )
    strategy = SimpleNamespace(
        decision_type="respond_strategy",
        decision_observation_id="strategy-original",
        trajectory_id=trajectory.trajectory_id,
        feature_snapshot_id="features-original",
        behavior_policy_version="policy-v1",
        decision_id=trajectory.policy_decision_id,
        chosen_action=action,
        eligible_actions=(action,),
        ope_eligible=False,
        chosen_probability=None,
        action_probabilities={},
        tenant_id=TENANT,
        user_id=USER,
    )
    decision_topology = SimpleNamespace(
        decision_type="execution_topology",
        decision_observation_id="topology-original",
        trajectory_id=trajectory.trajectory_id,
        feature_snapshot_id=strategy.feature_snapshot_id,
        chosen_action=topology,
    )
    feature = SimpleNamespace(
        feature_snapshot_id=strategy.feature_snapshot_id,
        trajectory_id=trajectory.trajectory_id,
        tenant_id=TENANT,
        user_id=USER,
        request_id=trajectory.request_id,
        correlation_id=trajectory.correlation_id,
        metadata={"policy_decision_id": trajectory.policy_decision_id},
    )
    common = {
        "request_id": trajectory.request_id,
        "correlation_id": trajectory.correlation_id,
        "session_id": SESSION,
        "conversation_id": trajectory.conversation_id,
        "authorized_user_id": USER,
    }
    snapshot = ConversationSnapshot(
        conversation=Conversation(
            id=trajectory.conversation_id,
            user_id=USER,
            tenant_id=TENANT,
            session_id=SESSION,
        ),
        messages=(
            Message(
                id="user-message",
                conversation_id=trajectory.conversation_id,
                tenant_id=TENANT,
                role="user",
                content="User's source task.",
                metadata={**common, "transcript_actor": "user"},
            ),
            Message(
                id="assistant-message",
                conversation_id=trajectory.conversation_id,
                tenant_id=TENANT,
                role="assistant",
                content="Generated model answer.",
                metadata={
                    **common,
                    "transcript_actor": "assistant",
                    "trajectory_id": trajectory.trajectory_id,
                    "actual_provider": trajectory.actual_provider,
                    "actual_model": MODEL,
                    "fallback_level": 0,
                    "degraded_mode": False,
                },
            ),
        ),
    )
    outcome = {
        "source": "runtime.execution",
        "trajectory_id": trajectory.trajectory_id,
        "decision_observation_id": strategy.decision_observation_id,
        "tenant_id": TENANT,
        "user_id": USER,
        "request_id": trajectory.request_id,
        "correlation_id": trajectory.correlation_id,
        "session_id": SESSION,
        "conversation_id": trajectory.conversation_id,
        "status": "success",
        "response_completed": True,
        "persistence_success": True,
        "fallback_count": 0,
        "metadata": {
            "topology_decision_observation_id": "topology-original",
            "transcript_persistence_status": "persisted",
            "actual_provider": "ollama",
            "actual_model": MODEL,
            "model_calls": 1,
            "tool_calls": 0,
            "selected_strategy_execution": {
                "schema_version": "selected_strategy_execution_v1",
                "policy_decision_id": trajectory.policy_decision_id,
                "policy_version": "policy-v1",
                "selected_action": action,
                "status": "selected_runtime_path_observed",
                "provider_receipt_observed": True,
                "response_completed": True,
                "transcript_durable": True,
                "actual_provider": "ollama",
                "actual_model": MODEL,
                "independent_verification_proven": False,
                "dual_action_eligibility_established": False,
                "randomized_selection": False,
                "ope_eligible": False,
            },
        },
    }
    return {
        "trajectory": trajectory,
        "decisions": [decision_topology, strategy],
        "feature": feature,
        "outcomes": [outcome],
        "snapshot": snapshot,
        "tenant_id": TENANT,
        "user_id": USER,
        "session_id": SESSION,
        "model": MODEL,
    }


@pytest.mark.parametrize("verify", [False, True])
def test_exact_original_committed_chain_is_observational_only(verify: bool) -> None:
    proof = verify_persisted_chain(**_evidence(verify=verify))
    assert proof == {
        "status": "passed",
        "scope": "one_authenticated_real_model_durable_selected_turn",
        "transcript_messages": 2,
        "strategy_observations": 1,
        "execution_receipts": 1,
        "review_receipts": 0,
        "randomized_selection": False,
        "ope_eligible": False,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tenant_id", "foreign"),
        ("user_id", "foreign"),
        ("session_id", "foreign"),
        ("request_id", ""),
        ("execution_status", "cancelled"),
        ("completed_at", None),
        ("degraded_mode", True),
        ("fallback_level", 1),
        ("actual_model", "wrong-model"),
        ("plugin_actions", ["unauthorized-plugin"]),
    ],
)
def test_denied_trajectory_scope_or_execution(field: str, value: object) -> None:
    evidence = _evidence()
    setattr(evidence["trajectory"], field, value)
    with pytest.raises(
        DurableLineageProofError, match="trajectory_scope_or_execution_unverified"
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("decision_observation_id", "forged-strategy"),
        ("feature_snapshot_id", "forged-features"),
        ("policy_decision_id", "forged-policy"),
        ("policy_version", "forged-version"),
        ("selected_action", "verify_then_respond"),
        ("ope_eligible", True),
    ],
)
def test_strategy_reference_cannot_be_rewritten(field: str, value: object) -> None:
    evidence = _evidence()
    evidence["trajectory"].metadata[
        "selected_strategy_decision_observation_v1"
    ][field] = value
    with pytest.raises(
        DurableLineageProofError, match="persisted_strategy_reference_mismatch"
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ope_eligible", True),
        ("chosen_probability", 1.0),
        ("action_probabilities", {"respond_direct": 1.0}),
        ("eligible_actions", ("respond_direct", "verify_then_respond")),
        ("decision_id", "foreign-policy"),
    ],
)
def test_no_synthetic_ope_evidence(field: str, value: object) -> None:
    evidence = _evidence()
    setattr(evidence["decisions"][1], field, value)
    with pytest.raises(
        DurableLineageProofError,
        match="original_strategy_not_proven_or_ope_ineligible",
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("request_id", "other-request"),
        ("correlation_id", "other-correlation"),
        ("session_id", "other-session"),
        ("authorized_user_id", "other-user"),
        ("transcript_actor", "assistant"),
    ],
)
def test_committed_pair_requires_exact_original_identity(
    field: str, value: str,
) -> None:
    evidence = _evidence()
    evidence["snapshot"].messages[0].metadata[field] = value
    with pytest.raises(
        DurableLineageProofError, match="committed_transcript_identity_mismatch"
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("decision_observation_id", "topology-original"),
        ("tenant_id", "foreign"),
        ("correlation_id", "foreign"),
        ("persistence_success", False),
        ("response_completed", False),
        ("fallback_count", 1),
    ],
)
def test_execution_outcome_must_match_actual_strategy(
    field: str, value: object,
) -> None:
    evidence = _evidence()
    evidence["outcomes"][0][field] = value
    with pytest.raises(
        DurableLineageProofError, match="selected_execution_outcome_scope_mismatch"
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("topology_decision_observation_id", "wrong-topology"),
        ("actual_model", "wrong-model"),
        ("model_calls", 0),
        ("model_calls", True),
        ("tool_calls", 1),
        ("transcript_persistence_status", "failed"),
    ],
)
def test_outcome_cannot_promote_incomplete_execution(
    field: str, value: object,
) -> None:
    evidence = _evidence()
    evidence["outcomes"][0]["metadata"][field] = value
    with pytest.raises(
        DurableLineageProofError, match="selected_execution_provenance_unverified"
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "unverified"),
        ("provider_receipt_observed", False),
        ("actual_provider", "fallback"),
        ("selected_action", "verify_then_respond"),
        ("independent_verification_proven", True),
        ("dual_action_eligibility_established", True),
        ("randomized_selection", True),
        ("ope_eligible", True),
    ],
)
def test_gateway_receipt_must_be_original_and_non_ope(
    field: str, value: object,
) -> None:
    evidence = _evidence()
    evidence["outcomes"][0]["metadata"]["selected_strategy_execution"][field] = value
    with pytest.raises(
        DurableLineageProofError, match="selected_execution_provenance_unverified"
    ):
        verify_persisted_chain(**evidence)


def test_duplicate_execution_receipt_denied() -> None:
    evidence = _evidence()
    evidence["outcomes"].append(deepcopy(evidence["outcomes"][0]))
    with pytest.raises(
        DurableLineageProofError, match="execution_or_review_receipt_ambiguous"
    ):
        verify_persisted_chain(**evidence)


def test_reviewer_label_denied_without_independent_admission() -> None:
    evidence = _evidence()
    evidence["outcomes"].append({"source": "intelligence.ml"})
    with pytest.raises(
        DurableLineageProofError, match="execution_or_review_receipt_ambiguous"
    ):
        verify_persisted_chain(**evidence)


def test_missing_or_partial_transcript_denied() -> None:
    evidence = _evidence()
    evidence["snapshot"] = ConversationSnapshot(
        conversation=evidence["snapshot"].conversation,
        messages=evidence["snapshot"].messages[:1],
    )
    with pytest.raises(
        DurableLineageProofError, match="committed_transcript_pair_missing"
    ):
        verify_persisted_chain(**evidence)


def test_unmatched_assistant_trajectory_denied() -> None:
    evidence = _evidence()
    evidence["snapshot"].messages[1].metadata["trajectory_id"] = "wrong"
    with pytest.raises(
        DurableLineageProofError, match="committed_transcript_trajectory_mismatch"
    ):
        verify_persisted_chain(**evidence)


def test_original_feature_must_match_request_and_tenant() -> None:
    evidence = _evidence()
    evidence["feature"].correlation_id = "wrong"
    with pytest.raises(
        DurableLineageProofError, match="original_feature_snapshot_scope_mismatch"
    ):
        verify_persisted_chain(**evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("actual_provider", "fallback"),
        ("actual_model", "wrong-model"),
        ("fallback_level", 1),
        ("degraded_mode", True),
    ],
)
def test_committed_assistant_cannot_claim_other_model(
    field: str, value: object,
) -> None:
    evidence = _evidence()
    evidence["snapshot"].messages[1].metadata[field] = value
    with pytest.raises(
        DurableLineageProofError, match="committed_transcript_trajectory_mismatch"
    ):
        verify_persisted_chain(**evidence)


def test_forged_topology_cannot_pass_as_original_strategy() -> None:
    evidence = _evidence()
    evidence["trajectory"].executed_topology = "reasoning"
    with pytest.raises(
        DurableLineageProofError,
        match="original_strategy_not_proven_or_ope_ineligible",
    ):
        verify_persisted_chain(**evidence)


# KCOG-01C1B2C3D: accepted verification must have original verifier evidence.
def _verified_durable_evidence() -> dict:
    evidence = _evidence(verify=True)
    evidence["trajectory"].cortex_decision = {
        "reasoning_modes": ["verification"],
    }
    evidence["outcomes"][0]["metadata"]["selected_strategy_execution"].update({
        "reasoning_id": "original-executed-verifier",
        "reasoning_status": "success",
        "reason_codes": [],
    })
    return evidence


def _with_committed_assessment(evidence: dict) -> dict:
    """Synthetic read-back input, never a genuine runtime receipt."""
    from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput

    trajectory = evidence["trajectory"]
    messages = evidence["snapshot"].messages
    binding = PremiseAssessmentInput(messages[1].content, (messages[0].content,))
    metadata = evidence["outcomes"][0]["metadata"]
    metadata["model_calls"] = 2
    metadata["premise_assessment_delivery"] = {
        "schema_version": "premise_assessment_delivery_v1",
        "policy_decision_id": trajectory.policy_decision_id,
        "candidate_sha256": binding.answer_sha256,
        "input_sha256": binding.input_sha256,
        "assessment_status": "supported",
        "transcript_durable": True,
        "independent_verification_proven": False,
        "assessment_execution_receipt_proven": True,
        "assessment_execution": {
            "schema_version": "premise_assessment_execution_v1",
            "policy_decision_id": trajectory.policy_decision_id,
            "task_id": f"premise_assessment_{trajectory.correlation_id}",
            "actual_provider": trajectory.actual_provider,
            "actual_model": trajectory.actual_model,
            "response_source": "provider_runtime",
            "candidate_sha256": binding.answer_sha256,
            "input_sha256": binding.input_sha256,
            "assessment_status": "supported",
            "assessment_model_calls": 1,
            "independent_verification_proven": False,
            "evidence_refs": [{
                "ordinal": 0,
                "content_sha256": binding.to_assessor_payload()["premises"][0]["content_sha256"],
            }],
            "transport_completion": {
                "schema_version": "consumed_structured_transport_v1",
                "input_sha256": "a" * 64,
                "output_sha256": "b" * 64,
                "finish_reason": "stop",
                "provider_assessment_status": "supported",
                "provider_reported_label": "supported",
                "provider_contract_status": "valid",
                "judgment_authority": "provider",
            },
        },
    }
    return evidence


def test_c3d_requires_original_verifier_receipt() -> None:
    evidence = _with_committed_assessment(_verified_durable_evidence())
    result = verify_persisted_chain(
        **evidence, expected_action="verify_then_respond",
    )
    assert result["status"] == "passed"
    assert result["ope_eligible"] is False
    assert result["review_receipts"] == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reasoning_id", None),
        ("reasoning_id", ""),
        ("reasoning_status", "failed"),
        ("reasoning_status", "partial"),
        ("reasoning_status", "abstained"),
        ("reasoning_status", "budget_exhausted"),
        ("reasoning_status", "unknown"),
        ("reason_codes", ["model_generation_receipt_unverified"]),
        ("status", "unverified"),
        ("independent_verification_proven", True),
    ],
)
def test_c3d_rejects_unobserved_or_fabricated_verification(
    field: str, value: object,
) -> None:
    evidence = _verified_durable_evidence()
    execution = evidence["outcomes"][0]["metadata"]["selected_strategy_execution"]
    execution[field] = value
    with pytest.raises(
        DurableLineageProofError,
        match=(
            "selected_execution_provenance_unverified"
            if field in {"status", "independent_verification_proven"}
            else "verification_execution_receipt_unverified"
        ),
    ):
        verify_persisted_chain(
            **evidence, expected_action="verify_then_respond",
        )


@pytest.mark.parametrize(
    ("status", "reported"),
    [("abstained", "abstained"), ("partial", "partial"),
     ("private-receipt-value", "unknown"), (["private-receipt-value"], "unknown")],
)
def test_c3d_diagnostic_preserves_strict_failure_without_private_values(status, reported) -> None:
    from scripts.ci.verification_strategy_durable_live_proof import _bounded_verification_observation

    evidence = _verified_durable_evidence()
    execution = evidence["outcomes"][0]["metadata"]["selected_strategy_execution"]
    execution.update({
        "reasoning_id": "private-id",
        "reasoning_status": status,
        "reason_codes": ["private-reason"],
    })
    with pytest.raises(DurableLineageProofError, match="verification_execution_receipt_unverified") as failure:
        verify_persisted_chain(**evidence, expected_action="verify_then_respond")
    observation = _bounded_verification_observation(failure.value.observed_verification_diagnostics)
    assert observation == {
        "reasoning_status": reported,
        "predicates": {
            "original_verification_mode": True,
            "selected_verification_action": True,
            "reasoning_topology": True,
            "reasoning_identity_present": True,
            "reasoning_success": False,
            "empty_reason_codes": False,
            "selected_path_observed": True,
            "no_independent_verification_claim": True,
            "assessment_delivery_present": False,
            "assessment_candidate_matches_transcript": False,
            "assessment_execution_projection_present": False,
            "assessment_execution_receipt_proven": False,
        },
    }
    assert "private-" not in str(observation)


@pytest.mark.parametrize("matching", [True, False])
def test_c3d_assessment_projection_diagnostic_does_not_waive_preflight(matching):
    import hashlib
    from scripts.ci.verification_strategy_durable_live_proof import _bounded_verification_observation

    evidence = _verified_durable_evidence()
    metadata = evidence["outcomes"][0]["metadata"]
    metadata["selected_strategy_execution"]["reasoning_status"] = "abstained"
    metadata["premise_assessment_delivery"] = {
        "candidate_sha256": hashlib.sha256(
            evidence["snapshot"].messages[1].content.encode("utf-8")
        ).hexdigest() if matching else "private-foreign-digest",
        "assessment_execution": {"private-content": "never emitted"},
        "assessment_execution_receipt_proven": False,
    }
    with pytest.raises(DurableLineageProofError, match="verification_execution_receipt_unverified") as failure:
        verify_persisted_chain(**evidence, expected_action="verify_then_respond")
    observation = _bounded_verification_observation(failure.value.observed_verification_diagnostics)
    assert observation["predicates"]["reasoning_success"] is False
    assert observation["predicates"]["assessment_delivery_present"] is True
    assert observation["predicates"]["assessment_candidate_matches_transcript"] is matching
    assert observation["predicates"]["assessment_execution_projection_present"] is True
    assert observation["predicates"]["assessment_execution_receipt_proven"] is False
    assert "private-" not in str(observation)


def test_c3d_entrypoint_emits_only_fixed_verification_predicates(monkeypatch, capsys) -> None:
    import json
    from scripts.ci import verification_strategy_durable_live_proof as proof

    async def fail(**kwargs):
        failure = DurableLineageProofError("verification_execution_receipt_unverified")
        failure.observed_verification_diagnostics = {
            "reasoning_status": "private-status",
            "reasoning_success": False,
            "original_verification_mode": "private-value",
            "private-key": True,
        }
        raise failure

    monkeypatch.delenv("KAREN_CI_C3C_LINEAGE_PROOF", raising=False)
    monkeypatch.setenv("KAREN_CI_C3D_VERIFIED_DURABLE_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_C3D_VALIDATED_PRINCIPAL", "null")
    monkeypatch.setattr(proof, "prove_verified_durable_runtime", fail)
    assert proof.main() == 1
    captured = capsys.readouterr()
    assert "private-" not in captured.err
    assert json.loads(captured.err) == {
        "code": "verification_execution_receipt_unverified",
        "error_type": "DurableLineageProofError",
        "status": "failed",
        "verification_observation": {
            "reasoning_status": "unknown",
            "predicates": {"reasoning_success": False},
        },
    }


def test_c3d_rejects_direct_path_misreported_as_verification() -> None:
    evidence = _evidence()
    evidence["trajectory"].cortex_decision = {"reasoning_modes": []}
    with pytest.raises(
        DurableLineageProofError, match="original_strategy_not_proven_or_ope_ineligible",
    ):
        verify_persisted_chain(
            **evidence, expected_action="verify_then_respond",
        )


def test_c3d_rejects_verification_without_original_cortex_mode() -> None:
    evidence = _verified_durable_evidence()
    evidence["trajectory"].cortex_decision["reasoning_modes"] = []
    with pytest.raises(
        DurableLineageProofError, match="verification_execution_receipt_unverified",
    ):
        verify_persisted_chain(
            **evidence, expected_action="verify_then_respond",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "session_id,expected_prefix",
    [
        ("kcog_c3c_0123456789abcdef0123456789abcdef", "kcog_c3d_"),
        ("kcog_c3d_bad", "kcog_c3d_"),
        ("kcog_c3d_0123456789abcdef0123456789abcdeg", "kcog_c3d_"),
        ("kcog_c3d_0123456789abcdef0123456789abcdef", "unapproved_"),
    ],
)
async def test_c3d_readback_denies_unapproved_session_before_database(
    session_id: str, expected_prefix: str,
) -> None:
    from scripts.ci.verification_strategy_durable_live_proof import read_back

    with pytest.raises(
        DurableLineageProofError, match="unapproved_acceptance_session",
    ):
        await read_back(
            tenant_id=TENANT, user_id=USER,
            session_id=session_id, model=MODEL,
            expected_session_prefix=expected_prefix,
            expected_action="verify_then_respond",
        )


def test_c3d_ci_entrypoint_requires_exclusive_authorization(monkeypatch, capsys) -> None:
    from scripts.ci.verification_strategy_durable_live_proof import main

    monkeypatch.setenv("KAREN_CI_C3C_LINEAGE_PROOF", "enabled")
    monkeypatch.setenv("KAREN_CI_C3D_VERIFIED_DURABLE_PROOF", "enabled")
    assert main() == 1
    assert "ci_authorization_missing" in capsys.readouterr().out


def test_c3d_memory_error_probe_exposes_only_bounded_exception_class() -> None:
    import logging

    from scripts.ci.verification_strategy_durable_live_proof import (
        _ScopedMemoryFailureTypeCapture,
    )

    probe = _ScopedMemoryFailureTypeCapture()
    record = logging.LogRecord(
        "ai_karen_engine.core.runtime.chat_runtime",
        logging.WARNING, "chat_runtime.py", 1,
        "Memory persistence failed", (), None,
    )
    record.error_type = "OperationalError"
    record.prompt = "private-input-must-never-be-emitted"
    probe.emit(record)
    assert probe.error_type == "OperationalError"
    assert "private-input" not in probe.error_type

    record.error_type = "OperationalError\nsecret=private-input"
    probe.emit(record)
    assert probe.error_type == "OperationalError"

    record.error_type = "X" * 65
    probe.emit(record)
    assert probe.error_type == "OperationalError"


def test_c3d_memory_error_probe_ignores_other_log_records() -> None:
    import logging

    from scripts.ci.verification_strategy_durable_live_proof import (
        _ScopedMemoryFailureTypeCapture,
    )

    probe = _ScopedMemoryFailureTypeCapture()
    different_logger = logging.LogRecord(
        "ai_karen_engine.core.reasoning",
        logging.WARNING, "reasoning.py", 1,
        "Memory persistence failed", (), None,
    )
    different_logger.error_type = "RuntimeError"
    probe.emit(different_logger)

    different_event = logging.LogRecord(
        "ai_karen_engine.core.runtime.chat_runtime",
        logging.WARNING, "chat_runtime.py", 1,
        "Other runtime warning", (), None,
    )
    different_event.error_type = "ValueError"
    probe.emit(different_event)
    assert probe.error_type is None


def test_c3d_memory_error_origin_is_bounded_and_never_logs_exception_text() -> None:
    import logging

    from scripts.ci.verification_strategy_durable_live_proof import (
        _ScopedMemoryFailureTypeCapture,
    )

    probe = _ScopedMemoryFailureTypeCapture()
    source = compile(
        'raise AttributeError("password=very-sensitive-memory-content")',
        "/opt/app/src/ai_karen_engine/core/memory/formation/evaluator.py",
        "exec",
    )
    try:
        exec(source, {})
    except AttributeError:
        record = logging.LogRecord(
            "ai_karen_engine.core.runtime.chat_runtime",
            logging.WARNING,
            "chat_runtime.py",
            1,
            "Memory persistence failed",
            (),
            None,
        )
        record.error_type = "AttributeError"
        probe.emit(record)

    assert probe.error_type == "AttributeError"
    assert probe.error_origin == "evaluator.py:1"
    assert "password" not in probe.error_origin
    assert "/opt/app" not in probe.error_origin


def test_c3d_memory_error_origin_denies_arbitrary_external_tracebacks() -> None:
    import logging

    from scripts.ci.verification_strategy_durable_live_proof import (
        _ScopedMemoryFailureTypeCapture,
    )

    probe = _ScopedMemoryFailureTypeCapture()
    source = compile(
        'raise AttributeError("private value is never diagnostic")',
        "/home/private-user-content/source.py",
        "exec",
    )
    try:
        exec(source, {})
    except AttributeError:
        record = logging.LogRecord(
            "ai_karen_engine.core.runtime.chat_runtime",
            logging.WARNING,
            "chat_runtime.py",
            1,
            "Memory persistence failed",
            (),
            None,
        )
        record.error_type = "AttributeError"
        probe.emit(record)

    assert probe.error_type == "AttributeError"
    assert probe.error_origin == "outside_memory"


def test_c3d_runtime_degradation_diagnostic_is_allowlisted() -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    sensitive = "database-secret-password-and-user-message"
    evidence = _bounded_runtime_degradation({
        "memory_persistence_status": "persisted_projection_degraded",
        "memory_formation_status": "degraded",
        "transcript_persistence_status": "persisted",
        "degradation_reason": "memory_projection_failed",
        "actual_model": sensitive,
        "user_id": sensitive,
        "memory_context": {"recall": [sensitive]},
        "memory_projection_targets": [
            {"target": "memory_graph", "failure_count": 1},
            {"target": "stm", "failure_count": 0},
            {"target": "projection_pipeline", "failure_count": 2},
            {"target": sensitive, "failure_count": 4},
            {"target": ["unhashable-private-value"], "failure_count": 5},
            {"target": "stm", "failure_count": True},
            {"target": "memory_graph", "failure_count": "secret-count"},
        ],
    })
    assert evidence == {
        "memory_persistence_status": "persisted_projection_degraded",
        "memory_formation_status": "degraded",
        "transcript_persistence_status": "persisted",
        "degradation_reason": "memory_projection_failed",
        "memory_failed_projection_targets": [
            "memory_graph", "projection_pipeline",
        ],
    }
    assert sensitive not in str(evidence)
    assert "actual_model" not in evidence
    assert "memory_context" not in evidence


def test_c3d_runtime_degradation_diagnostic_rejects_arbitrary_state() -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    evidence = _bounded_runtime_degradation({
        "memory_persistence_status": "session=/private-secret",
        "memory_formation_status": None,
        "transcript_persistence_status": {"untrusted": "secret"},
        "degradation_reason": "password=secret",
        "memory_projection_targets": "invalid-list",
    })
    assert evidence == {
        "memory_persistence_status": "other",
        "memory_formation_status": "unknown",
        "transcript_persistence_status": "unknown",
        "degradation_reason": "other",
        "memory_failed_projection_targets": [],
    }
    assert "secret" not in str(evidence)


def test_c3d_diagnostic_tracks_executed_model_without_exposing_identity() -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    actual = _bounded_runtime_degradation(
        {
            "memory_persistence_status": "persisted",
            "memory_formation_status": "success",
            "transcript_persistence_status": "persisted",
            "degradation_reason": "provider returned private text: password=secret",
            "actual_provider": "ollama-local",
            "actual_model": "private-local-model-id",
            "reasoning_status": "failed",
            "reasoning_activation": "core_defaults",
            "reasoning_generation_mode": "model_after_authorized_reasoning",
            "reasoning_model_calls": 0,
            "verification_strategy_executed": True,
            "fallback_level": 0,
            "user_id": "private-user-id",
        },
        expected_model="private-local-model-id",
    )
    assert actual == {
        "memory_persistence_status": "persisted",
        "memory_formation_status": "success",
        "transcript_persistence_status": "persisted",
        "degradation_reason": "other",
        "memory_failed_projection_targets": [],
        "observed_provider": "ollama",
        "observed_model": "expected",
        "reasoning_status": "failed",
        "reasoning_activation": "core_defaults",
        "reasoning_generation_mode": "model_after_authorized_reasoning",
        "verification_strategy_executed": True,
        "reasoning_model_calls": "zero",
        "fallback_level": "zero",
        "output_truncated": "unknown",
        "finish_reason": "unknown",
    }
    assert "private" not in str(actual)
    assert "secret" not in str(actual)


def test_c3d_diagnostic_rejects_untrusted_provider_and_reasoning_fields() -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    actual = _bounded_runtime_degradation(
        {
            "actual_provider": ["private", "untrusted"],
            "actual_model": {"secret": "model"},
            "reasoning_status": "password=secret",
            "reasoning_activation": "private origin",
            "reasoning_generation_mode": "private generation path",
            "verification_strategy_executed": "yes",
            "reasoning_model_calls": True,
            "fallback_level": True,
        },
        expected_model="trusted-model",
    )
    assert actual == {
        "memory_persistence_status": "unknown",
        "memory_formation_status": "unknown",
        "transcript_persistence_status": "unknown",
        "degradation_reason": "unknown",
        "memory_failed_projection_targets": [],
        "observed_provider": "other",
        "observed_model": "other",
        "reasoning_status": "other",
        "reasoning_activation": "other",
        "reasoning_generation_mode": "other",
        "verification_strategy_executed": "unknown",
        "reasoning_model_calls": "unknown",
        "fallback_level": "unknown",
        "output_truncated": "unknown",
        "finish_reason": "unknown",
    }
    assert "secret" not in str(actual)
    assert "private" not in str(actual)


def test_c3d_diagnostic_reveals_only_bounded_token_limit() -> None:
    """Truncated model output cannot silently satisfy C3D acceptance."""
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    output = _bounded_runtime_degradation(
        {
            "degradation_reason": "output_token_limit",
            "actual_provider": "ollama",
            "actual_model": "original-installed-model",
            "reasoning_status": "completed",
            "output_truncated": True,
            "finish_reason": "length",
            "fallback_level": 0,
            "prompt": "do-not-expose-private-model-content",
        },
        expected_model="original-installed-model",
    )
    assert output["degradation_reason"] == "output_token_limit"
    assert output["output_truncated"] is True
    assert output["finish_reason"] == "length"
    assert output["observed_provider"] == "ollama"
    assert output["observed_model"] == "expected"
    assert "do-not-expose" not in str(output)
    assert "original-installed-model" not in str(output)


@pytest.mark.parametrize(
    "assessment,expected",
    [
        ("supported", "supported"),
        ("contradicted", "contradicted"),
        ("insufficient_evidence", "insufficient_evidence"),
        ("unavailable", "unavailable"),
        ("private-model-output", "other"),
        ({"private-key": "private-value"}, "unknown"),
        (True, "unknown"),
        (None, "unknown"),
    ],
)
def test_c3d_diagnostic_distinguishes_premise_assessment_from_preflight(
    assessment, expected,
) -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    observation = _bounded_runtime_degradation(
        {
            "degradation_reason": "premise_assessment_not_supported",
            "premise_assessment_status": assessment,
            "reasoning_status": "abstained",
            "reasoning_model_calls": 0,
            "actual_provider": None,
            "actual_model": None,
            "premise_assessment_candidate_sha256": "private-candidate-digest",
            "premise_assessment_input_sha256": "private-input-digest",
            "premise_assessment_execution": {"private-receipt": "private-data"},
        },
        expected_model="private-installed-model",
    )
    assert observation["degradation_reason"] == "premise_assessment_not_supported"
    assert observation["premise_assessment_status"] == expected
    assert observation["reasoning_status"] == "abstained"
    assert observation["reasoning_model_calls"] == "zero"
    assert observation["observed_provider"] == "missing"
    assert observation["observed_model"] == "missing"
    assert "private-" not in str(observation)
    assert "premise_assessment_execution" not in observation


def test_c3d_diagnostic_rejects_private_finish_reason() -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        _bounded_runtime_degradation,
    )

    output = _bounded_runtime_degradation(
        {
            "output_truncated": "password=private-value",
            "finish_reason": "SQL private parameters",
            "degradation_reason": "private error",
        },
        expected_model="expected-model",
    )
    assert output["output_truncated"] == "unknown"
    assert output["finish_reason"] == "other"
    assert output["degradation_reason"] == "other"
    assert "private" not in str(output)
    assert "SQL" not in str(output)


def test_c3d_authenticated_principal_preserves_exact_validated_roles() -> None:
    """A user-only validated session never becomes an admin in CI."""
    from scripts.ci.verification_strategy_durable_live_proof import (
        _principal_from_validated_session,
    )

    principal = _principal_from_validated_session(
        tenant_id=TENANT,
        user_id=USER,
        observed={
            "tenant_id": TENANT,
            "user_id": USER,
            "authenticated": True,
            "session_valid": True,
            "is_active": True,
            "roles": ["user"],
            "permissions": ["memory.read"],
        },
    )
    assert principal.roles == ["user"]
    assert principal.permissions == ["memory.read"]
    assert principal.is_active is True
    assert principal.is_verified is True
    assert "admin" not in principal.roles


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("tenant_id", "another-tenant"),
        ("user_id", "another-user"),
        ("authenticated", False),
        ("session_valid", False),
        ("is_active", False),
        ("roles", None),
        ("roles", []),
        ("roles", "admin"),
        ("roles", ["user", "user"]),
        ("roles", ["user", 7]),
        ("roles", ["admin", "hidden role "]),
        ("permissions", None),
        ("permissions", "memory.write"),
        ("permissions", ["memory.read", "memory.read"]),
        ("permissions", ["memory.read", True]),
    ],
)
def test_c3d_authenticated_principal_rejects_missing_or_forged_claims(
    field: str, bad_value: object,
) -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        DurableLineageProofError,
        _principal_from_validated_session,
    )

    observed = {
        "tenant_id": TENANT,
        "user_id": USER,
        "authenticated": True,
        "session_valid": True,
        "is_active": True,
        "roles": ["user"],
        "permissions": ["memory.read"],
    }
    observed[field] = bad_value
    with pytest.raises(
        DurableLineageProofError,
        match="ci_authenticated_principal_unverified",
    ):
        _principal_from_validated_session(
            tenant_id=TENANT, user_id=USER, observed=observed,
        )


def test_c3d_authenticated_principal_requires_envelope() -> None:
    from scripts.ci.verification_strategy_durable_live_proof import (
        DurableLineageProofError,
        _principal_from_validated_session,
    )

    with pytest.raises(
        DurableLineageProofError,
        match="ci_authenticated_principal_unverified",
    ):
        _principal_from_validated_session(
            tenant_id=TENANT, user_id=USER, observed=None,
        )


def test_c3d_successful_preflight_without_committed_assessment_fails():
    with pytest.raises(DurableLineageProofError, match="committed_premise_assessment_unverified"):
        verify_persisted_chain(**_verified_durable_evidence(), expected_action="verify_then_respond")


@pytest.mark.parametrize("layer,key,value", [
    ("delivery", "assessment_execution_receipt_proven", False),
    ("delivery", "assessment_execution_receipt_proven", 1),
    ("delivery", "candidate_sha256", "c" * 64),
    ("delivery", "input_sha256", "c" * 64),
    ("delivery", "policy_decision_id", "other-policy"),
    ("delivery", "transcript_durable", False),
    ("delivery", "independent_verification_proven", True),
    ("delivery", "assessment_execution", None),
    ("execution", "task_id", "premise_assessment_other"),
    ("execution", "actual_model", "other-model"),
    ("execution", "actual_provider", "other-provider"),
    ("execution", "candidate_sha256", "c" * 64),
    ("execution", "input_sha256", "c" * 64),
    ("execution", "assessment_model_calls", True),
    ("execution", "assessment_model_calls", 2),
    ("execution", "evidence_refs", [{"ordinal": 0, "content_sha256": "c" * 64}]),
    ("execution", "transport_completion", None),
    ("transport", "input_sha256", "invalid"),
    ("transport", "output_sha256", "invalid"),
    ("transport", "finish_reason", "length"),
    ("transport", "provider_assessment_status", "contradicted"),
    ("transport", "provider_reported_label", "insufficient_evidence"),
    ("transport", "provider_contract_status", "wire_schema_mismatch"),
    ("transport", "judgment_authority", "unavailable"),
    ("metadata", "model_calls", 1),
    ("metadata", "model_calls", 3),
])
def test_c3d_committed_assessment_lineage_rejects_mutations(layer, key, value):
    evidence = _with_committed_assessment(_verified_durable_evidence())
    metadata = evidence["outcomes"][0]["metadata"]
    delivery = metadata["premise_assessment_delivery"]
    execution = delivery["assessment_execution"]
    target = {
        "metadata": metadata, "delivery": delivery, "execution": execution,
        "transport": execution["transport_completion"],
    }[layer]
    target[key] = value
    with pytest.raises(DurableLineageProofError, match="committed_premise_assessment_unverified"):
        verify_persisted_chain(**evidence, expected_action="verify_then_respond")


@pytest.mark.parametrize("premise,candidate,authority,status,contract,reported,accepted", [
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "missing_required_evidence", "supported", True),
    ("All A are B. X is A.", "X is B.", "belief_engine", "contradicted", "valid", "contradicted", True),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "invalid_json_or_binding", None, True),
    ("All A are B. X is A.", "X is B.", "provider", "supported", "valid", "supported", False),
    ("X is A.", "X is B.", "belief_engine", "supported", "valid", "supported", False),
    ("X is not B.", "X is B.", "belief_engine", "supported", "valid", "supported", False),
    ("Ordinary prose.", "Generated model answer.", "belief_engine", "unparseable", "missing_required_evidence", "supported", False),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "input_digest_mismatch", "supported", False),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "missing_required_evidence", None, False),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "missing_required_evidence", "insufficient_evidence", False),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "duplicate_reference", "supported", False),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "wire_schema_mismatch", "supported", False),
    ("All A are B. X is A.", "X is B.", "belief_engine", "unparseable", "wire_schema_mismatch", "insufficient_evidence", True),
])
def test_c3d_committed_assessment_rederives_judgment_authority(
    premise, candidate, authority, status, contract, reported, accepted,
):
    evidence = _verified_durable_evidence()
    evidence["snapshot"].messages[0].content = premise
    evidence["snapshot"].messages[1].content = candidate
    evidence = _with_committed_assessment(evidence)
    transport = evidence["outcomes"][0]["metadata"]["premise_assessment_delivery"][
        "assessment_execution"
    ]["transport_completion"]
    transport.update(
        judgment_authority=authority, provider_assessment_status=status,
        provider_contract_status=contract, provider_reported_label=reported,
    )
    if accepted:
        assert verify_persisted_chain(**evidence, expected_action="verify_then_respond")["status"] == "passed"
    else:
        with pytest.raises(DurableLineageProofError, match="committed_premise_assessment_unverified"):
            verify_persisted_chain(**evidence, expected_action="verify_then_respond")


def test_c3d_committed_assessment_requires_explicit_reported_label():
    evidence = _verified_durable_evidence()
    evidence["snapshot"].messages[0].content = "All A are B. X is A."
    evidence["snapshot"].messages[1].content = "X is B."
    evidence = _with_committed_assessment(evidence)
    transport = evidence["outcomes"][0]["metadata"]["premise_assessment_delivery"][
        "assessment_execution"
    ]["transport_completion"]
    transport.update(
        judgment_authority="belief_engine", provider_assessment_status="unparseable",
        provider_contract_status="invalid_json_or_binding",
    )
    del transport["provider_reported_label"]
    with pytest.raises(DurableLineageProofError, match="committed_premise_assessment_unverified"):
        verify_persisted_chain(**evidence, expected_action="verify_then_respond")
