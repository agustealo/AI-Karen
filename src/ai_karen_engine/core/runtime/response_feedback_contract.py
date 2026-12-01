"""Bounded response-rating request and revision contract.

No execution, authorization, persistence or learning side effects. The SQL
owner must verify the live response and apply CAS and receipt writes atomically.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

Rating = Literal["helpful", "not_helpful"]
MAX_REVISION = 9007199254740991  # exact integer across the browser boundary


class FeedbackConflict(ValueError):
    """Stale or exhausted revision; no mutation is authorized."""


def _canonical_uuid(value: str) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("canonical feedback UUID required")
    return value


@dataclass(frozen=True, slots=True)
class FeedbackTarget:
    conversation_id: str
    assistant_message_id: str

    def __post_init__(self) -> None:
        _canonical_uuid(self.conversation_id)
        _canonical_uuid(self.assistant_message_id)

    def validate_scope(self, *, tenant_id: str, user_id: str) -> None:
        _canonical_uuid(tenant_id)
        _canonical_uuid(user_id)


@dataclass(frozen=True, slots=True)
class FeedbackMutation:
    conversation_id: str
    assistant_message_id: str
    idempotency_key: str
    expected_revision: int
    rating: Rating | None

    def __post_init__(self) -> None:
        for value in (self.conversation_id, self.assistant_message_id, self.idempotency_key):
            _canonical_uuid(value)
        if type(self.expected_revision) is not int or not 0 <= self.expected_revision < MAX_REVISION:
            raise ValueError("invalid feedback revision")
        if self.rating is not None and (
            type(self.rating) is not str or self.rating not in ("helpful", "not_helpful")
        ):
            raise ValueError("invalid feedback rating")

    def request_digest(self, *, tenant_id: str, user_id: str) -> str:
        """Bind the logical request to the server-resolved principal, not a client grant."""
        payload = {
            "schema_version": 1,
            "tenant_id": _canonical_uuid(tenant_id),
            "user_id": _canonical_uuid(user_id),
            "conversation_id": self.conversation_id,
            "assistant_message_id": self.assistant_message_id,
            "idempotency_key": self.idempotency_key,
            "expected_revision": self.expected_revision,
            "rating": self.rating,
        }
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")).hexdigest()

    def next_revision(self, current_revision: int) -> int:
        """Calculate the next revision only after a locked authoritative read.

        Zero means no prior record; clearing a rating must retain its revision.
        This calculation is not a database CAS or an idempotency receipt.
        """
        if (
            type(current_revision) is not int
            or current_revision != self.expected_revision
            or not 0 <= current_revision < MAX_REVISION
        ):
            raise FeedbackConflict("feedback_revision_conflict")
        return current_revision + 1
