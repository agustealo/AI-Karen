"""Regression tests for fail-closed per-capability model qualification contracts."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ai_karen_engine.core.model_runtime.model_capabilities import (
    CapabilityQualificationStatus,
    ModelCapability,
    ModelCapabilityQualification,
    is_model_qualified_for_capability,
    supports_general_chat,
)


DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
INVENTORY_A = "c" * 64
INVENTORY_B = "d" * 64
EXPECTED = {
    "expected_model_id": "candidate-model:latest",
    "expected_evidence_version": "premise_calibration_v2",
    "expected_total_cases": 12,
    "expected_evidence_inventory_sha256": INVENTORY_A,
}
EXPECTED_RECORD = {**EXPECTED, "expected_capability": ModelCapability.SEMANTIC_ASSESSMENT}


def test_missing_or_unqualified_capability_fails_closed() -> None:
    # General chat support never implies semantic_assessment qualification.
    assert supports_general_chat(["chat", "coding"]) is True
    assert is_model_qualified_for_capability({}, ModelCapability.SEMANTIC_ASSESSMENT) is False

    unqualified = {
        ModelCapability.SEMANTIC_ASSESSMENT: ModelCapabilityQualification(
            model_id="qwen2.5-coder:1.5b",
            capability=ModelCapability.SEMANTIC_ASSESSMENT,
            status=CapabilityQualificationStatus.UNQUALIFIED,
            model_digest=DIGEST_A,
            evidence_inventory_sha256=INVENTORY_A,
            evidence_version="premise_calibration_v2",
            passed_cases=5,
            total_cases=12,
        ),
        ModelCapability.ORDINARY_CONVERSATION: ModelCapabilityQualification(
            model_id="qwen2.5-coder:1.5b",
            capability=ModelCapability.ORDINARY_CONVERSATION,
            status=CapabilityQualificationStatus.DIAGNOSTIC_ONLY,
            model_digest=DIGEST_A,
            evidence_inventory_sha256=INVENTORY_A,
            evidence_version="klocal_03_ordinary_v1",
            passed_cases=4,
            total_cases=4,
        ),
    }
    assert is_model_qualified_for_capability(
        unqualified, ModelCapability.SEMANTIC_ASSESSMENT, expected_digest=DIGEST_A,
        expected_model_id="qwen2.5-coder:1.5b", expected_evidence_version="premise_calibration_v2",
        expected_total_cases=12, expected_evidence_inventory_sha256=INVENTORY_A,
    ) is False
    assert is_model_qualified_for_capability(
        unqualified, ModelCapability.ORDINARY_CONVERSATION, expected_digest=DIGEST_A,
        expected_model_id="qwen2.5-coder:1.5b", expected_evidence_version="klocal_03_ordinary_v1",
        expected_total_cases=4, expected_evidence_inventory_sha256=INVENTORY_A,
    ) is False


def test_qualified_capability_requires_valid_evidence_and_digest_match() -> None:
    rec = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_inventory_sha256=INVENTORY_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    table = {ModelCapability.SEMANTIC_ASSESSMENT: rec}
    assert is_model_qualified_for_capability(
        table, ModelCapability.SEMANTIC_ASSESSMENT, expected_digest=DIGEST_A, **EXPECTED
    ) is True
    # Digest mismatch fails closed
    assert is_model_qualified_for_capability(
        table, ModelCapability.SEMANTIC_ASSESSMENT, expected_digest=DIGEST_B, **EXPECTED
    ) is False
    # Missing evidence fails closed even if status claims QUALIFIED
    bad = {
        ModelCapability.SEMANTIC_ASSESSMENT: ModelCapabilityQualification(
            model_id="candidate-model:latest",
            capability=ModelCapability.SEMANTIC_ASSESSMENT,
            status=CapabilityQualificationStatus.QUALIFIED,
            model_digest=DIGEST_A,
            evidence_inventory_sha256=INVENTORY_A,
            evidence_version=None,
            passed_cases=0,
            total_cases=0,
        )
    }
    assert is_model_qualified_for_capability(
        bad, ModelCapability.SEMANTIC_ASSESSMENT, expected_digest=DIGEST_A, **EXPECTED,
    ) is False


def test_qualification_without_executed_model_digest_fails_closed() -> None:
    qualified = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_inventory_sha256=INVENTORY_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    records = {ModelCapability.SEMANTIC_ASSESSMENT: qualified}
    assert qualified.is_eligible(**EXPECTED_RECORD) is False
    for unverified in (None, "", "  "):
        assert is_model_qualified_for_capability(
            records, ModelCapability.SEMANTIC_ASSESSMENT,
            expected_digest=unverified,
            **EXPECTED,
        ) is False

    missing_recorded_digest = ModelCapabilityQualification(
        model_id=qualified.model_id,
        capability=qualified.capability,
        status=qualified.status,
        model_digest=None,
        evidence_inventory_sha256=qualified.evidence_inventory_sha256,
        evidence_version=qualified.evidence_version,
        passed_cases=qualified.passed_cases,
        total_cases=qualified.total_cases,
    )
    assert missing_recorded_digest.is_eligible(expected_digest=DIGEST_A, **EXPECTED_RECORD) is False
    assert qualified.is_eligible(expected_digest=DIGEST_A, **EXPECTED_RECORD) is True


@pytest.mark.parametrize("changes", [
    {"passed_cases": 0},
    {"passed_cases": 6},
    {"passed_cases": 9},
    {"passed_cases": 13},
    {"passed_cases": True, "total_cases": True},
    {"passed_cases": 12.0},
    {"total_cases": "12"},
    {"total_cases": 0, "passed_cases": 0},
    {"evidence_version": "   "},
    {"evidence_version": 42},
    {"model_id": ""},
    {"model_digest": "sha256:aaa111"},
    {"model_digest": "not-a-digest"},
    {"evidence_inventory_sha256": None},
    {"evidence_inventory_sha256": ""},
    {"evidence_inventory_sha256": "c" * 63},
    {"evidence_inventory_sha256": "sha256:" + INVENTORY_A},
    {"evidence_inventory_sha256": INVENTORY_A.upper()},
    {"evidence_inventory_sha256": 42},
])
def test_malformed_or_incomplete_qualification_cannot_be_promoted(changes):
    base = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_inventory_sha256=INVENTORY_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    record = replace(base, **changes)
    assert not record.is_eligible(expected_digest=DIGEST_A, **EXPECTED_RECORD)
    assert not is_model_qualified_for_capability(
        {record.capability: record}, record.capability, expected_digest=DIGEST_A, **EXPECTED,
    )


def test_digest_prefix_normalization_does_not_accept_abbreviated_identity():
    record = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_inventory_sha256=INVENTORY_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    assert record.is_eligible(expected_digest=DIGEST_A.removeprefix("sha256:"), **EXPECTED_RECORD)
    for invalid in ("sha256:aaa111", "a" * 63, "a" * 65, "a" * 64 + "\\n", 42):
        assert not record.is_eligible(expected_digest=invalid, **EXPECTED_RECORD)
    assert not is_model_qualified_for_capability(
        {record.capability: object()}, record.capability, expected_digest=DIGEST_A, **EXPECTED,
    )


def _qualified_record() -> ModelCapabilityQualification:
    return ModelCapabilityQualification(
        model_id="candidate-model:latest", capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED, model_digest=DIGEST_A,
        evidence_inventory_sha256=INVENTORY_A,
        evidence_version="premise_calibration_v2", passed_cases=12, total_cases=12,
    )


@pytest.mark.parametrize("changes", [
    {"model_id": "other-model:latest"},
    {"model_id": "candidate-model:latest "},
    {"evidence_version": "premise_calibration_v1"},
    {"evidence_version": "diagnostic_sample"},
    {"passed_cases": 1, "total_cases": 1},
    {"passed_cases": 13, "total_cases": 13},
    {"capability": ModelCapability.MEMORY_EXTRACTION},
    {"evidence_inventory_sha256": INVENTORY_B},
])
def test_same_digest_does_not_allow_cross_model_suite_or_capability_replay(changes):
    rec = replace(_qualified_record(), **changes)
    assert not rec.is_eligible(expected_digest=DIGEST_A, **EXPECTED_RECORD)
    assert not is_model_qualified_for_capability(
        {ModelCapability.SEMANTIC_ASSESSMENT: rec}, ModelCapability.SEMANTIC_ASSESSMENT,
        expected_digest=DIGEST_A, **EXPECTED,
    )


@pytest.mark.parametrize("changes", [
    {"expected_model_id": None}, {"expected_model_id": ""}, {"expected_model_id": " candidate-model:latest"},
    {"expected_evidence_version": None}, {"expected_evidence_version": ""},
    {"expected_evidence_version": "premise_calibration_v1"},
    {"expected_total_cases": None}, {"expected_total_cases": True},
    {"expected_total_cases": 0}, {"expected_total_cases": 12.0}, {"expected_total_cases": 1},
    {"expected_evidence_inventory_sha256": None}, {"expected_evidence_inventory_sha256": ""},
    {"expected_evidence_inventory_sha256": INVENTORY_B},
    {"expected_evidence_inventory_sha256": "c" * 63},
    {"expected_evidence_inventory_sha256": "c" * 65},
    {"expected_evidence_inventory_sha256": INVENTORY_A.upper()},
    {"expected_evidence_inventory_sha256": "sha256:" + INVENTORY_A},
    {"expected_evidence_inventory_sha256": True},
])
def test_missing_or_wrong_independent_expectations_deny_qualification(changes):
    record = _qualified_record()
    expectations = {**EXPECTED, **changes}
    assert not record.is_eligible(
        expected_digest=DIGEST_A, expected_capability=ModelCapability.SEMANTIC_ASSESSMENT,
        **expectations,
    )
    assert not is_model_qualified_for_capability(
        {record.capability: record}, record.capability, expected_digest=DIGEST_A, **expectations,
    )


def test_digest_alone_and_direct_call_without_requested_capability_fail_closed():
    record = _qualified_record()
    assert not record.is_eligible(expected_digest=DIGEST_A, **EXPECTED)
    assert not record.is_eligible(expected_digest=DIGEST_A)
    assert not is_model_qualified_for_capability(
        {record.capability: record}, record.capability, expected_digest=DIGEST_A,
    )


def test_live_calibration_inventory_commitment_rejects_same_count_substitutions():
    """Use the existing CI-only inventory owner, not a second suite definition."""
    from unittest.mock import patch

    from scripts.ci import premise_calibration_inventory as inventory

    cases = inventory.SEMANTIC_CALIBRATION_CASES
    version = inventory.SEMANTIC_CALIBRATION_VERSION
    trusted_hash = inventory.semantic_calibration_inventory_sha256()
    record = replace(
        _qualified_record(), evidence_version=version,
        passed_cases=len(cases), total_cases=len(cases),
        evidence_inventory_sha256=trusted_hash,
    )
    expected = {
        **EXPECTED, "expected_evidence_version": version,
        "expected_total_cases": len(cases),
        "expected_evidence_inventory_sha256": trusted_hash,
    }
    assert is_model_qualified_for_capability(
        {record.capability: record}, record.capability, expected_digest=DIGEST_A, **expected,
    )
    case_id, premise, candidate, label = cases[0]
    different_label = "insufficient_evidence" if label != "insufficient_evidence" else "supported"
    for altered in (
        ((case_id, premise + " Different premise.", candidate, label), *cases[1:]),
        ((case_id, premise, candidate, different_label), *cases[1:]),
        tuple(reversed(cases)),
    ):
        assert len(altered) == len(cases)
        with patch.object(inventory, "SEMANTIC_CALIBRATION_CASES", altered):
            altered_hash = inventory.semantic_calibration_inventory_sha256()
        assert altered_hash != trusted_hash
        substitute = replace(record, evidence_inventory_sha256=altered_hash)
        assert not is_model_qualified_for_capability(
            {substitute.capability: substitute}, substitute.capability,
            expected_digest=DIGEST_A, **expected,
        )
