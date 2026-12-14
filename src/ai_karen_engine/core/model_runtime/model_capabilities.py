from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional


class ModelCapability(str, Enum):
    """Canonical cognitive capability dimensions qualified independently."""

    ORDINARY_CONVERSATION = "ordinary_conversation"
    CODING = "coding"
    SEMANTIC_ASSESSMENT = "semantic_assessment"
    MEMORY_EXTRACTION = "memory_extraction"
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
    """Evidence-bound qualification record for one model revision and capability."""

    model_id: str
    capability: ModelCapability
    status: CapabilityQualificationStatus
    model_digest: Optional[str] = None
    evidence_version: Optional[str] = None
    passed_cases: int = 0
    total_cases: int = 0

    def is_eligible(self, *, expected_digest: Optional[str] = None) -> bool:
        """Fail closed unless explicitly QUALIFIED with valid evidence and matching digest."""
        if self.status is not CapabilityQualificationStatus.QUALIFIED:
            return False
        if not self.evidence_version or self.total_cases <= 0:
            return False
        if self.passed_cases < 0 or self.passed_cases > self.total_cases:
            return False
        # A mutable model tag is not evidence of the evaluated revision.
        # Callers must attest the executed digest; absent or blank identity
        # cannot be qualified, even when the stored status says QUALIFIED.
        if not isinstance(expected_digest, str) or not expected_digest.strip():
            return False
        if not self.model_digest or self.model_digest != expected_digest:
            return False
        return True


def is_model_qualified_for_capability(
    qualifications: Mapping[ModelCapability, ModelCapabilityQualification],
    capability: ModelCapability,
    *,
    expected_digest: Optional[str] = None,
) -> bool:
    """Availability never implies qualification; missing records fail closed."""
    record = qualifications.get(capability)
    if record is None or record.capability is not capability:
        return False
    return record.is_eligible(expected_digest=expected_digest)


def supports_general_chat(capabilities: list[str]) -> bool:
    blocked = {'code_only', 'embedding_only'}
    return not any(cap in blocked for cap in capabilities)
