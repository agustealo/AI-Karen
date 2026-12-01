"""Owner-scoped semantic corpus source observation.

Uses the existing ArtifactStore bounded verified-text path. This is an
internal custodian-only preflight, not an upload API, holdout executor,
independent reviewer, durable approval or general cross-owner artifact read.
Host callers must provide principals from the trusted authentication boundary.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import fields
from datetime import datetime, timezone
from uuid import UUID

from ai_karen_engine.core.intelligence.ml.contracts import PredictionTask
from ai_karen_engine.core.intelligence.ml.evaluation.contracts import (
    EvaluationCase,
    SemanticCalibrationFreeze,
    SemanticCorpusArtifactRef,
    SemanticCustodyProposal,
    SemanticCustodyReviewObservation,
    SemanticEvaluationReservation,
    SemanticReservationRecovery,
    diagnostic_sha256,
    SemanticCustodyObservation,
    SemanticQualificationPlan,
)
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
    CanonicalEvaluationCorpus,
    validate_known_semantic_development,
    validate_semantic_holdout_structure,
)
from ai_karen_engine.core.runtime.outcome.contracts import (
    SEMANTIC_CUSTODY_PROPOSAL_SCHEMA,
    SEMANTIC_CUSTODY_REVIEW_SCHEMA,
    semantic_custody_review_id,
    SEMANTIC_EVALUATION_RESERVATION_SCHEMA,
    semantic_evaluation_reservation_id,
    semantic_custody_payload_sha256,
    semantic_custody_proposal_id,
)
from ai_karen_engine.core.runtime.outcome.store import (
    OutcomeStore, OutcomeStoreError, PostgresOutcomeStore, get_outcome_store,
)
from ai_karen_engine.platform.security.principal import AuthenticatedPrincipal
from ai_karen_engine.services.database.repositories.artifact_store import (
    ArtifactStore,
    VerifiedArtifactText,
)

_MAX_SHARDS_PER_COHORT = 32
_MAX_SHARD_BYTES = 65536  # existing bounded text read contract
_MAX_CASES = 1000
_CASE_FIELDS = frozenset(item.name for item in fields(EvaluationCase))


def _uuid(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value and UUID(value).int != 0
    except (TypeError, ValueError):
        return False


def _authority(principal: AuthenticatedPrincipal) -> tuple:
    if (
        not isinstance(principal, AuthenticatedPrincipal)
        or not _uuid(principal.tenant_id)
        or not _uuid(principal.user_id)
        or not isinstance(principal.session_id, str)
        or not principal.session_id.strip()
        or principal.is_expired()
    ):
        raise PermissionError("Current authenticated corpus actor required")
    return (
        principal.tenant_id, principal.user_id, principal.session_id,
        tuple(principal.roles), tuple(principal.permissions),
        principal.issued_at, principal.expires_at, principal.auth_method,
    )


def _refs(refs: tuple[SemanticCorpusArtifactRef, ...]) -> None:
    if (
        not isinstance(refs, tuple)
        or not 1 <= len(refs) <= _MAX_SHARDS_PER_COHORT
        or any(
            not isinstance(ref, SemanticCorpusArtifactRef)
            or not _uuid(ref.artifact_id)
            or not isinstance(ref.sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", ref.sha256) is None
            for ref in refs
        )
    ):
        raise ValueError("Invalid semantic corpus artifact references")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate corpus JSON key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("Nonfinite corpus JSON constant")


def _parse_shard(body: str, partition: str) -> list[EvaluationCase]:
    """Strict versioned inert JSON envelope; no dynamic code or instructions."""
    try:
        value = json.loads(
            body, object_pairs_hook=_unique_json_object,
            parse_constant=_reject_constant,
        )
        if (
            not isinstance(value, dict)
            or set(value) != {"schema_version", "partition", "cases"}
            or value["schema_version"] != "semantic_corpus_shard_v1"
            or value["partition"] != partition
            or not isinstance(value["cases"], list)
            or not 1 <= len(value["cases"]) <= _MAX_CASES
        ):
            raise ValueError("Invalid semantic corpus shard envelope")
        result: list[EvaluationCase] = []
        for row in value["cases"]:
            if (
                not isinstance(row, dict)
                or set(row) != _CASE_FIELDS
                or row["task"] != PredictionTask.CAPABILITY.value
                or any(not isinstance(row[key], str) for key in (
                    "case_id", "input_text", "expected_label", "difficulty",
                    "source", "dataset_version", "evaluation_group_id",
                ))
                or not isinstance(row["tags"], list)
                or any(not isinstance(tag, str) for tag in row["tags"])
                or not isinstance(row["features"], dict)
                or not isinstance(row["expected_value"], list)
            ):
                raise ValueError("Invalid semantic corpus case")
            result.append(EvaluationCase(**{**row, "task": PredictionTask.CAPABILITY}))
        return result
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        # Never include private source text in exception messages.
        raise ValueError("Invalid semantic corpus shard") from None


async def inspect_semantic_corpus_custody(
    *,
    store: ArtifactStore,
    custodian: AuthenticatedPrincipal,
    evaluator: AuthenticatedPrincipal,
    plan: SemanticQualificationPlan,
    expected_plan_sha256: str,
    development_artifacts: tuple[SemanticCorpusArtifactRef, ...],
    holdout_artifacts: tuple[SemanticCorpusArtifactRef, ...],
) -> SemanticCustodyObservation:
    """Observe exact owner-controlled corpus bytes without returning the cases.

    The custodian must own every active artifact and differ from the current
    evaluator. Ownership does NOT establish authorship or lack of prior
    exposure. This non-atomic observation must be refreshed before any future
    durable preregistration/claim. No execution or reviewer grant is issued.
    """
    custodian_identity, evaluator_identity = _authority(custodian), _authority(evaluator)
    tenant, owner = custodian_identity[:2]
    if evaluator_identity[0] != tenant or evaluator_identity[1] == owner:
        raise PermissionError("Semantic corpus actors must be distinct and same tenant")
    if (
        not isinstance(plan, SemanticQualificationPlan)
        or plan.sha256() != expected_plan_sha256
    ):
        raise ValueError("Semantic custody plan commitment mismatch")
    _refs(development_artifacts)
    _refs(holdout_artifacts)
    all_refs = development_artifacts + holdout_artifacts
    if len({ref.artifact_id for ref in all_refs}) != len(all_refs):
        raise ValueError("Semantic corpus artifact replay or overlap")

    def require_unchanged_authority() -> None:
        if _authority(custodian) != custodian_identity or _authority(evaluator) != evaluator_identity:
            raise PermissionError("Semantic corpus actor authority changed")

    async def read_partition(
        refs: tuple[SemanticCorpusArtifactRef, ...], partition: str,
    ) -> list[EvaluationCase]:
        cases: list[EvaluationCase] = []
        for ref in refs:
            require_unchanged_authority()
            # The evaluator's identity is NEVER used to read custodian data.
            observed = await store.read_owner_active_text_bounded(
                ref.artifact_id, tenant, owner,
                max_bytes=_MAX_SHARD_BYTES, expected_sha256=ref.sha256,
            )
            require_unchanged_authority()
            artifact = observed.data if observed.success is True else None
            if (
                not isinstance(artifact, VerifiedArtifactText)
                or (artifact.artifact_id, artifact.tenant_id, artifact.user_id)
                != (ref.artifact_id, tenant, owner)
                or artifact.sha256 != ref.sha256
                or artifact.mime_type != "text/plain"
                or not isinstance(artifact.text, str)
            ):
                raise ValueError("Semantic corpus artifact unavailable")
            try:
                raw = artifact.text.encode("utf-8", errors="strict")
            except UnicodeError:
                raise ValueError("Semantic corpus artifact unavailable") from None
            if (
                not 1 <= len(raw) <= _MAX_SHARD_BYTES
                or hashlib.sha256(raw).hexdigest() != ref.sha256
            ):
                raise ValueError("Semantic corpus artifact digest mismatch")
            cases.extend(_parse_shard(artifact.text, partition))
            if len(cases) > _MAX_CASES:
                raise ValueError("Semantic corpus cohort exceeds limit")
        return cases

    development = await read_partition(development_artifacts, "development")
    holdout = await read_partition(holdout_artifacts, "holdout")
    integrity = validate_semantic_holdout_structure(
        development, holdout,
        expected_development_sha256=plan.development_sha256,
        expected_holdout_sha256=plan.holdout_sha256,
    )
    validate_known_semantic_development(CanonicalEvaluationCorpus(), development)
    require_unchanged_authority()
    if plan.sha256() != expected_plan_sha256:
        raise ValueError("Semantic custody plan commitment changed")
    return SemanticCustodyObservation(
        tenant_id=tenant, custodian_user_id=owner,
        evaluator_user_id=evaluator_identity[1], plan_sha256=expected_plan_sha256,
        development_artifacts=development_artifacts, holdout_artifacts=holdout_artifacts,
        corpus_integrity=integrity, observed_at=datetime.now(timezone.utc).isoformat(),
    )


async def register_semantic_custody_proposal(
    *,
    store: ArtifactStore,
    custodian: AuthenticatedPrincipal,
    evaluator: AuthenticatedPrincipal,
    plan: SemanticQualificationPlan,
    frozen: SemanticCalibrationFreeze,
    expected_plan_sha256: str,
    development_artifacts: tuple[SemanticCorpusArtifactRef, ...],
    holdout_artifacts: tuple[SemanticCorpusArtifactRef, ...],
    outcome_store: OutcomeStore | None = None,
) -> SemanticCustodyProposal:
    """Append a non-authorizing proposal from freshly resolved corpus bytes.

    Never consume a caller-supplied observation as evidence. The host must
    authenticate both actors; this is not an external endpoint. The strict
    append is the historical recording point, not a source lock or approval.
    A lost response or expired actor after commit cannot erase the proposal.
    """
    custodian_identity, evaluator_identity = _authority(custodian), _authority(evaluator)
    if (
        not isinstance(plan, SemanticQualificationPlan)
        or not isinstance(frozen, SemanticCalibrationFreeze)
        or plan.sha256() != expected_plan_sha256
        or frozen.sha256() != plan.calibration_freeze_sha256
    ):
        raise ValueError("Semantic custody calibration or plan commitment mismatch")
    try:
        frozen_at = datetime.fromisoformat(frozen.frozen_at)
        plan_at = datetime.fromisoformat(plan.frozen_at)
        if (
            frozen_at.utcoffset() is None or plan_at.utcoffset() is None
            or not frozen_at <= plan_at <= datetime.now(timezone.utc)
        ):
            raise ValueError("chronology")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid semantic custody plan chronology") from exc

    observation = await inspect_semantic_corpus_custody(
        store=store, custodian=custodian, evaluator=evaluator, plan=plan,
        expected_plan_sha256=expected_plan_sha256,
        development_artifacts=development_artifacts, holdout_artifacts=holdout_artifacts,
    )
    if (
        _authority(custodian) != custodian_identity
        or _authority(evaluator) != evaluator_identity
    ):
        raise PermissionError("Semantic custody proposal actor authority changed")
    if (
        plan.sha256() != expected_plan_sha256
        or frozen.sha256() != plan.calibration_freeze_sha256
    ):
        raise ValueError("Semantic custody proposal commitment changed")

    identifier = semantic_custody_proposal_id(
        observation.tenant_id, observation.custodian_user_id,
        observation.corpus_integrity.holdout_sha256,
    )
    recorded_at = datetime.now(timezone.utc).isoformat()
    metadata = {
        "schema_version": SEMANTIC_CUSTODY_PROPOSAL_SCHEMA,
        "evaluator_user_id": observation.evaluator_user_id,
        "plan_sha256": expected_plan_sha256,
        "calibration_freeze_sha256": plan.calibration_freeze_sha256,
        "development_sha256": observation.corpus_integrity.development_sha256,
        "holdout_sha256": observation.corpus_integrity.holdout_sha256,
        "source_snapshot_sha256": observation.source_sha256(),
        "observed_at": observation.observed_at,
    }
    payload = {
        "outcome_id": identifier,
        "tenant_id": observation.tenant_id,
        "user_id": observation.custodian_user_id,
        "source": "intelligence.ml",
        "recorded_at": recorded_at,
        "metadata": metadata,
    }
    ledger = outcome_store if outcome_store is not None else get_outcome_store()
    PostgresOutcomeStore._validated_identity(payload)
    await ledger.save_unique_outcome_async(payload)
    rows = await asyncio.to_thread(
        ledger.list_scoped_outcomes_by_ids,
        observation.tenant_id, user_id=observation.custodian_user_id,
        source="intelligence.ml", outcome_ids=[identifier],
    )
    # Do not return any favorable evidence after scope or identity changes.
    if (
        _authority(custodian) != custodian_identity
        or _authority(evaluator) != evaluator_identity
    ):
        raise PermissionError("Semantic custody proposal actor authority changed")
    if (
        plan.sha256() != expected_plan_sha256
        or frozen.sha256() != metadata["calibration_freeze_sha256"]
    ):
        raise ValueError("Semantic custody proposal commitment changed after append")
    if not isinstance(rows, list) or len(rows) != 1 or rows[0] != payload:
        raise OutcomeStoreError("Semantic custody proposal read-back mismatch")
    PostgresOutcomeStore._validated_identity(rows[0])
    return SemanticCustodyProposal(
        outcome_id=identifier,
        tenant_id=observation.tenant_id,
        custodian_user_id=observation.custodian_user_id,
        evaluator_user_id=observation.evaluator_user_id,
        plan_sha256=expected_plan_sha256,
        calibration_freeze_sha256=plan.calibration_freeze_sha256,
        development_sha256=observation.corpus_integrity.development_sha256,
        holdout_sha256=observation.corpus_integrity.holdout_sha256,
        source_snapshot_sha256=observation.source_sha256(),
        recorded_at=recorded_at,
    )


class GovernedSemanticCustodyReview:
    """Review exact preregistration sources using existing benchmark RBAC.

    Internal adapter only. The host MUST resolve all three principals through
    trusted auth, not deserialize identities from a request. A confirmation
    acknowledges an exact proposal and live source observation, not authorship,
    independent oracle truth, execution admission, or statistical qualification.
    """

    def __init__(
        self, *, artifact_store: ArtifactStore, outcome_store: OutcomeStore | None = None,
    ) -> None:
        self._artifacts = artifact_store
        self._ledger = outcome_store if outcome_store is not None else get_outcome_store()

    @staticmethod
    def _actors(custodian, evaluator, reviewer) -> tuple:
        from ai_karen_engine.auth.rbac_middleware import Permission

        identities = tuple(_authority(actor) for actor in (custodian, evaluator, reviewer))
        if (
            len({identity[0] for identity in identities}) != 1
            or len({identity[1] for identity in identities}) != 3
            or not reviewer.has_permission(Permission.BENCHMARK_ORACLE_REVIEW.value)
        ):
            raise PermissionError("Semantic benchmark reviewer authority denied")
        return identities

    async def _read(self, tenant: str, owner: str, ids: list[str]) -> dict:
        return await _read_scoped_semantic_rows(self._ledger, tenant, owner, ids)

    @staticmethod
    def _proposal(row, *, evaluator_id: str, plan_sha256: str, holdout_sha256: str):
        if row is None:
            raise OutcomeStoreError("Semantic custody proposal unavailable")
        metadata = row["metadata"]
        if (
            metadata.get("schema_version") != SEMANTIC_CUSTODY_PROPOSAL_SCHEMA
            or metadata.get("evaluator_user_id") != evaluator_id
            or metadata.get("plan_sha256") != plan_sha256
            or metadata.get("holdout_sha256") != holdout_sha256
        ):
            raise OutcomeStoreError("Semantic custody proposal commitment mismatch")
        return metadata

    @staticmethod
    def _review_payload(proposal: dict, reviewer_id: str, phase: str) -> dict:
        proposal_id = proposal["outcome_id"]
        return {
            "outcome_id": semantic_custody_review_id(proposal_id, phase),
            "tenant_id": proposal["tenant_id"],
            "user_id": proposal["user_id"],
            "source": "intelligence.ml",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "metadata": {
                "schema_version": SEMANTIC_CUSTODY_REVIEW_SCHEMA,
                "phase": phase,
                "proposal_outcome_id": proposal_id,
                "proposal_sha256": diagnostic_sha256(proposal),
                "reviewer_user_id": reviewer_id,
                "evaluator_user_id": proposal["metadata"]["evaluator_user_id"],
                "holdout_sha256": proposal["metadata"]["holdout_sha256"],
                "confirmation_outcome_id": semantic_custody_review_id(proposal_id, "confirmed"),
            },
        }

    @staticmethod
    def _confirmation_matches(proposal: dict, confirmation: dict, reviewer_id: str) -> bool:
        expected = GovernedSemanticCustodyReview._review_payload(proposal, reviewer_id, "confirmed")
        return (
            confirmation["metadata"] == expected["metadata"]
            and confirmation["outcome_id"] == expected["outcome_id"]
            and datetime.fromisoformat(confirmation["recorded_at"])
            >= datetime.fromisoformat(proposal["recorded_at"])
        )

    async def _observe(
        self, *, custodian: AuthenticatedPrincipal, evaluator: AuthenticatedPrincipal,
        reviewer: AuthenticatedPrincipal, plan: SemanticQualificationPlan,
        frozen: SemanticCalibrationFreeze, expected_plan_sha256: str,
        development_artifacts: tuple[SemanticCorpusArtifactRef, ...],
        holdout_artifacts: tuple[SemanticCorpusArtifactRef, ...],
        confirm: bool,
    ) -> SemanticCustodyReviewObservation | None:
        identities = self._actors(custodian, evaluator, reviewer)
        tenant, owner = identities[0][:2]
        evaluator_id, reviewer_id = identities[1][1], identities[2][1]

        def fence() -> None:
            if self._actors(custodian, evaluator, reviewer) != identities:
                raise PermissionError("Semantic review actor authority changed")
            if (
                not isinstance(plan, SemanticQualificationPlan)
                or not isinstance(frozen, SemanticCalibrationFreeze)
                or plan.sha256() != expected_plan_sha256
                or frozen.sha256() != plan.calibration_freeze_sha256
            ):
                raise ValueError("Semantic review commitment changed")

        fence()
        proposal_id = semantic_custody_proposal_id(tenant, owner, plan.holdout_sha256)
        confirmation_id = semantic_custody_review_id(proposal_id, "confirmed")
        withdrawal_id = semantic_custody_review_id(proposal_id, "withdrawn")
        ids = [proposal_id, confirmation_id, withdrawal_id]
        rows = await self._read(tenant, owner, ids)
        fence()
        if withdrawal_id in rows:
            return None
        if proposal_id not in rows:
            return None
        proposal = rows[proposal_id]
        metadata = self._proposal(
            proposal, evaluator_id=evaluator_id, plan_sha256=expected_plan_sha256,
            holdout_sha256=plan.holdout_sha256,
        )
        if not confirm and confirmation_id not in rows:
            return None
        if confirm and confirmation_id in rows:
            raise OutcomeStoreError("Semantic custody proposal already confirmed")
        if (
            metadata["calibration_freeze_sha256"] != frozen.sha256()
            or metadata["development_sha256"] != plan.development_sha256
        ):
            raise OutcomeStoreError("Semantic review calibration or development mismatch")

        observed = await inspect_semantic_corpus_custody(
            store=self._artifacts, custodian=custodian, evaluator=evaluator, plan=plan,
            expected_plan_sha256=expected_plan_sha256,
            development_artifacts=development_artifacts, holdout_artifacts=holdout_artifacts,
        )
        fence()
        if observed.source_sha256() != metadata["source_snapshot_sha256"]:
            raise OutcomeStoreError("Semantic custody source snapshot changed")
        latest = await self._read(tenant, owner, ids)
        fence()
        if latest != rows:
            raise OutcomeStoreError("Semantic review ledger changed")
        if confirm:
            event = self._review_payload(proposal, reviewer_id, "confirmed")
            PostgresOutcomeStore._validated_identity(event)
            await self._ledger.save_unique_outcome_async(event)
            fence()
            latest = await self._read(tenant, owner, ids)
            fence()
            if latest != {**rows, confirmation_id: event}:
                raise OutcomeStoreError("Semantic review confirmation read-back mismatch")
        confirmation = latest.get(confirmation_id)
        if confirmation is None or not self._confirmation_matches(proposal, confirmation, reviewer_id):
            return None
        return SemanticCustodyReviewObservation(
            proposal_outcome_id=proposal_id, confirmation_outcome_id=confirmation_id,
            tenant_id=tenant, custodian_user_id=owner, evaluator_user_id=evaluator_id,
            reviewer_user_id=reviewer_id, proposal_sha256=diagnostic_sha256(proposal),
            reviewed_at=confirmation["recorded_at"],
        )

    async def confirm_review(self, **kwargs) -> SemanticCustodyReviewObservation:
        observed = await self._observe(confirm=True, **kwargs)
        if observed is None:
            raise OutcomeStoreError("Semantic custody proposal is not confirmable")
        return observed

    async def inspect_review(self, **kwargs) -> SemanticCustodyReviewObservation | None:
        """Fresh source and revocation observation, never an execution fence."""
        return await self._observe(confirm=False, **kwargs)

    async def withdraw_review(
        self, *, custodian: AuthenticatedPrincipal, evaluator: AuthenticatedPrincipal,
        reviewer: AuthenticatedPrincipal, holdout_sha256: str, expected_plan_sha256: str,
    ) -> str:
        """Original authorized reviewer may restrict evidence even if source vanished."""
        identities = self._actors(custodian, evaluator, reviewer)
        tenant, owner = identities[0][:2]
        evaluator_id, reviewer_id = identities[1][1], identities[2][1]
        if any(
            not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in (holdout_sha256, expected_plan_sha256)
        ):
            raise ValueError("Invalid semantic withdrawal commitment")
        proposal_id = semantic_custody_proposal_id(tenant, owner, holdout_sha256)
        confirmation_id = semantic_custody_review_id(proposal_id, "confirmed")
        withdrawal_id = semantic_custody_review_id(proposal_id, "withdrawn")
        ids = [proposal_id, confirmation_id, withdrawal_id]
        rows = await self._read(tenant, owner, ids)
        if self._actors(custodian, evaluator, reviewer) != identities:
            raise PermissionError("Semantic review actor authority changed")
        proposal = rows.get(proposal_id)
        self._proposal(
            proposal, evaluator_id=evaluator_id, plan_sha256=expected_plan_sha256,
            holdout_sha256=holdout_sha256,
        )
        confirmation = rows.get(confirmation_id)
        if confirmation is None or not self._confirmation_matches(proposal, confirmation, reviewer_id):
            raise PermissionError("Only the original authorized reviewer may withdraw")
        if withdrawal_id in rows:
            raise OutcomeStoreError("Semantic review already withdrawn")
        event = self._review_payload(proposal, reviewer_id, "withdrawn")
        PostgresOutcomeStore._validated_identity(event)
        await self._ledger.save_unique_outcome_async(event)
        latest = await self._read(tenant, owner, ids)
        if latest != {**rows, withdrawal_id: event}:
            raise OutcomeStoreError("Semantic review withdrawal read-back mismatch")
        # A restrictive event remains committed even if a session expires.
        return withdrawal_id


    async def reserve_evaluation(
        self, *, custodian: AuthenticatedPrincipal, evaluator: AuthenticatedPrincipal,
        reviewer: AuthenticatedPrincipal, plan: SemanticQualificationPlan,
        frozen: SemanticCalibrationFreeze, expected_plan_sha256: str,
        development_artifacts: tuple[SemanticCorpusArtifactRef, ...],
        holdout_artifacts: tuple[SemanticCorpusArtifactRef, ...],
    ) -> SemanticEvaluationReservation:
        """Spend one ledger reservation after fresh acknowledgment inspection.

        Only the PostgreSQL store can enforce the transaction fence. This
        method deliberately does NOT expose cases, invoke an encoder or
        authorize inference. A lost response cannot unspend the reservation.
        """
        if not isinstance(self._ledger, PostgresOutcomeStore):
            raise OutcomeStoreError("Semantic reservation requires canonical PostgreSQL store")
        identities = self._actors(custodian, evaluator, reviewer)
        tenant, owner = identities[0][:2]

        def fence() -> None:
            if self._actors(custodian, evaluator, reviewer) != identities:
                raise PermissionError("Semantic reservation actor authority changed")
            if plan.sha256() != expected_plan_sha256 or frozen.sha256() != plan.calibration_freeze_sha256:
                raise ValueError("Semantic reservation commitment changed")

        reviewed = await self.inspect_review(
            custodian=custodian, evaluator=evaluator, reviewer=reviewer, plan=plan,
            frozen=frozen, expected_plan_sha256=expected_plan_sha256,
            development_artifacts=development_artifacts, holdout_artifacts=holdout_artifacts,
        )
        fence()
        if reviewed is None:
            raise OutcomeStoreError("Current semantic review acknowledgment required")
        proposal_id = reviewed.proposal_outcome_id
        confirmation_id = reviewed.confirmation_outcome_id
        withdrawal_id = semantic_custody_review_id(proposal_id, "withdrawn")
        reservation_id = semantic_evaluation_reservation_id(proposal_id)
        ids = [proposal_id, confirmation_id, withdrawal_id, reservation_id]
        rows = await self._read(tenant, owner, ids)
        fence()
        if set(rows) != {proposal_id, confirmation_id}:
            raise OutcomeStoreError("Semantic reservation unavailable or already spent")
        proposal, confirmation = rows[proposal_id], rows[confirmation_id]
        if (
            semantic_custody_payload_sha256(proposal) != reviewed.proposal_sha256
            or confirmation["recorded_at"] != reviewed.reviewed_at
            or not self._confirmation_matches(proposal, confirmation, identities[2][1])
        ):
            raise OutcomeStoreError("Semantic reservation review changed")
        recorded = datetime.now(timezone.utc).isoformat()
        payload = {
            "outcome_id": reservation_id, "tenant_id": tenant, "user_id": owner,
            "source": "intelligence.ml", "recorded_at": recorded,
            "metadata": {
                "schema_version": SEMANTIC_EVALUATION_RESERVATION_SCHEMA,
                "proposal_outcome_id": proposal_id,
                "proposal_sha256": reviewed.proposal_sha256,
                "confirmation_outcome_id": confirmation_id,
                "confirmation_sha256": semantic_custody_payload_sha256(confirmation),
                "holdout_sha256": plan.holdout_sha256,
                "plan_sha256": expected_plan_sha256,
                "source_snapshot_sha256": proposal["metadata"]["source_snapshot_sha256"],
                "reviewer_user_id": identities[2][1],
                "evaluator_user_id": identities[1][1],
            },
        }
        await self._ledger.save_unique_outcome_async(payload)
        fence()
        latest = await self._read(tenant, owner, ids)
        fence()
        if latest != {**rows, reservation_id: payload}:
            raise OutcomeStoreError("Semantic reservation read-back changed or withdrawn")
        return SemanticEvaluationReservation(
            reservation_id, proposal_id, confirmation_id, expected_plan_sha256, recorded,
        )


async def _read_scoped_semantic_rows(ledger: OutcomeStore, tenant: str, owner: str, ids: list[str]) -> dict:
    rows = await asyncio.to_thread(
        ledger.list_scoped_outcomes_by_ids,
        tenant, user_id=owner, source="intelligence.ml", outcome_ids=ids,
    )
    if not isinstance(rows, list):
        raise OutcomeStoreError("Semantic review receipts unavailable")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict):
            raise OutcomeStoreError("Malformed semantic review receipt")
        identifier = row.get("outcome_id")
        if (
            identifier not in ids or identifier in indexed
            or row.get("tenant_id") != tenant or row.get("user_id") != owner
            or row.get("source") != "intelligence.ml"
        ):
            raise OutcomeStoreError("Semantic review receipt scope mismatch")
        PostgresOutcomeStore._validated_identity(row)
        indexed[identifier] = row
    return indexed



async def recover_semantic_reservation(
    *, custodian: AuthenticatedPrincipal, holdout_sha256: str,
    expected_plan_sha256: str, outcome_store: OutcomeStore | None = None,
) -> SemanticReservationRecovery | None:
    """Recover an exact historical spent-slot observation after uncertain I/O.

    Requires the authenticated owner, not current corpus access, evaluator
    presence or reviewer permission. The exact scoped read is a single ledger
    snapshot, not a live authorization or revocation fence. Missing evidence
    never permits retry. No inferred success, failure or cancellation.
    """
    identity = _authority(custodian)
    tenant, owner = identity[:2]
    if any(
        not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
        for value in (holdout_sha256, expected_plan_sha256)
    ):
        raise ValueError("Invalid semantic recovery commitment")
    ledger = outcome_store if outcome_store is not None else get_outcome_store()
    if not isinstance(ledger, PostgresOutcomeStore):
        raise OutcomeStoreError("Semantic reservation recovery requires canonical PostgreSQL store")
    proposal_id = semantic_custody_proposal_id(tenant, owner, holdout_sha256)
    confirmation_id = semantic_custody_review_id(proposal_id, "confirmed")
    withdrawal_id = semantic_custody_review_id(proposal_id, "withdrawn")
    reservation_id = semantic_evaluation_reservation_id(proposal_id)
    rows = await _read_scoped_semantic_rows(
        ledger, tenant, owner, [proposal_id, confirmation_id, withdrawal_id, reservation_id],
    )
    if _authority(custodian) != identity:
        raise PermissionError("Semantic recovery actor authority changed")
    reservation = rows.get(reservation_id)
    if reservation is None:
        return None
    proposal, confirmation = rows.get(proposal_id), rows.get(confirmation_id)
    if proposal is None or confirmation is None:
        raise OutcomeStoreError("Semantic recovery lineage incomplete")
    meta = reservation["metadata"]
    if (
        meta.get("schema_version") != SEMANTIC_EVALUATION_RESERVATION_SCHEMA
        or proposal["metadata"].get("schema_version") != SEMANTIC_CUSTODY_PROPOSAL_SCHEMA
        or confirmation["metadata"].get("schema_version") != SEMANTIC_CUSTODY_REVIEW_SCHEMA
        or meta["plan_sha256"] != expected_plan_sha256
        or meta["holdout_sha256"] != holdout_sha256
        or proposal["metadata"]["plan_sha256"] != expected_plan_sha256
        or proposal["metadata"]["holdout_sha256"] != holdout_sha256
        or proposal["metadata"]["evaluator_user_id"] != meta["evaluator_user_id"]
        or proposal["metadata"]["source_snapshot_sha256"] != meta["source_snapshot_sha256"]
        or meta["proposal_sha256"] != semantic_custody_payload_sha256(proposal)
        or meta["confirmation_sha256"] != semantic_custody_payload_sha256(confirmation)
        or not GovernedSemanticCustodyReview._confirmation_matches(
            proposal, confirmation, meta["reviewer_user_id"],
        )
        or datetime.fromisoformat(reservation["recorded_at"])
            < datetime.fromisoformat(confirmation["recorded_at"])
    ):
        raise OutcomeStoreError("Semantic recovery commitment mismatch")
    withdrawal = rows.get(withdrawal_id)
    if withdrawal is not None:
        expected = GovernedSemanticCustodyReview._review_payload(
            proposal, meta["reviewer_user_id"], "withdrawn",
        )
        if (
            withdrawal["metadata"] != expected["metadata"]
            or datetime.fromisoformat(withdrawal["recorded_at"])
                < datetime.fromisoformat(confirmation["recorded_at"])
        ):
            raise OutcomeStoreError("Semantic recovery withdrawal lineage mismatch")
    return SemanticReservationRecovery(
        reservation_outcome_id=reservation_id, proposal_outcome_id=proposal_id,
        plan_sha256=expected_plan_sha256, recorded_at=reservation["recorded_at"],
        review_withdrawn=withdrawal is not None,
    )
