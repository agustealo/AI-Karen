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
