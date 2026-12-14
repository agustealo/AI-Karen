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
            evidence_version="premise_calibration_v2",
            passed_cases=5,
            total_cases=12,
        ),
        ModelCapability.ORDINARY_CONVERSATION: ModelCapabilityQualification(
            model_id="qwen2.5-coder:1.5b",
            capability=ModelCapability.ORDINARY_CONVERSATION,
            status=CapabilityQualificationStatus.DIAGNOSTIC_ONLY,
            model_digest=DIGEST_A,
            evidence_version="klocal_03_ordinary_v1",
            passed_cases=4,
            total_cases=4,
        ),
    }
    assert is_model_qualified_for_capability(unqualified, ModelCapability.SEMANTIC_ASSESSMENT) is False
    assert is_model_qualified_for_capability(unqualified, ModelCapability.ORDINARY_CONVERSATION) is False


def test_qualified_capability_requires_valid_evidence_and_digest_match() -> None:
    rec = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    table = {ModelCapability.SEMANTIC_ASSESSMENT: rec}
    assert is_model_qualified_for_capability(
        table, ModelCapability.SEMANTIC_ASSESSMENT, expected_digest=DIGEST_A
    ) is True
    # Digest mismatch fails closed
    assert is_model_qualified_for_capability(
        table, ModelCapability.SEMANTIC_ASSESSMENT, expected_digest=DIGEST_B
    ) is False
    # Missing evidence fails closed even if status claims QUALIFIED
    bad = {
        ModelCapability.SEMANTIC_ASSESSMENT: ModelCapabilityQualification(
            model_id="candidate-model:latest",
            capability=ModelCapability.SEMANTIC_ASSESSMENT,
            status=CapabilityQualificationStatus.QUALIFIED,
            model_digest=DIGEST_A,
            evidence_version=None,
            passed_cases=0,
            total_cases=0,
        )
    }
    assert is_model_qualified_for_capability(bad, ModelCapability.SEMANTIC_ASSESSMENT) is False


def test_qualification_without_executed_model_digest_fails_closed() -> None:
    qualified = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    records = {ModelCapability.SEMANTIC_ASSESSMENT: qualified}
    assert qualified.is_eligible() is False
    for unverified in (None, "", "  "):
        assert is_model_qualified_for_capability(
            records, ModelCapability.SEMANTIC_ASSESSMENT,
            expected_digest=unverified,
        ) is False

    missing_recorded_digest = ModelCapabilityQualification(
        model_id=qualified.model_id,
        capability=qualified.capability,
        status=qualified.status,
        model_digest=None,
        evidence_version=qualified.evidence_version,
        passed_cases=qualified.passed_cases,
        total_cases=qualified.total_cases,
    )
    assert missing_recorded_digest.is_eligible(expected_digest=DIGEST_A) is False
    assert qualified.is_eligible(expected_digest=DIGEST_A) is True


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
])
def test_malformed_or_incomplete_qualification_cannot_be_promoted(changes):
    base = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    record = replace(base, **changes)
    assert not record.is_eligible(expected_digest=record.model_digest)
    assert not is_model_qualified_for_capability(
        {record.capability: record}, record.capability, expected_digest=record.model_digest,
    )


def test_digest_prefix_normalization_does_not_accept_abbreviated_identity():
    record = ModelCapabilityQualification(
        model_id="candidate-model:latest",
        capability=ModelCapability.SEMANTIC_ASSESSMENT,
        status=CapabilityQualificationStatus.QUALIFIED,
        model_digest=DIGEST_A,
        evidence_version="premise_calibration_v2",
        passed_cases=12,
        total_cases=12,
    )
    assert record.is_eligible(expected_digest=DIGEST_A.removeprefix("sha256:"))
    for invalid in ("sha256:aaa111", "a" * 63, "a" * 65, "a" * 64 + "\\n", 42):
        assert not record.is_eligible(expected_digest=invalid)
    assert not is_model_qualified_for_capability(
        {record.capability: object()}, record.capability, expected_digest=DIGEST_A,
    )
