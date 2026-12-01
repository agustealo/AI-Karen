from __future__ import annotations

import json
import logging
import math
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import text

from ai_karen_engine.core.runtime.outcome.contracts import (
    SpecialistParticipationPhase,
    SpecialistParticipationReceipt,
    SEMANTIC_CUSTODY_PROPOSAL_SCHEMA,
    SEMANTIC_CUSTODY_REVIEW_SCHEMA,
    semantic_custody_review_id,
    SEMANTIC_EVALUATION_RESERVATION_SCHEMA,
    semantic_evaluation_reservation_id,
    semantic_custody_payload_sha256,
    semantic_custody_proposal_id,
)

from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope, transaction_scope

logger = logging.getLogger(__name__)


class OutcomeStoreError(RuntimeError):
    """Durable outcome persistence or retrieval failed."""


class OutcomeStore(ABC):
    """Abstract storage for append-only outcome evidence."""

    @abstractmethod
    def save_outcome(self, payload: dict[str, Any]) -> None:
        """Persist an outcome payload."""

    async def save_outcome_async(self, payload: dict[str, Any]) -> None:
        """Persist without blocking an async runtime path.

        Stores with native async I/O should override this method. The default
        delegates synchronous adapters to a worker thread so they cannot block
        the event loop.
        """
        import asyncio

        await asyncio.to_thread(self.save_outcome, payload)

    async def save_unique_outcome_async(self, payload: dict[str, Any]) -> None:
        """Strict append required for governed action receipts."""
        raise OutcomeStoreError("Strict append-only outcome persistence unavailable")

    async def save_unique_outcomes_async(
        self, payloads: list[dict[str, Any]]
    ) -> None:
        """Atomic, tenant-scoped strict batch for verified evaluation evidence.

        Reject adapters without native atomicity. Never implement as a loop
        of separately committed single-outcome writes.
        """
        if payloads:
            raise OutcomeStoreError(
                "Atomic governed outcome batch persistence unavailable"
            )

    async def list_specialist_participation_async(
        self,
        *,
        trajectory_id: str,
        correlation_id: str,
        tenant_id: str,
        user_id: str,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Read durable specialist observations for the exact principal and run."""
        raise OutcomeStoreError("Specialist participation evidence unavailable")

    async def list_task_reviews_async(
        self, task_id: str, *, tenant_id: str, user_id: str, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Owner-scoped task review history, never a tenant-wide fallback."""
        raise OutcomeStoreError("Task review history is not available")

    async def list_governed_tool_receipts_async(
        self,
        *,
        trajectory_id: str,
        tenant_id: str,
        user_id: str,
        limit: int = 50,
        correlation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List tool-runtime receipts only for the exact principal and run."""
        raise OutcomeStoreError("Governed tool receipts are unavailable")

    def list_scoped_outcomes_by_ids(
        self,
        tenant_id: str,
        *,
        user_id: str,
        outcome_ids: list[str],
        source: str,
    ) -> list[dict[str, Any]]:
        """Read exact receipts for one principal. No unscoped fallback."""
        raise OutcomeStoreError("Scoped receipt lookup is not available")

    def list_scoped_model_operational_outcomes(
        self, tenant_id: str, *, user_id: str, task_type: str, limit: int,
    ) -> list[dict[str, Any]]:
        """Read model-attributed execution evidence before applying the bound."""
        raise OutcomeStoreError("Scoped model operational evidence unavailable")

    def list_scoped_ml_predictor_outcomes(
        self, tenant_id: str, *, user_id: str, limit: int,
    ) -> list[dict[str, Any]]:
        """Return ONLY evaluated predictor rows, bounded after schema filtering.

        A missing specialized store implementation cannot silently fall back
        to an unfiltered shared evidence window.
        """
        raise OutcomeStoreError("Scoped predictor-only evidence query unavailable")

    @abstractmethod
    def get_for_trajectory(
        self,
        trajectory_id: str,
        *,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return outcome evidence linked to a trajectory."""

    @abstractmethod
    def list_for_tenant(
        self,
        tenant_id: str,
        *,
        limit: int = 100,
        user_id: str | None = None,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        """List recent tenant-scoped outcome evidence."""


class InMemoryOutcomeStore(OutcomeStore):
    """Non-durable test store. Production composition uses PostgreSQL."""

    def __init__(self) -> None:
        self._records: list[dict[str, Any]] = []
        self._trajectory_index: dict[str, list[int]] = {}
        self._tenant_index: dict[str, list[int]] = {}

    def save_outcome(self, payload: dict[str, Any]) -> None:
        if PostgresOutcomeStore._is_specialist_participation(payload):
            raise OutcomeStoreError("Specialist participation requires durable persistence")
        idx = len(self._records)
        record = dict(payload)
        self._records.append(record)
        trajectory_id = record.get("trajectory_id")
        tenant_id = record.get("tenant_id") or "_unknown"
        if trajectory_id:
            self._trajectory_index.setdefault(str(trajectory_id), []).append(idx)
        self._tenant_index.setdefault(str(tenant_id), []).append(idx)

    async def save_unique_outcome_async(self, payload: dict[str, Any]) -> None:
        identifier = str(payload.get("outcome_id") or "").strip()
        if not identifier or any(
            item.get("outcome_id") == identifier for item in self._records
        ):
            raise OutcomeStoreError("Duplicate or missing governed outcome identifier")
        self.save_outcome(payload)

    async def save_unique_outcomes_async(
        self, payloads: list[dict[str, Any]]
    ) -> None:
        if not payloads:
            return
        identities = [str(p.get("outcome_id") or "").strip() for p in payloads]
        tenants = {p.get("tenant_id") for p in payloads}
        if (
            any(not key for key in identities)
            or len(set(identities)) != len(identities)
            or len(tenants) != 1
            or not next(iter(tenants))
            or any(item.get("outcome_id") in identities for item in self._records)
        ):
            raise OutcomeStoreError(
                "Atomic in-memory evaluation batch contains duplicate or cross-tenant identity"
            )
        # Validate the entire set before allowing any mutation.
        for payload in payloads:
            if payload.get("source") != "intelligence.ml":
                raise OutcomeStoreError(
                    "Atomic evaluation batches must contain governed ML evidence"
                )
            PostgresOutcomeStore._validated_identity(payload)
        for payload in payloads:
            self.save_outcome(payload)

    def get_for_trajectory(
        self,
        trajectory_id: str,
        *,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        indices = self._trajectory_index.get(trajectory_id, [])
        records = [self._records[i] for i in indices if i < len(self._records)]
        if tenant_id is not None:
            records = [record for record in records if record.get("tenant_id") == tenant_id]
        return [dict(record) for record in records]

    async def list_governed_tool_receipts_async(
        self,
        *,
        trajectory_id: str,
        tenant_id: str,
        user_id: str,
        limit: int = 50,
        correlation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if correlation_id is not None:
            raise OutcomeStoreError("Correlated tool evidence requires durable persistence")
        if not trajectory_id or not tenant_id or not user_id:
            raise OutcomeStoreError("Tool receipt scope is required")
        events = [
            record
            for record in self.get_for_trajectory(
                trajectory_id, tenant_id=tenant_id,
            )
            if record.get("user_id") == user_id
            and record.get("source") == "runtime.execution"
            and (record.get("metadata") or {}).get("event_type")
            == "agent.tool.execution"
            and (record.get("metadata") or {}).get("receipt_version")
            == "governed-tool.v1"
        ]
        return sorted(
            events,
            key=lambda value: (
                str(value.get("recorded_at") or ""),
                str(value.get("outcome_id") or ""),
            ),
            reverse=True,
        )[:max(1, min(int(limit), 100))]

    async def list_task_reviews_async(
        self, task_id: str, *, tenant_id: str, user_id: str, limit: int = 50,
    ) -> list[dict[str, Any]]:
        if not tenant_id or not user_id:
            raise OutcomeStoreError("Tenant and user required")
        events = [
            dict(item)
            for item in self.get_for_trajectory(
                f"task:{task_id}", tenant_id=tenant_id,
            )
            if item.get("user_id") == user_id
            and item.get("source") == "user.feedback"
            and item.get("feedback_type") == "task_completion_confirmation"
            and item.get("task_id") == task_id
        ]
        return sorted(
            events, key=lambda item: (
                str(item.get("recorded_at") or ""),
                str(item.get("outcome_id") or ""),
            ), reverse=True,
        )[:max(1, min(int(limit), 100))]

    def list_scoped_outcomes_by_ids(
        self, tenant_id: str, *, user_id: str,
        outcome_ids: list[str], source: str,
    ) -> list[dict[str, Any]]:
        if (
            not tenant_id or tenant_id == "default" or not user_id
            or source not in {"runtime.execution", "user.feedback", "intelligence.ml"}
            or not 1 <= len(outcome_ids) <= 1000
            or any(not isinstance(value, str) or not value for value in outcome_ids)
            or len(set(outcome_ids)) != len(outcome_ids)
        ):
            raise OutcomeStoreError("Exact scoped outcome receipt query required")
        from copy import deepcopy

        wanted = set(outcome_ids)
        return [
            deepcopy(row) for row in self._records
            if row.get("tenant_id") == tenant_id
            and row.get("user_id") == user_id
            and row.get("source") == source
            and row.get("outcome_id") in wanted
        ]

    def list_scoped_model_operational_outcomes(
        self, tenant_id: str, *, user_id: str, task_type: str, limit: int,
    ) -> list[dict[str, Any]]:
        PostgresOutcomeStore._validate_model_operational_scope(
            tenant_id, user_id, task_type, limit,
        )
        from copy import deepcopy

        rows = [
            row for row in self._records
            if row.get("tenant_id") == tenant_id
            and row.get("user_id") == user_id
            and row.get("source") == "runtime.execution"
            and not PostgresOutcomeStore._is_specialist_participation(row)
            and isinstance(row.get("metadata"), dict)
            and row["metadata"].get("task_type") == task_type
            and row["metadata"].get("model_attribution") == "single_provider_model"
        ]
        rows.sort(
            key=lambda row: (
                str(row.get("recorded_at") or ""), str(row.get("outcome_id") or ""),
            ),
            reverse=True,
        )
        return deepcopy(rows[:limit])

    def list_scoped_ml_predictor_outcomes(
        self, tenant_id: str, *, user_id: str, limit: int,
    ) -> list[dict[str, Any]]:
        if (
            not isinstance(tenant_id, str) or not tenant_id.strip()
            or tenant_id == "default"
            or not isinstance(user_id, str) or not user_id.strip()
            or type(limit) is not int or not 1 <= limit <= 1000
        ):
            raise OutcomeStoreError("Exact scoped numeric evidence query required")
        from copy import deepcopy

        rows = [
            row for row in reversed(self._records)
            if row.get("tenant_id") == tenant_id
            and row.get("user_id") == user_id
            and row.get("source") == "intelligence.ml"
            and isinstance(row.get("metadata"), dict)
            and row["metadata"].get("schema_version") == "ml_predictor_evidence_v1"
        ]
        return [deepcopy(row) for row in rows[:limit]]

    def list_for_tenant(
        self,
        tenant_id: str,
        *,
        limit: int = 100,
        user_id: str | None = None,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        indices = self._tenant_index.get(tenant_id or "_unknown", [])
        records = [self._records[i] for i in indices if i < len(self._records)]
        if user_id is not None:
            records = [record for record in records if str(record.get("user_id") or "") == user_id]
        if source is not None:
            if source not in {"runtime.execution", "user.feedback", "intelligence.ml"}:
                raise ValueError("Unsupported governed outcome evidence source")
            records = [record for record in records if record.get("source") == source]
        return [dict(record) for record in records[-limit:]]


class PostgresOutcomeStore(OutcomeStore):
    """Canonical PostgreSQL-backed append-only outcome evidence store."""

    @staticmethod
    def _require_tenant(tenant_id: str | None) -> str:
        tenant = str(tenant_id or "").strip()
        if not tenant or tenant == "default":
            raise OutcomeStoreError("Explicit tenant_id is required for outcome persistence")
        return tenant

    @staticmethod
    def _payload_from_row(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, str):
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        raise OutcomeStoreError("Stored outcome payload is not a JSON object")

    @staticmethod
    def _insert_statement():
        return text(
            """
            INSERT INTO public.outcome_records (
                outcome_id,
                trajectory_id,
                decision_observation_id,
                request_id,
                correlation_id,
                message_id,
                conversation_id,
                session_id,
                tenant_id,
                user_id,
                source,
                recorded_at,
                payload
            ) VALUES (
                :outcome_id,
                :trajectory_id,
                :decision_observation_id,
                :request_id,
                :correlation_id,
                :message_id,
                :conversation_id,
                :session_id,
                CAST(:tenant_id AS uuid),
                NULLIF(:user_id, '')::uuid,
                :source,
                COALESCE(CAST(:recorded_at AS timestamptz), now()),
                CAST(:payload AS jsonb)
            )
            ON CONFLICT (outcome_id) DO NOTHING
            """
        )

    @staticmethod
    def _normalize_recorded_at(value: Any) -> datetime | None:
        if value is None or value == "":
            return None
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                return None
            if normalized.endswith("Z"):
                normalized = f"{normalized[:-1]}+00:00"
            try:
                parsed = datetime.fromisoformat(normalized)
            except ValueError as exc:
                raise OutcomeStoreError("recorded_at must be an ISO-8601 timestamp") from exc
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
        raise OutcomeStoreError(
            "recorded_at must be a datetime, ISO-8601 string, or null"
        )

    @staticmethod
    def _insert_params(
        payload: dict[str, Any],
        *,
        tenant_id: str,
        source: str,
    ) -> dict[str, Any]:
        return {
            "outcome_id": payload.get("outcome_id"),
            "trajectory_id": payload.get("trajectory_id"),
            "decision_observation_id": payload.get("decision_observation_id"),
            "request_id": payload.get("request_id"),
            "correlation_id": payload.get("correlation_id"),
            "message_id": payload.get("message_id"),
            "conversation_id": payload.get("conversation_id"),
            "session_id": payload.get("session_id"),
            "tenant_id": tenant_id,
            "user_id": str(payload.get("user_id") or ""),
            "source": source,
            "recorded_at": PostgresOutcomeStore._normalize_recorded_at(
                payload.get("recorded_at")
            ),
            "payload": json.dumps(payload, default=str),
        }

    @staticmethod
    def _validate_verification_review(
        payload: dict[str, Any], metadata: dict[str, Any],
    ) -> None:
        """Strict redacted review receipt inside the existing ML ledger.

        The trusted reviewer adapter enforces authenticated RBAC before writes.
        This check fences schema and identity even at the storage boundary.
        """
        required = {
            "schema_version", "evidence_kind", "evidence_source",
            "evidence_ref", "decision_observation_id",
            "observation_sha256", "reviewer_user_id",
            "utility_policy_version", "value",
        }
        identifier = payload.get("outcome_id")
        ref = metadata.get("evidence_ref")
        digest = metadata.get("observation_sha256")
        reviewer = metadata.get("reviewer_user_id")
        kind = metadata.get("evidence_kind")
        value = metadata.get("value")
        if (
            set(metadata) != required
            or kind not in {"reward", "verification_need"}
            or metadata.get("evidence_source") not in {
                "human_review", "independent_test",
            }
            or not isinstance(ref, str)
            or not 1 <= len(ref) <= 256
            or not ref.isascii()
            or not all(ch.isalnum() or ch in "-._:/" for ch in ref)
            or identifier != ref
            or not isinstance(metadata.get("decision_observation_id"), str)
            or not metadata["decision_observation_id"]
            or payload.get("decision_observation_id")
            != metadata["decision_observation_id"]
            or not isinstance(digest, str)
            or len(digest) != 64
            or not all(ch in "0123456789abcdef" for ch in digest)
            or not isinstance(reviewer, str)
            or not reviewer.strip()
            or reviewer == payload.get("user_id")
            or not payload.get("user_id")
            or not isinstance(metadata.get("utility_policy_version"), str)
            or not metadata["utility_policy_version"]
            or (
                kind == "verification_need"
                and not isinstance(value, bool)
            )
            or (
                kind == "reward"
                and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or not 0.0 <= value <= 1.0
                )
            )
        ):
            raise OutcomeStoreError(
                "Verification review requires exact independently issued scoped evidence"
            )

    @staticmethod
    def _validate_curated_oracle_review(
        payload: dict[str, Any], metadata: dict[str, Any],
    ) -> None:
        """Validate a redacted scoped KCM reviewer receipt at the store edge.

        Reviewer authentication and case integrity are enforced by the
        canonical evaluation adapter. This owns only the persisted contract.
        """
        required = {
            "schema_version", "receipt_id", "model_id", "reviewer_user_id",
            "reviewer_session_present", "reviewed_at",
            "exact_snapshot_sha256", "review_acknowledged",
            "review_phase", "proposal_outcome_id",
        }
        receipt = metadata.get("receipt_id")
        subject = payload.get("user_id")
        reviewer = metadata.get("reviewer_user_id")
        digest = metadata.get("exact_snapshot_sha256")
        identifier = payload.get("outcome_id")
        phase = metadata.get("review_phase")
        proposed_id = metadata.get("proposal_outcome_id")
        if (
            set(metadata) != required
            or phase not in {"proposed", "confirmed"}
            or not isinstance(proposed_id, str)
            or not proposed_id.startswith("kcm_curated_review_")
            or len(proposed_id) != len("kcm_curated_review_") + 64
            or any(ch not in "0123456789abcdef"
                   for ch in proposed_id[len("kcm_curated_review_"):])
            or (phase == "proposed" and identifier != proposed_id)
            or (phase == "confirmed" and identifier == proposed_id)
            or not isinstance(subject, str) or not subject.strip()
            or not isinstance(reviewer, str) or not reviewer.strip()
            or reviewer == subject
            or not isinstance(receipt, str) or len(receipt) != 32
            or any(ch not in "0123456789abcdef" for ch in receipt)
            or not isinstance(metadata.get("model_id"), str)
            or not 1 <= len(metadata["model_id"]) <= 256
            or not isinstance(identifier, str)
            or not identifier.startswith("kcm_curated_review_")
            or len(identifier) != len("kcm_curated_review_") + 64
            or any(ch not in "0123456789abcdef"
                   for ch in identifier[len("kcm_curated_review_"):])
            or not isinstance(digest, str) or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
            or metadata.get("reviewer_session_present") is not True
            or metadata.get("review_acknowledged") is not (phase == "confirmed")
            or not isinstance(metadata.get("reviewed_at"), str)
            or not isinstance(payload.get("recorded_at"), str)
        ):
            raise OutcomeStoreError("Malformed scoped KCM oracle review receipt")
        try:
            reviewed = datetime.fromisoformat(
                metadata["reviewed_at"].replace("Z", "+00:00")
            )
            recorded = datetime.fromisoformat(
                payload["recorded_at"].replace("Z", "+00:00")
            )
        except (TypeError, ValueError) as exc:
            raise OutcomeStoreError("Invalid KCM reviewer timestamp") from exc
        if (
            reviewed.utcoffset() is None
            or recorded.utcoffset() is None
            or reviewed.astimezone(timezone.utc) != recorded.astimezone(timezone.utc)
        ):
            raise OutcomeStoreError("KCM reviewer receipt timestamps disagree")

    @staticmethod
    def _validate_curated_oracle_withdrawal(
        payload: dict[str, Any], metadata: dict[str, Any],
    ) -> None:
        """Strict restrictive reviewer withdrawal in the canonical ML ledger.

        Only the evaluation review authority may issue a withdrawal. The store
        checks the exact redacted shape, review reference and timestamp; it
        never grants authority from an outcome row.
        """
        required = {
            "schema_version", "receipt_id", "model_id",
            "reviewer_user_id", "review_confirmed_outcome_id",
            "review_snapshot_sha256", "revoked_at",
            "reason_code", "review_withdrawn",
        }
        identifier = payload.get("outcome_id")
        reviewer = metadata.get("reviewer_user_id")
        digest = metadata.get("review_snapshot_sha256")
        confirmation = metadata.get("review_confirmed_outcome_id")
        receipt_id = metadata.get("receipt_id")
        if (
            set(metadata) != required
            or not isinstance(payload.get("user_id"), str)
            or not payload["user_id"].strip()
            or not isinstance(reviewer, str) or not reviewer.strip()
            or reviewer == payload["user_id"]
            or not isinstance(identifier, str)
            or not identifier.startswith("kcm_curated_withdrawal_")
            or len(identifier) != len("kcm_curated_withdrawal_") + 64
            or any(ch not in "0123456789abcdef"
                   for ch in identifier[len("kcm_curated_withdrawal_"):])
            or not isinstance(confirmation, str)
            or not confirmation.startswith("kcm_curated_review_")
            or len(confirmation) != len("kcm_curated_review_") + 64
            or any(ch not in "0123456789abcdef"
                   for ch in confirmation[len("kcm_curated_review_"):])
            or not isinstance(receipt_id, str)
            or len(receipt_id) != 32
            or any(ch not in "0123456789abcdef" for ch in receipt_id)
            or not isinstance(metadata.get("model_id"), str)
            or not 1 <= len(metadata["model_id"]) <= 256
            or not isinstance(digest, str) or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
            or metadata.get("reason_code") != "reviewer_withdrawal"
            or metadata.get("review_withdrawn") is not True
            or not isinstance(payload.get("recorded_at"), str)
            or not isinstance(metadata.get("revoked_at"), str)
        ):
            raise OutcomeStoreError("Malformed KCM oracle review withdrawal")
        try:
            revoked = datetime.fromisoformat(
                metadata["revoked_at"].replace("Z", "+00:00")
            )
            recorded = datetime.fromisoformat(
                payload["recorded_at"].replace("Z", "+00:00")
            )
        except (TypeError, ValueError) as exc:
            raise OutcomeStoreError("Malformed KCM withdrawal timestamp") from exc
        if (
            revoked.utcoffset() is None
            or recorded.utcoffset() is None
            or revoked.astimezone(timezone.utc) != recorded.astimezone(timezone.utc)
        ):
            raise OutcomeStoreError("KCM withdrawal timestamps disagree")

    @staticmethod
    def _is_specialist_participation(payload: dict[str, Any]) -> bool:
        metadata = payload.get("metadata")
        return isinstance(metadata, dict) and (
            metadata.get("event_type") == "agent.specialist.participation"
            or metadata.get("receipt_version") == "specialist-participation.v1"
        )

    @staticmethod
    def _validate_specialist_participation(payload: dict[str, Any]) -> None:
        """Validate the exact observation envelope; never infer task success."""
        metadata = payload.get("metadata")
        if (
            set(payload) != {
                "outcome_id", "source", "tenant_id", "user_id", "trajectory_id",
                "correlation_id", "recorded_at", "metadata",
            }
            or payload.get("source") != "runtime.execution"
            or not isinstance(metadata, dict)
            or set(metadata) != {
                "event_type", "receipt_version", "step_id", "specialist_id", "phase",
            }
            or metadata.get("event_type") != "agent.specialist.participation"
            or metadata.get("receipt_version") != "specialist-participation.v1"
            or not isinstance(payload.get("recorded_at"), str)
        ):
            raise OutcomeStoreError("Invalid specialist participation envelope")
        try:
            receipt = SpecialistParticipationReceipt(
                tenant_id=payload["tenant_id"],
                user_id=payload["user_id"],
                trajectory_id=payload["trajectory_id"],
                correlation_id=payload["correlation_id"],
                step_id=metadata["step_id"],
                specialist_id=metadata["specialist_id"],
                phase=SpecialistParticipationPhase(metadata["phase"]),
                observed_at=datetime.fromisoformat(payload["recorded_at"]),
            )
        except (TypeError, ValueError) as exc:
            raise OutcomeStoreError("Invalid specialist participation fields") from exc
        if payload != receipt.to_evidence_payload():
            raise OutcomeStoreError("Specialist participation identity or encoding mismatch")

    @staticmethod
    def _validate_semantic_custody_proposal(
        payload: dict[str, Any], metadata: dict[str, Any],
    ) -> None:
        """Accept only the redacted historical proposal; no approval fields."""
        required = {
            "schema_version", "evaluator_user_id", "plan_sha256",
            "calibration_freeze_sha256", "development_sha256", "holdout_sha256",
            "source_snapshot_sha256", "observed_at",
        }
        if (
            set(payload) != {
                "outcome_id", "tenant_id", "user_id", "source", "recorded_at", "metadata",
            }
            or payload.get("source") != "intelligence.ml"
            or set(metadata) != required
            or metadata.get("schema_version") != SEMANTIC_CUSTODY_PROPOSAL_SCHEMA
            or any(
                not isinstance(metadata.get(key), str)
                or re.fullmatch(r"[0-9a-f]{64}", metadata[key]) is None
                for key in (
                    "plan_sha256", "calibration_freeze_sha256", "development_sha256",
                    "holdout_sha256", "source_snapshot_sha256",
                )
            )
            or metadata["development_sha256"] == metadata["holdout_sha256"]
        ):
            raise OutcomeStoreError("Malformed semantic custody proposal")
        try:
            tenant, owner, evaluator = (
                payload["tenant_id"], payload["user_id"], metadata["evaluator_user_id"],
            )
            if any(
                not isinstance(value, str) or str(UUID(value)) != value or UUID(value).int == 0
                for value in (tenant, owner, evaluator)
            ) or owner == evaluator:
                raise ValueError("scope")
            if (
                payload["outcome_id"] != semantic_custody_proposal_id(
                    tenant, owner, metadata["holdout_sha256"],
                )
            ):
                raise ValueError("identity")
            observed = datetime.fromisoformat(metadata["observed_at"])
            recorded = datetime.fromisoformat(payload["recorded_at"])
            if (
                observed.utcoffset() is None or recorded.utcoffset() is None
                or not observed <= recorded <= datetime.now(timezone.utc)
            ):
                raise ValueError("chronology")
        except (TypeError, ValueError, AttributeError, OverflowError) as exc:
            raise OutcomeStoreError("Invalid semantic custody proposal identity or time") from exc

    @staticmethod
    def _validate_semantic_custody_review(
        payload: dict[str, Any], metadata: dict[str, Any],
    ) -> None:
        """Strict non-authorizing semantic review event, never predictor evidence."""
        if (
            set(payload) != {
                "outcome_id", "tenant_id", "user_id", "source", "recorded_at", "metadata",
            }
            or payload.get("source") != "intelligence.ml"
            or set(metadata) != {
                "schema_version", "phase", "proposal_outcome_id", "proposal_sha256",
                "reviewer_user_id", "evaluator_user_id", "holdout_sha256",
                "confirmation_outcome_id",
            }
            or metadata.get("schema_version") != SEMANTIC_CUSTODY_REVIEW_SCHEMA
            or metadata.get("phase") not in ("confirmed", "withdrawn")
            or any(
                not isinstance(metadata.get(key), str)
                or re.fullmatch(r"[0-9a-f]{64}", metadata[key]) is None
                for key in ("proposal_sha256", "holdout_sha256")
            )
        ):
            raise OutcomeStoreError("Malformed semantic custody review event")
        try:
            tenant, owner, evaluator, reviewer = (
                payload["tenant_id"], payload["user_id"],
                metadata["evaluator_user_id"], metadata["reviewer_user_id"],
            )
            if any(
                not isinstance(value, str) or str(UUID(value)) != value or UUID(value).int == 0
                for value in (tenant, owner, evaluator, reviewer)
            ) or len({owner, evaluator, reviewer}) != 3:
                raise ValueError("scope")
            proposal_id = semantic_custody_proposal_id(tenant, owner, metadata["holdout_sha256"])
            if (
                metadata["proposal_outcome_id"] != proposal_id
                or metadata["confirmation_outcome_id"] != semantic_custody_review_id(proposal_id, "confirmed")
                or payload["outcome_id"] != semantic_custody_review_id(proposal_id, metadata["phase"])
            ):
                raise ValueError("identity")
            recorded = datetime.fromisoformat(payload["recorded_at"])
            if recorded.utcoffset() is None or recorded > datetime.now(timezone.utc):
                raise ValueError("chronology")
        except (TypeError, ValueError, AttributeError, OverflowError) as exc:
            raise OutcomeStoreError("Invalid semantic custody review identity or time") from exc

    @staticmethod
    def _validate_semantic_evaluation_reservation(
        payload: dict[str, Any], metadata: dict[str, Any],
    ) -> None:
        required = {
            "schema_version", "proposal_outcome_id", "proposal_sha256",
            "confirmation_outcome_id", "confirmation_sha256", "holdout_sha256",
            "plan_sha256", "source_snapshot_sha256", "reviewer_user_id", "evaluator_user_id",
        }
        if (
            set(metadata) != required
            or metadata.get("schema_version") != SEMANTIC_EVALUATION_RESERVATION_SCHEMA
            or any(
                not isinstance(metadata.get(key), str)
                or re.fullmatch(r"[0-9a-f]{64}", metadata[key]) is None
                for key in ("confirmation_sha256", "plan_sha256", "source_snapshot_sha256")
            )
            or payload.get("outcome_id") != semantic_evaluation_reservation_id(
                metadata.get("proposal_outcome_id", ""),
            )
        ):
            raise OutcomeStoreError("Malformed semantic evaluation reservation")
        # Reuse the exact identity, actor and chronology checks of review events.
        review = {
            key: metadata[key] for key in (
                "proposal_outcome_id", "proposal_sha256", "reviewer_user_id",
                "evaluator_user_id", "holdout_sha256", "confirmation_outcome_id",
            )
        }
        review.update(schema_version=SEMANTIC_CUSTODY_REVIEW_SCHEMA, phase="confirmed")
        PostgresOutcomeStore._validate_semantic_custody_review(
            {**payload, "outcome_id": metadata["confirmation_outcome_id"], "metadata": review},
            review,
        )

    @staticmethod
    def _semantic_custody_schema(payload: dict[str, Any]) -> str | None:
        metadata = payload.get("metadata")
        schema = metadata.get("schema_version") if isinstance(metadata, dict) else None
        return schema if schema in (
            SEMANTIC_CUSTODY_PROPOSAL_SCHEMA, SEMANTIC_CUSTODY_REVIEW_SCHEMA,
            SEMANTIC_EVALUATION_RESERVATION_SCHEMA,
        ) else None

    @staticmethod
    async def _fence_semantic_custody_append(session: Any, payload: dict[str, Any]) -> None:
        """Serialize review/withdrawal/reservation on the existing proposal row.

        A new statement after acquiring the row lock must see the last
        committed events. Deny other isolation levels instead of trusting
        an earlier repeatable-read snapshot. No external I/O under the lock.
        """
        schema = PostgresOutcomeStore._semantic_custody_schema(payload)
        if schema not in (SEMANTIC_CUSTODY_REVIEW_SCHEMA, SEMANTIC_EVALUATION_RESERVATION_SCHEMA):
            return
        metadata = payload["metadata"]
        proposal_id = metadata["proposal_outcome_id"]
        confirmation_id = semantic_custody_review_id(proposal_id, "confirmed")
        withdrawal_id = semantic_custody_review_id(proposal_id, "withdrawn")
        reservation_id = semantic_evaluation_reservation_id(proposal_id)
        scope = {"tenant": payload["tenant_id"], "owner": payload["user_id"]}
        isolation = await session.execute(text("SHOW transaction_isolation"))
        if isolation.scalar_one() != "read committed":
            raise OutcomeStoreError("Semantic custody requires read committed transaction")
        locked = await session.execute(text("""
            SELECT payload FROM public.outcome_records
            WHERE tenant_id=CAST(:tenant AS uuid) AND user_id=CAST(:owner AS uuid)
              AND source='intelligence.ml' AND outcome_id=:proposal
            FOR UPDATE
        """), {**scope, "proposal": proposal_id})
        if locked.scalar_one_or_none() is None:
            raise OutcomeStoreError("Semantic custody proposal unavailable under lock")
        result = await session.execute(text("""
            SELECT outcome_id, payload FROM public.outcome_records
            WHERE tenant_id=CAST(:tenant AS uuid) AND user_id=CAST(:owner AS uuid)
              AND source='intelligence.ml'
              AND outcome_id=ANY(CAST(:ids AS text[]))
        """), {**scope, "ids": [proposal_id, confirmation_id, withdrawal_id, reservation_id]})
        rows = {}
        for row in result.mappings().all():
            event = PostgresOutcomeStore._payload_from_row(row["payload"])
            PostgresOutcomeStore._validated_identity(event)
            if (
                event["outcome_id"] != row["outcome_id"]
                or event["tenant_id"] != scope["tenant"] or event["user_id"] != scope["owner"]
                or event["source"] != "intelligence.ml"
            ):
                raise OutcomeStoreError("Semantic custody ledger scope mismatch")
            rows[event["outcome_id"]] = event
        proposal = rows.get(proposal_id)
        if (
            proposal is None
            or PostgresOutcomeStore._semantic_custody_schema(proposal) != SEMANTIC_CUSTODY_PROPOSAL_SCHEMA
            or semantic_custody_payload_sha256(proposal) != metadata["proposal_sha256"]
            or proposal["metadata"]["evaluator_user_id"] != metadata["evaluator_user_id"]
            or proposal["metadata"]["holdout_sha256"] != metadata["holdout_sha256"]
            or datetime.fromisoformat(payload["recorded_at"]) < datetime.fromisoformat(proposal["recorded_at"])
        ):
            raise OutcomeStoreError("Semantic custody proposal changed")
        if withdrawal_id in rows:
            raise OutcomeStoreError("Semantic custody review withdrawn")
        confirmation = rows.get(confirmation_id)
        if schema == SEMANTIC_CUSTODY_REVIEW_SCHEMA and metadata["phase"] == "confirmed":
            if confirmation is not None or reservation_id in rows:
                raise OutcomeStoreError("Semantic custody confirmation already exists")
            return
        if (
            confirmation is None
            or PostgresOutcomeStore._semantic_custody_schema(confirmation) != SEMANTIC_CUSTODY_REVIEW_SCHEMA
            or confirmation["metadata"]["phase"] != "confirmed"
            or any(confirmation["metadata"][key] != metadata[key] for key in (
                "proposal_outcome_id", "proposal_sha256", "reviewer_user_id",
                "evaluator_user_id", "holdout_sha256", "confirmation_outcome_id",
            ))
            or not datetime.fromisoformat(proposal["recorded_at"])
                <= datetime.fromisoformat(confirmation["recorded_at"])
                <= datetime.fromisoformat(payload["recorded_at"])
        ):
            raise OutcomeStoreError("Semantic custody confirmation changed or absent")
        if schema == SEMANTIC_CUSTODY_REVIEW_SCHEMA:
            # A withdrawal remains possible after a reservation. It is not
            # a cancellation of a provider call; no executor exists here.
            return
        if (
            reservation_id in rows
            or semantic_custody_payload_sha256(confirmation) != metadata["confirmation_sha256"]
            or proposal["metadata"]["plan_sha256"] != metadata["plan_sha256"]
            or proposal["metadata"]["source_snapshot_sha256"] != metadata["source_snapshot_sha256"]
        ):
            raise OutcomeStoreError("Semantic evaluation reservation replay or commitment mismatch")
        from ai_karen_engine.config.learning import get_learning_settings
        age = get_learning_settings().kcm_benchmark_max_evidence_age_seconds
        elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(confirmation["recorded_at"])).total_seconds()
        if not 0 <= elapsed < age:
            raise OutcomeStoreError("Semantic custody review expired")

    @staticmethod
    def _validated_identity(payload: dict[str, Any]) -> tuple[str, str]:
        tenant_id = PostgresOutcomeStore._require_tenant(payload.get("tenant_id"))
        source = str(payload.get("source") or "").strip()
        if source not in {
            "runtime.execution", "user.feedback", "intelligence.ml",
        }:
            raise OutcomeStoreError(f"Unsupported outcome source: {source or 'missing'}")
        # Reserved identifiers cannot be minted through generic outcome shapes.
        identifier = payload.get("outcome_id")
        schema = PostgresOutcomeStore._semantic_custody_schema(payload)
        prefixes = (
            ("semantic_custody_proposal_", SEMANTIC_CUSTODY_PROPOSAL_SCHEMA),
            ("semantic_custody_review_", SEMANTIC_CUSTODY_REVIEW_SCHEMA),
            ("semantic_evaluation_reservation_", SEMANTIC_EVALUATION_RESERVATION_SCHEMA),
        )
        if isinstance(identifier, str) and any(
            identifier.startswith(prefix) and schema != expected for prefix, expected in prefixes
        ):
            raise OutcomeStoreError("Reserved semantic outcome identity")
        if schema is not None and source != "intelligence.ml":
            raise OutcomeStoreError("Semantic custody requires governed ML source")
        if PostgresOutcomeStore._is_specialist_participation(payload):
            PostgresOutcomeStore._validate_specialist_participation(payload)
        if source == "intelligence.ml":
            metadata = payload.get("metadata")
            if schema == SEMANTIC_EVALUATION_RESERVATION_SCHEMA:
                PostgresOutcomeStore._validate_semantic_evaluation_reservation(payload, metadata)
                return tenant_id, source
            if (
                isinstance(metadata, dict)
                and metadata.get("schema_version") == SEMANTIC_CUSTODY_REVIEW_SCHEMA
            ):
                PostgresOutcomeStore._validate_semantic_custody_review(payload, metadata)
                return tenant_id, source
            if (
                isinstance(metadata, dict)
                and metadata.get("schema_version") == SEMANTIC_CUSTODY_PROPOSAL_SCHEMA
            ):
                PostgresOutcomeStore._validate_semantic_custody_proposal(payload, metadata)
                return tenant_id, source
            if (
                isinstance(metadata, dict)
                and metadata.get("schema_version") == "ml_verification_review_v1"
            ):
                PostgresOutcomeStore._validate_verification_review(payload, metadata)
                return tenant_id, source
            if (
                isinstance(metadata, dict)
                and metadata.get("schema_version")
                == "kcm_curated_oracle_reviewer_observation_v1"
            ):
                PostgresOutcomeStore._validate_curated_oracle_review(
                    payload, metadata,
                )
                return tenant_id, source
            if (
                isinstance(metadata, dict)
                and metadata.get("schema_version")
                == "kcm_curated_oracle_reviewer_withdrawal_v1"
            ):
                PostgresOutcomeStore._validate_curated_oracle_withdrawal(
                    payload, metadata,
                )
                return tenant_id, source
            if (
                not payload.get("user_id")
                or not payload.get("outcome_id")
                or not isinstance(metadata, dict)
                or metadata.get("schema_version") != "ml_predictor_evidence_v1"
                or metadata.get("label_source") not in {
                    "human_review", "heldout_evaluation",
                }
                or not isinstance(metadata.get("label_evidence_ref"), str)
                or not metadata["label_evidence_ref"]
                or not isinstance(metadata.get("correct"), bool)
                or not isinstance(metadata.get("task"), str)
                or not isinstance(metadata.get("model_id"), str)
                or not isinstance(metadata.get("model_version"), str)
                or not isinstance(metadata.get("feature_version"), str)
                or not all(metadata.get(k) for k in (
                    "task", "model_id", "model_version", "feature_version",
                ))
                or set(metadata) != {
                    "schema_version", "label_source", "label_evidence_ref",
                    "task", "model_id", "model_version", "feature_version",
                    "correct", "raw_probability", "calibrated_probability",
                    "confidence", "calibration_error", "latency_ms",
                    "fallback_used",
                }
                or any(
                    isinstance(metadata.get(k), bool)
                    or not isinstance(metadata.get(k), (int, float))
                    or not math.isfinite(metadata[k])
                    or not 0 <= metadata[k] <= 1
                    for k in (
                        "raw_probability", "calibrated_probability",
                        "confidence", "calibration_error",
                    )
                )
                or isinstance(metadata.get("latency_ms"), bool)
                or not isinstance(metadata.get("latency_ms"), (int, float))
                or not math.isfinite(metadata["latency_ms"])
                or not 0 <= metadata["latency_ms"] <= 600000
                or not isinstance(metadata.get("fallback_used"), bool)
                or len(metadata["label_evidence_ref"]) > 256
                or not metadata["label_evidence_ref"].isascii()
                or not all(
                    ch.isalnum() or ch in "-._:/"
                    for ch in metadata["label_evidence_ref"]
                )
            ):
                raise OutcomeStoreError(
                    "ML evidence requires trusted scoped evaluation provenance without raw labels"
                )
        return tenant_id, source

    def save_outcome(self, payload: dict[str, Any]) -> None:
        tenant_id, source = self._validated_identity(payload)
        if self._is_specialist_participation(payload):
            raise OutcomeStoreError("Specialist participation requires strict append")
        if self._semantic_custody_schema(payload) is not None:
            raise OutcomeStoreError("Semantic custody requires strict append")
        try:
            with transaction_scope(tenant_id) as session:
                session.execute(
                    self._insert_statement(),
                    self._insert_params(payload, tenant_id=tenant_id, source=source),
                )
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.save_failed",
                extra={
                    "outcome_id": payload.get("outcome_id"),
                    "tenant_id": tenant_id,
                    "user_id": payload.get("user_id"),
                    "source": source,
                },
            )
            raise OutcomeStoreError("Outcome persistence failed") from exc

    async def save_unique_outcome_async(self, payload: dict[str, Any]) -> None:
        """Commit exactly one new row or fail; never accept silent conflict."""
        tenant, _ = self._validated_identity(payload)
        try:
            async with async_transaction_scope(tenant) as session:
                await self.append_in_transaction(session, payload)
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.strict_append_failed",
                extra={
                    "outcome_id": payload.get("outcome_id"),
                    "tenant_id": tenant,
                    "error_type": type(exc).__name__,
                },
            )
            raise OutcomeStoreError("Governed outcome was not durably appended") from exc

    async def save_unique_outcomes_async(
        self, payloads: list[dict[str, Any]]
    ) -> None:
        """One transaction or no evidence: batch is never partially learned."""
        if not payloads:
            return
        if len(payloads) > 5000:
            raise OutcomeStoreError("Governed evaluation batch exceeds safety limit")
        identities = [str(p.get("outcome_id") or "").strip() for p in payloads]
        if any(not v for v in identities) or len(set(identities)) != len(identities):
            raise OutcomeStoreError("Evaluation batch IDs must be unique")
        tenants = set()
        for payload in payloads:
            tenant, source = self._validated_identity(payload)
            if source != "intelligence.ml":
                raise OutcomeStoreError("Only evaluated ML evidence may be batch appended")
            tenants.add(tenant)
        if len(tenants) != 1:
            raise OutcomeStoreError("Cross-tenant evidence batch is forbidden")
        tenant = next(iter(tenants))
        try:
            async with async_transaction_scope(tenant) as session:
                for payload in payloads:
                    await self.append_in_transaction(session, payload)
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.atomic_evaluation_batch_failed",
                extra={"tenant_id": tenant, "evidence_count": len(payloads),
                       "error_type": type(exc).__name__},
            )
            raise OutcomeStoreError(
                "Governed evaluation batch did not commit atomically"
            ) from exc

    @staticmethod
    async def append_in_transaction(session: Any, payload: dict[str, Any]) -> None:
        """Append through the canonical outcome schema in a caller-owned transaction.

        Used only when another authoritative state change must commit or roll
        back alongside its outcome event. This method never starts a second
        transaction, and duplicate deterministic receipt IDs fail closed.
        """
        tenant, source = PostgresOutcomeStore._validated_identity(payload)
        await PostgresOutcomeStore._fence_semantic_custody_append(session, payload)
        result = await session.execute(
            PostgresOutcomeStore._insert_statement(),
            PostgresOutcomeStore._insert_params(
                payload, tenant_id=tenant, source=source,
            ),
        )
        if result.rowcount != 1:
            raise OutcomeStoreError("Outcome event was not appended")

    @staticmethod
    def _validate_correlated_tool_receipt(
        payload: dict[str, Any], *, tenant: str, user_id: str,
        trajectory_id: str, correlation_id: str,
    ) -> None:
        """Reject malformed, contradictory or misattributed persisted evidence."""
        metadata = payload.get("metadata")
        if (
            payload.get("tenant_id") != tenant
            or payload.get("user_id") != user_id
            or payload.get("trajectory_id") != trajectory_id
            or payload.get("correlation_id") != correlation_id
            or payload.get("source") != "runtime.execution"
            or not isinstance(metadata, dict)
            or metadata.get("event_type") != "agent.tool.execution"
            or metadata.get("receipt_version") != "governed-tool.v1"
            or metadata.get("execution_scope") != "tool_runtime_acknowledgment"
            or metadata.get("independently_verified") is not False
            or payload.get("response_completed") is not False
            or type(payload.get("tool_success")) is not bool
            or payload.get("status") != ("success" if payload["tool_success"] else "failure")
        ):
            raise OutcomeStoreError("Invalid correlated tool receipt envelope")

        def valid_text(value: Any) -> bool:
            return (
                isinstance(value, str) and 0 < len(value) <= 256
                and value == value.strip() and all(ch.isprintable() for ch in value)
            )

        for key in ("tool_call_id", "policy_decision_id", "tool_name", "agent_id", "step_id"):
            if not valid_text(metadata.get(key)):
                raise OutcomeStoreError("Invalid correlated tool receipt fields")
        for key in ("tool_version", "error_type"):
            if metadata.get(key) is not None and not valid_text(metadata[key]):
                raise OutcomeStoreError("Invalid correlated tool receipt fields")
        if payload["tool_success"] and metadata.get("error_type") is not None:
            raise OutcomeStoreError("Contradictory correlated tool receipt")
        digest = metadata.get("result_sha256")
        if digest is not None and (
            not isinstance(digest, str) or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
        ):
            raise OutcomeStoreError("Invalid correlated tool receipt digest")
        try:
            call_id = UUID(metadata["tool_call_id"])
            recorded = datetime.fromisoformat(payload["recorded_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise OutcomeStoreError("Invalid correlated tool receipt fields") from exc
        if (
            call_id.version != 4 or str(call_id) != metadata["tool_call_id"]
            or payload.get("request_id") != str(call_id)
            or payload.get("outcome_id") != f"out_tool_{call_id.hex}"
            or recorded.utcoffset() is None
        ):
            raise OutcomeStoreError("Invalid correlated tool receipt identity")

    async def list_governed_tool_receipts_async(
        self,
        *,
        trajectory_id: str,
        tenant_id: str,
        user_id: str,
        limit: int = 50,
        correlation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Tenant/user/run-filtered receipt read, never an unscoped audit listing."""
        tenant = self._require_tenant(tenant_id)
        if not trajectory_id or not user_id:
            raise OutcomeStoreError("Tool receipt scope is required")
        if correlation_id is not None and any(
            not isinstance(value, str) or not value or value != value.strip()
            or len(value) > 256
            for value in (tenant, user_id, trajectory_id, correlation_id)
        ):
            raise OutcomeStoreError("Exact correlated tool receipt scope required")
        bounded = max(1, min(int(limit), 100))
        try:
            async with async_transaction_scope(tenant) as session:
                result = await session.execute(
                    text(
                        """
                        SELECT payload, outcome_id FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                          AND trajectory_id = :trajectory_id
                          AND (CAST(:correlation_id AS text) IS NULL OR correlation_id = :correlation_id)
                          AND source = 'runtime.execution'
                          AND (
                            (payload->'metadata'->>'event_type' = 'agent.tool.execution'
                             AND payload->'metadata'->>'receipt_version' = 'governed-tool.v1')
                            OR (CAST(:correlation_id AS text) IS NOT NULL
                                AND LEFT(outcome_id, 9) = 'out_tool_')
                          )
                        ORDER BY recorded_at DESC, outcome_id DESC
                        LIMIT :limit
                        """
                    ),
                    {
                        "tenant_id": tenant,
                        "user_id": user_id,
                        "trajectory_id": trajectory_id,
                        "correlation_id": correlation_id,
                        "limit": bounded,
                    },
                )
                receipts = []
                seen: set[str] = set()
                for row in result.mappings().all():
                    payload = self._payload_from_row(row["payload"])
                    if correlation_id is not None:
                        self._validate_correlated_tool_receipt(
                            payload, tenant=tenant, user_id=user_id,
                            trajectory_id=trajectory_id, correlation_id=correlation_id,
                        )
                        identifier = payload["outcome_id"]
                        if row["outcome_id"] != identifier or identifier in seen:
                            raise OutcomeStoreError("Invalid correlated tool receipt identity")
                        seen.add(identifier)
                    receipts.append(payload)
                return receipts
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.governed_tool_receipts_read_failed",
                extra={
                    "tenant_id": tenant,
                    "user_id": user_id,
                    "trajectory_id": trajectory_id,
                    "error_type": type(exc).__name__,
                },
            )
            raise OutcomeStoreError("Tool receipts unavailable") from exc

    async def list_specialist_participation_async(
        self,
        *,
        trajectory_id: str,
        correlation_id: str,
        tenant_id: str,
        user_id: str,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Read a bounded validated receipt window, never inferred run status."""
        tenant = self._require_tenant(tenant_id)
        if any(
            not isinstance(value, str) or not value or value != value.strip()
            or len(value) > 256
            for value in (tenant, user_id, trajectory_id, correlation_id)
        ) or tenant.lower() in {"default", "dev-tenant"}:
            raise OutcomeStoreError("Exact specialist participation scope required")
        bounded = max(1, min(int(limit), 100))
        try:
            async with async_transaction_scope(tenant) as session:
                result = await session.execute(
                    text(
                        """
                        SELECT outcome_id, payload FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                          AND trajectory_id = :trajectory_id
                          AND correlation_id = :correlation_id
                          AND source = 'runtime.execution'
                          AND (
                            payload->'metadata'->>'event_type' = 'agent.specialist.participation'
                            OR payload->'metadata'->>'receipt_version' = 'specialist-participation.v1'
                          )
                        ORDER BY recorded_at DESC, outcome_id DESC
                        LIMIT :limit
                        """
                    ),
                    {
                        "tenant_id": tenant,
                        "user_id": user_id,
                        "trajectory_id": trajectory_id,
                        "correlation_id": correlation_id,
                        "limit": bounded + 1,
                    },
                )
                receipts = []
                seen = set()
                for row in result.mappings().all():
                    payload = self._payload_from_row(row["payload"])
                    self._validate_specialist_participation(payload)
                    if (
                        payload["tenant_id"] != tenant
                        or payload["user_id"] != user_id
                        or payload["trajectory_id"] != trajectory_id
                        or payload["correlation_id"] != correlation_id
                        or payload["outcome_id"] != str(row["outcome_id"])
                        or payload["outcome_id"] in seen
                    ):
                        raise OutcomeStoreError("Specialist participation scope mismatch")
                    seen.add(payload["outcome_id"])
                    receipts.append(payload)
                return list(reversed(receipts[:bounded])), len(receipts) > bounded
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.specialist_participation_read_failed",
                extra={
                    "tenant_id": tenant,
                    "user_id": user_id,
                    "trajectory_id": trajectory_id,
                    "correlation_id": correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            raise OutcomeStoreError("Specialist participation evidence unavailable") from exc

    async def list_task_reviews_async(
        self,
        task_id: str,
        *,
        tenant_id: str,
        user_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return only authenticated-owner reviews for a task trajectory."""
        tenant = self._require_tenant(tenant_id)
        if not user_id:
            raise OutcomeStoreError("User identity required for task review history")
        bounded = max(1, min(int(limit), 100))
        try:
            async with async_transaction_scope(tenant) as session:
                result = await session.execute(
                    text(
                        """
                        SELECT payload FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                          AND trajectory_id = :trajectory_id
                          AND source = 'user.feedback'
                          AND payload->>'feedback_type' = 'task_completion_confirmation'
                          AND payload->>'task_id' = :task_id
                        ORDER BY recorded_at DESC, outcome_id DESC
                        LIMIT :limit
                        """
                    ),
                    {
                        "tenant_id": tenant,
                        "user_id": user_id,
                        "trajectory_id": f"task:{task_id}",
                        "task_id": task_id,
                        "limit": bounded,
                    },
                )
                return [
                    self._payload_from_row(row["payload"])
                    for row in result.mappings().all()
                ]
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.task_review_read_failed",
                extra={"tenant_id": tenant, "user_id": user_id, "task_id": task_id},
            )
            raise OutcomeStoreError("Task review history unavailable") from exc

    async def save_outcome_async(self, payload: dict[str, Any]) -> None:
        """Persist through SQLAlchemy's async engine on async runtime paths."""
        tenant_id, source = self._validated_identity(payload)
        if self._is_specialist_participation(payload):
            raise OutcomeStoreError("Specialist participation requires strict append")
        if self._semantic_custody_schema(payload) is not None:
            raise OutcomeStoreError("Semantic custody requires strict append")
        try:
            async with async_transaction_scope(tenant_id) as session:
                await session.execute(
                    self._insert_statement(),
                    self._insert_params(payload, tenant_id=tenant_id, source=source),
                )
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.async_save_failed",
                extra={
                    "outcome_id": payload.get("outcome_id"),
                    "tenant_id": tenant_id,
                    "user_id": payload.get("user_id"),
                    "source": source,
                },
            )
            raise OutcomeStoreError("Outcome persistence failed") from exc

    def get_for_trajectory(
        self,
        trajectory_id: str,
        *,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        tenant = self._require_tenant(tenant_id)
        try:
            with transaction_scope(tenant) as session:
                rows = session.execute(
                    text(
                        """
                        SELECT payload
                        FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND trajectory_id = :trajectory_id
                        ORDER BY recorded_at ASC
                        """
                    ),
                    {"tenant_id": tenant, "trajectory_id": trajectory_id},
                ).mappings().all()
            return [self._payload_from_row(row["payload"]) for row in rows]
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.trajectory_read_failed",
                extra={"tenant_id": tenant, "trajectory_id": trajectory_id},
            )
            raise OutcomeStoreError("Outcome trajectory retrieval failed") from exc

    def list_scoped_outcomes_by_ids(
        self, tenant_id: str, *, user_id: str,
        outcome_ids: list[str], source: str,
    ) -> list[dict[str, Any]]:
        tenant = self._require_tenant(tenant_id)
        if (
            not isinstance(user_id, str) or not user_id.strip()
            or source not in {"runtime.execution", "user.feedback", "intelligence.ml"}
            or not isinstance(outcome_ids, list)
            or not 1 <= len(outcome_ids) <= 1000
            or any(not isinstance(value, str) or not value for value in outcome_ids)
            or len(set(outcome_ids)) != len(outcome_ids)
        ):
            raise OutcomeStoreError("Exact scoped outcome receipt query required")
        try:
            with transaction_scope(tenant) as session:
                rows = session.execute(
                    text(
                        """
                        SELECT payload FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                          AND source = :source
                          AND outcome_id = ANY(CAST(:outcome_ids AS text[]))
                        """
                    ),
                    {
                        "tenant_id": tenant, "user_id": user_id,
                        "source": source, "outcome_ids": outcome_ids,
                    },
                ).mappings().all()
            return [self._payload_from_row(row["payload"]) for row in rows]
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.scoped_receipt_read_failed",
                extra={"tenant_id": tenant, "source": source,
                       "receipt_count": len(outcome_ids),
                       "error_type": type(exc).__name__},
            )
            raise OutcomeStoreError("Scoped outcome receipts unavailable") from exc

    @staticmethod
    def _validate_model_operational_scope(
        tenant_id: str, user_id: str, task_type: str, limit: int,
    ) -> None:
        if (
            any(not isinstance(value, str) or not value.strip()
                or value != value.strip()
                for value in (tenant_id, user_id, task_type))
            or tenant_id == "default"
            or type(limit) is not int or not 1 <= limit <= 1000
        ):
            raise OutcomeStoreError("Exact scoped model operational query required")

    def list_scoped_model_operational_outcomes(
        self, tenant_id: str, *, user_id: str, task_type: str, limit: int,
    ) -> list[dict[str, Any]]:
        self._validate_model_operational_scope(tenant_id, user_id, task_type, limit)
        try:
            with transaction_scope(tenant_id) as session:
                rows = session.execute(
                    text(
                        """
                        SELECT payload FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                          AND source = 'runtime.execution'
                          AND payload->'metadata'->>'task_type' = :task_type
                          AND payload->'metadata'->>'model_attribution'
                              = 'single_provider_model'
                          AND payload->'metadata'->>'event_type'
                              IS DISTINCT FROM 'agent.specialist.participation'
                          AND payload->'metadata'->>'receipt_version'
                              IS DISTINCT FROM 'specialist-participation.v1'
                        ORDER BY recorded_at DESC, outcome_id DESC
                        LIMIT :limit
                        """
                    ),
                    {"tenant_id": tenant_id, "user_id": user_id,
                     "task_type": task_type, "limit": limit},
                ).mappings().all()
            return [self._payload_from_row(row["payload"]) for row in rows]
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.scoped_model_operational_read_failed",
                extra={"tenant_id": tenant_id, "error_type": type(exc).__name__},
            )
            raise OutcomeStoreError("Scoped model operational evidence unavailable") from exc

    def list_scoped_ml_predictor_outcomes(
        self, tenant_id: str, *, user_id: str, limit: int,
    ) -> list[dict[str, Any]]:
        tenant = self._require_tenant(tenant_id)
        if (
            not isinstance(user_id, str) or not user_id.strip()
            or type(limit) is not int or not 1 <= limit <= 1000
        ):
            raise OutcomeStoreError("Exact scoped numeric evidence query required")
        try:
            with transaction_scope(tenant) as session:
                rows = session.execute(
                    text(
                        """
                        SELECT payload FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                          AND source = 'intelligence.ml'
                          AND payload->'metadata'->>'schema_version'
                              = 'ml_predictor_evidence_v1'
                        ORDER BY recorded_at DESC, outcome_id DESC
                        LIMIT :limit
                        """
                    ),
                    {"tenant_id": tenant, "user_id": user_id, "limit": limit},
                ).mappings().all()
            return [self._payload_from_row(row["payload"]) for row in rows]
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.scoped_numeric_ml_read_failed",
                extra={
                    "tenant_id": tenant, "user_id": user_id,
                    "error_type": type(exc).__name__,
                },
            )
            raise OutcomeStoreError("Scoped predictor evidence unavailable") from exc

    def list_for_tenant(
        self,
        tenant_id: str,
        *,
        limit: int = 100,
        user_id: str | None = None,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        tenant = self._require_tenant(tenant_id)
        bounded_limit = max(1, min(int(limit), 1000))
        user = str(user_id or "").strip()
        if source is not None and source not in {
            "runtime.execution", "user.feedback", "intelligence.ml",
        }:
            raise ValueError("Unsupported governed outcome evidence source")
        scoped_source = source or ""
        try:
            with transaction_scope(tenant) as session:
                rows = session.execute(
                    text(
                        """
                        SELECT payload
                        FROM public.outcome_records
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND (:user_id = '' OR user_id = CAST(:user_id AS uuid))
                          AND (:source = '' OR source = :source)
                        ORDER BY recorded_at DESC
                        LIMIT :limit
                        """
                    ),
                    {"tenant_id": tenant, "user_id": user,
                     "source": scoped_source, "limit": bounded_limit},
                ).mappings().all()
            return [self._payload_from_row(row["payload"]) for row in rows]
        except OutcomeStoreError:
            raise
        except Exception as exc:
            logger.exception(
                "outcome.store.tenant_read_failed",
                extra={"tenant_id": tenant, "user_id": user or None},
            )
            raise OutcomeStoreError("Outcome tenant retrieval failed") from exc


_outcome_store: OutcomeStore | None = None


def get_outcome_store() -> OutcomeStore:
    """Return the canonical durable runtime outcome evidence store."""
    global _outcome_store
    if _outcome_store is None:
        _outcome_store = PostgresOutcomeStore()
    return _outcome_store


def set_outcome_store(store: OutcomeStore | None) -> None:
    """Install an explicit store for tests/application composition."""
    global _outcome_store
    _outcome_store = store


__all__ = [
    "InMemoryOutcomeStore",
    "OutcomeStore",
    "OutcomeStoreError",
    "PostgresOutcomeStore",
    "get_outcome_store",
    "set_outcome_store",
]
