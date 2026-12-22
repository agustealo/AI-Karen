from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional


_SHA256_DIGEST = re.compile(r"(?:sha256:)?[0-9a-f]{64}", re.ASCII)
_INVENTORY_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)


class ModelCapability(str, Enum):
    """Canonical cognitive capability dimensions qualified independently."""

    ORDINARY_CONVERSATION = "ordinary_conversation"
    CODING = "coding"
    SEMANTIC_ASSESSMENT = "semantic_assessment"
    MEMORY_EXTRACTION = "memory_extraction"
    SEARCH_SEMANTIC_EXTRACTION = "search_semantic_extraction"
    TOOL_SELECTION = "tool_selection"
    SUMMARIZATION = "summarization"
    MULTILINGUAL_INTERACTION = "multilingual_interaction"
    STRUCTURED_PRESENTATIONS = "structured_presentations"


class CapabilityQualificationStatus(str, Enum):
    """Fail-closed qualification disposition for a model-capability pair."""

    QUALIFIED = "qualified"
    UNQUALIFIED = "unqualified"
    DIAGNOSTIC_ONLY = "diagnostic_only"
    UNVERIFIED = "unverified"


@dataclass(frozen=True, slots=True)
class ModelCapabilityQualification:
    """Qualification record for one model revision and capability.

    Counts cover the required acceptance cases, not a diagnostic sample.
    This value object validates record shape; it does not attest execution
    provenance, issue qualification, or authorize model dispatch.
    """

    model_id: str
    capability: ModelCapability
    status: CapabilityQualificationStatus
    model_digest: Optional[str] = None
    evidence_version: Optional[str] = None
    passed_cases: int = 0
    total_cases: int = 0
    evidence_inventory_sha256: Optional[str] = None

    def is_eligible(
        self, *, expected_digest: Optional[str] = None,
        expected_model_id: Optional[str] = None,
        expected_capability: Optional[ModelCapability] = None,
        expected_evidence_version: Optional[str] = None,
        expected_total_cases: Optional[int] = None,
        expected_evidence_inventory_sha256: Optional[str] = None,
    ) -> bool:
        """Match a record to independent, trusted qualification expectations.

        The caller must establish the expected values from the admitted model
        and approved evaluation suite, not from the record being checked.
        Matching is necessary but not sufficient: scope, actual execution
        provenance, actual per-case execution coverage, issuance authority
        and freshness still require separate proof. This does not grant model
        execution.
        """
        if self.status is not CapabilityQualificationStatus.QUALIFIED:
            return False
        if (
            not isinstance(self.capability, ModelCapability)
            or self.capability is not expected_capability
            or type(expected_model_id) is not str or not expected_model_id.strip()
            or expected_model_id != expected_model_id.strip()
            or type(self.model_id) is not str or self.model_id != expected_model_id
            or type(expected_evidence_version) is not str or not expected_evidence_version.strip()
            or expected_evidence_version != expected_evidence_version.strip()
            or type(self.evidence_version) is not str or self.evidence_version != expected_evidence_version
            or type(expected_total_cases) is not int or expected_total_cases <= 0
            or type(self.total_cases) is not int or type(self.passed_cases) is not int
            or self.total_cases != expected_total_cases or self.passed_cases != self.total_cases
            # Suite name and count cannot distinguish a substituted inventory
            # (changed case text, order, or expected label). Require the exact
            # canonical hash of the approved inventory, supplied independently.
            or type(expected_evidence_inventory_sha256) is not str
            or not _INVENTORY_SHA256.fullmatch(expected_evidence_inventory_sha256)
            or type(self.evidence_inventory_sha256) is not str
            or self.evidence_inventory_sha256 != expected_evidence_inventory_sha256
        ):
            return False
        # A tag, abbreviated digest, or installed-manifest observation is
        # not executed-revision attestation. The caller owns that provenance.
        if (
            type(expected_digest) is not str
            or not _SHA256_DIGEST.fullmatch(expected_digest)
            or type(self.model_digest) is not str
            or not _SHA256_DIGEST.fullmatch(self.model_digest)
        ):
            return False
        return self.model_digest.removeprefix("sha256:") == expected_digest.removeprefix("sha256:")


def is_model_qualified_for_capability(
    qualifications: Mapping[ModelCapability, ModelCapabilityQualification],
    capability: ModelCapability,
    *,
    expected_digest: Optional[str] = None,
    expected_model_id: Optional[str] = None,
    expected_evidence_version: Optional[str] = None,
    expected_total_cases: Optional[int] = None,
    expected_evidence_inventory_sha256: Optional[str] = None,
) -> bool:
    """Match trusted expectations; missing records or expectations fail closed."""
    record = qualifications.get(capability)
    if type(record) is not ModelCapabilityQualification or record.capability is not capability:
        return False
    return record.is_eligible(
        expected_digest=expected_digest, expected_model_id=expected_model_id,
        expected_capability=capability, expected_evidence_version=expected_evidence_version,
        expected_total_cases=expected_total_cases,
        expected_evidence_inventory_sha256=expected_evidence_inventory_sha256,
    )


def supports_general_chat(capabilities: list[str]) -> bool:
    blocked = {'code_only', 'embedding_only'}
    return not any(cap in blocked for cap in capabilities)
