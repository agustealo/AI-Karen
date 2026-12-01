from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import NAMESPACE_URL, uuid5


class ExecutionStatus(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    PARTIAL_SUCCESS = "partial_success"


class UserFeedbackType(str, Enum):
    THUMBS_UP = "thumbs_up"
    THUMBS_DOWN = "thumbs_down"
    RATING = "rating"
    USER_CORRECTION = "user_correction"
    RETRY = "retry"
    REGENERATION = "regeneration"
    CONVERSATION_ABANDONMENT = "conversation_abandonment"
    FOLLOW_UP_CLARIFICATION = "follow_up_clarification"
    TASK_COMPLETION_CONFIRMATION = "task_completion_confirmation"


@dataclass(slots=True)
class ExecutionOutcome:
    """System-observable facts about execution."""

    status: ExecutionStatus = ExecutionStatus.FAILURE
    latency_ms: float | None = None
    provider_errors: list[str] = field(default_factory=list)
    fallback_count: int = 0
    tool_success: bool | None = None
    plugin_success: bool | None = None
    schema_valid: bool | None = None
    response_completed: bool | None = None
    persistence_success: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "latency_ms": self.latency_ms,
            "provider_errors": self.provider_errors,
            "fallback_count": self.fallback_count,
            "tool_success": self.tool_success,
            "plugin_success": self.plugin_success,
            "schema_valid": self.schema_valid,
            "response_completed": self.response_completed,
            "persistence_success": self.persistence_success,
        }


@dataclass(slots=True)
class UserOutcome:
    """User-observed signals about the interaction."""

    feedback_type: UserFeedbackType | None = None
    rating: float | None = None
    correction_text: str | None = None
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.feedback_type is not None:
            data["feedback_type"] = self.feedback_type.value
        if self.rating is not None:
            data["rating"] = self.rating
        if self.correction_text is not None:
            data["correction_text"] = self.correction_text
        if self.confidence is not None:
            data["confidence"] = self.confidence
        return data


@dataclass(slots=True)
class OutcomeRecord:
    """Durable outcome record linked to an execution trajectory.

    Execution outcome and user outcome are stored separately to prevent
    premature scalar reward calculation.
    """

    outcome_id: str
    trajectory_id: str | None = None
    decision_observation_id: str | None = None
    message_id: str | None = None
    conversation_id: str | None = None

    tenant_id: str | None = None
    user_id: str | None = None

    recorded_at: datetime = field(default_factory=datetime.utcnow)

    execution_outcome: ExecutionOutcome = field(default_factory=ExecutionOutcome)
    user_outcome: UserOutcome = field(default_factory=UserOutcome)

    source: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "outcome_id": self.outcome_id,
            "trajectory_id": self.trajectory_id,
            "decision_observation_id": self.decision_observation_id,
            "message_id": self.message_id,
            "conversation_id": self.conversation_id,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "recorded_at": self.recorded_at.isoformat(),
            "execution_outcome": self.execution_outcome.to_dict(),
            "user_outcome": self.user_outcome.to_dict(),
            "source": self.source,
        }
        if self.metadata:
            data["metadata"] = self.metadata
        return data


class SpecialistParticipationPhase(str, Enum):
    """Observed specialist boundary, not a task outcome or user reward."""

    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class SpecialistParticipationReceipt:
    """Scoped, deterministic observation identity for canonical outcome storage.

    Construction validates shape only; authenticated authority and durable
    acknowledgement must be enforced by the runtime writer.
    """

    tenant_id: str
    user_id: str
    trajectory_id: str
    correlation_id: str
    step_id: str
    specialist_id: str
    phase: SpecialistParticipationPhase
    observed_at: datetime

    def __post_init__(self) -> None:
        for name in (
            "tenant_id",
            "user_id",
            "trajectory_id",
            "correlation_id",
            "step_id",
            "specialist_id",
        ):
            value = getattr(self, name)
            if (
                not isinstance(value, str)
                or not value
                or value != value.strip()
                or len(value) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                raise ValueError(f"Invalid specialist receipt {name}")
        if not isinstance(self.phase, SpecialistParticipationPhase):
            raise ValueError("Invalid specialist receipt phase")
        if (
            not isinstance(self.observed_at, datetime)
            or self.observed_at.utcoffset() is None
        ):
            raise ValueError("Specialist receipt requires an aware timestamp")

    @property
    def receipt_id(self) -> str:
        # Length-prefix fields so separators in legitimate IDs cannot collide.
        fields = (
            self.tenant_id,
            self.user_id,
            self.trajectory_id,
            self.step_id,
            self.phase.value,
        )
        identity = "".join(f"{len(value)}:{value}" for value in fields)
        return str(uuid5(NAMESPACE_URL, "karen:agent.participation.v1:" + identity))

    def to_evidence_payload(self) -> dict[str, Any]:
        """Serialize an observation without inventing a task outcome."""
        return {
            "outcome_id": self.receipt_id,
            "source": "runtime.execution",
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "trajectory_id": self.trajectory_id,
            "correlation_id": self.correlation_id,
            "recorded_at": self.observed_at.isoformat(),
            "metadata": {
                "event_type": "agent.specialist.participation",
                "receipt_version": "specialist-participation.v1",
                "step_id": self.step_id,
                "specialist_id": self.specialist_id,
                "phase": self.phase.value,
            },
        }


def project_governed_tool_receipt(event: dict[str, Any]) -> dict[str, Any]:
    """Shared allowlisted tool acknowledgment, never external-state proof."""
    return {
        "receipt_id": event["outcome_id"],
        "tool_call_id": (event.get("metadata") or {}).get("tool_call_id"),
        "tool_name": (event.get("metadata") or {}).get("tool_name"),
        "tool_version": (event.get("metadata") or {}).get("tool_version"),
        "agent_id": (event.get("metadata") or {}).get("agent_id"),
        "step_id": (event.get("metadata") or {}).get("step_id"),
        "policy_decision_id": (event.get("metadata") or {}).get("policy_decision_id"),
        "success": event.get("tool_success") is True
                   and event.get("status") == "success",
        "error_type": (event.get("metadata") or {}).get("error_type"),
        "result_sha256": (event.get("metadata") or {}).get("result_sha256"),
        "recorded_at": event.get("recorded_at"),
        "execution_scope": "tool_runtime_acknowledgment",
        "independently_verified": False,
    }


SEMANTIC_CUSTODY_PROPOSAL_SCHEMA = "semantic_custody_proposal_v1"


def semantic_custody_proposal_id(
    tenant_id: str, custodian_user_id: str, holdout_sha256: str,
) -> str:
    """One proposal per exact holdout commitment in a custodian's scope.

    Deliberately excludes plan/evaluator identity to deny retargeting that
    exact holdout within this scope. Not a global non-exposure guarantee.
    """
    canonical = json.dumps(
        [SEMANTIC_CUSTODY_PROPOSAL_SCHEMA, tenant_id, custodian_user_id, holdout_sha256],
        separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return "semantic_custody_proposal_" + hashlib.sha256(canonical).hexdigest()


SEMANTIC_CUSTODY_REVIEW_SCHEMA = "semantic_custody_review_v1"


def semantic_custody_review_id(proposal_id: str, phase: str) -> str:
    if phase not in {"confirmed", "withdrawn"}:
        raise ValueError("Invalid semantic review phase")
    return "semantic_custody_review_" + hashlib.sha256(
        json.dumps([SEMANTIC_CUSTODY_REVIEW_SCHEMA, proposal_id, phase],
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()


SEMANTIC_EVALUATION_RESERVATION_SCHEMA = "semantic_evaluation_reservation_v1"


def semantic_evaluation_reservation_id(proposal_id: str) -> str:
    """One immutable reservation per exact scoped proposal, not a runtime lease."""
    return "semantic_evaluation_reservation_" + hashlib.sha256(
        json.dumps([SEMANTIC_EVALUATION_RESERVATION_SCHEMA, proposal_id],
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def semantic_custody_payload_sha256(payload: dict[str, Any]) -> str:
    """Bind the exact redacted ledger payload, including its original clock."""
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")).hexdigest()
