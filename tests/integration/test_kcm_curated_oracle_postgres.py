"""KCM-02B3C2A: actual scoped reviewer admission against isolated PostgreSQL.

No mock transactions, fake persistence, hidden database fallback or shared
production database. Run only with the explicit disposable dedicated DB.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import asyncpg
import pytest
from sqlalchemy import text

from ai_karen_engine.auth.rbac_middleware import Permission
from ai_karen_engine.core.intelligence.ml.contracts import (
    MLModelManifest, ModelStatus, Prediction, PredictionTask,
)
from ai_karen_engine.core.intelligence.ml.durable_outcomes import (
    GovernedMLLearningEvidence,
)
from ai_karen_engine.core.intelligence.ml.evaluation.contracts import BenchmarkConfig
from ai_karen_engine.core.intelligence.ml.evaluation.corpus import (
    CanonicalEvaluationCorpus,
)
from ai_karen_engine.core.intelligence.ml.evaluation.evidence import (
    EvaluationEvidenceStore,
)
from ai_karen_engine.core.intelligence.ml.evaluation.reviewed_oracle_evidence import (
    GovernedCuratedOracleReviewEvidence,
)
from ai_karen_engine.core.intelligence.ml.evaluation.runner import BenchmarkRunner
from ai_karen_engine.core.intelligence.ml.online_learning import MLOutcomeRecord
from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry
from ai_karen_engine.core.runtime.outcome.contracts import (
    SEMANTIC_CUSTODY_PROPOSAL_SCHEMA, semantic_custody_proposal_id,
    SEMANTIC_CUSTODY_REVIEW_SCHEMA, semantic_custody_review_id,
    SEMANTIC_EVALUATION_RESERVATION_SCHEMA, semantic_evaluation_reservation_id,
    semantic_custody_payload_sha256,
)
from ai_karen_engine.core.runtime.outcome.store import (
    OutcomeStoreError, PostgresOutcomeStore,
)
from ai_karen_engine.platform.security.principal import AuthenticatedPrincipal
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.core.intelligence.ml.evaluation.semantic_custody import recover_semantic_reservation

_ROOT = Path(__file__).resolve().parents[2]
_MIGRATIONS = (
    "20261003010000_20_runtime_outcome_evidence.sql",
    "20261019020000_37_intelligence_ml_outcome_evidence.sql",
)


def _disposable_database() -> str:
    raw = os.environ.get("KAREN_TEST_ORACLE_DATABASE_URL", "")
    parsed = urlparse(raw)
    if not raw:
        pytest.skip("Dedicated disposable KCM reviewer PostgreSQL DB not configured")
    if (
        parsed.scheme != "postgresql"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.path != "/karen_kcm_oracle_test"
        or parsed.username != "postgres"
        or os.environ.get("DATABASE_URL") != raw
    ):
        pytest.fail("Refuse KCM reviewer proof outside exact disposable PostgreSQL DB")
    return raw


async def _prepare(raw: asyncpg.Connection) -> None:
    assert await raw.fetchval("SELECT current_database()") == "karen_kcm_oracle_test"
    await raw.execute(
        """
        CREATE TABLE public.tenants (id uuid PRIMARY KEY);
        CREATE TABLE public.auth_users (
            user_id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES public.tenants(id)
        );
        """
    )
    for file in _MIGRATIONS:
        await raw.execute(
            (_ROOT / "supabase" / "migrations" / file).read_text(encoding="utf-8")
        )
    enforced = await raw.fetchrow(
        """
        SELECT relrowsecurity, relforcerowsecurity
        FROM pg_class WHERE oid = 'public.outcome_records'::regclass
        """
    )
    assert enforced is not None
    assert enforced["relrowsecurity"] and enforced["relforcerowsecurity"]
    assert await raw.fetchval(
        """SELECT COUNT(*) FROM pg_policies
           WHERE schemaname='public' AND tablename='outcome_records'
             AND policyname='outcome_records_tenant_scope'"""
    ) == 1
    await raw.execute(
        """
        CREATE ROLE karen_kcm_oracle_ci_reader NOLOGIN;
        GRANT USAGE ON SCHEMA public TO karen_kcm_oracle_ci_reader;
        GRANT SELECT, INSERT ON public.outcome_records
            TO karen_kcm_oracle_ci_reader;
        """
    )


async def _canonical_evidence(
    root: Path, *, tenant_id: str, subject_user_id: str,
    store: PostgresOutcomeStore,
) -> tuple[MLModelManifest, str]:
    """Execute the actual canonical runner and append exact numeric case evidence."""
    model_artifact = root / "candidate-model.bin"
    model_artifact.write_bytes(b"exact-oracle-test-artifact")
    task = PredictionTask.INTENT
    model_id = (
        "tenant-" + hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:16]
        + "-curated-oracle-proof"
    )
    manifest = MLModelManifest(
        model_id=model_id,
        purpose=task.value,
        architecture="trained",
        artifact_path=str(model_artifact),
        artifact_hash=hashlib.sha256(model_artifact.read_bytes()).hexdigest(),
        model_version="v3",
        feature_version="features-2",
        status=ModelStatus.CANDIDATE.value,
    )
    registry = MLModelRegistry(registry_dir=str(root))
    registry.register(manifest)
    canonical_case = CanonicalEvaluationCorpus.get_cases(task=task)[0]

    class ExactCandidatePredictor:
        def predict(self, features):
            assert features.text == canonical_case.input_text
            return Prediction(
                task=task, label=canonical_case.expected_label,
                model_id=manifest.model_id,
                model_version=manifest.model_version,
                feature_version=manifest.feature_version,
                probability=0.95,
                confidence=0.95,
                fallback_used=False,
            )

    benchmark = await BenchmarkRunner().run(
        ExactCandidatePredictor(),
        BenchmarkConfig(
            model_id=manifest.model_id,
            model_version=manifest.model_version,
            task=task,
            dataset_version=CanonicalEvaluationCorpus.DATASET_VERSION,
            case_ids=[canonical_case.case_id],
        ),
    )
    assert benchmark.sample_count == 1
    assert benchmark.outcomes[0].correct is True
    receipt = EvaluationEvidenceStore(root)._record(manifest, benchmark)
    verdict = benchmark.outcomes[0]
    case_hash = hashlib.sha256(verdict.case_id.encode("utf-8")).hexdigest()[:24]
    numeric_record = MLOutcomeRecord(
        outcome_id="kcm_pg_numeric_" + receipt,
        task=task, model_id=manifest.model_id,
        model_version=manifest.model_version,
        feature_version=manifest.feature_version,
        predicted_label="", expected_label="",
        correct=verdict.correct, raw_probability=0.95,
        calibrated_probability=0.95, confidence=0.95,
        latency_ms=verdict.latency_ms, fallback_used=False,
        calibration_error=0.05,
    )
    result = await GovernedMLLearningEvidence(
        tenant_id=tenant_id, user_id=subject_user_id, store=store,
    ).record_verified_batch([
        (numeric_record, "heldout_evaluation", f"benchmark:{receipt}:{case_hash}")
    ])
    assert result["stored"] is True
    assert result["stored_count"] == 1
    return manifest, receipt


@pytest.mark.asyncio
async def test_real_postgres_exact_oracle_reviewer_receipt_rls_and_replay(tmp_path):
    dsn = _disposable_database()
    raw = await asyncpg.connect(dsn)
    tenant_a, tenant_b = (str(uuid.uuid4()) for _ in range(2))
    subject_a, reviewer_a, subject_b = (str(uuid.uuid4()) for _ in range(3))
    try:
        await _prepare(raw)
        for tenant in (tenant_a, tenant_b):
            await raw.execute(
                "INSERT INTO public.tenants(id) VALUES ($1)", uuid.UUID(tenant)
            )
        for user, tenant in (
            (subject_a, tenant_a), (reviewer_a, tenant_a), (subject_b, tenant_b)
        ):
            await raw.execute(
                "INSERT INTO public.auth_users(user_id, tenant_id) VALUES ($1,$2)",
                uuid.UUID(user), uuid.UUID(tenant),
            )
        store = PostgresOutcomeStore()
        manifest, receipt = await _canonical_evidence(
            tmp_path, tenant_id=tenant_a, subject_user_id=subject_a, store=store,
        )
        subject = AuthenticatedPrincipal(user_id=subject_a, tenant_id=tenant_a)
        reviewer = AuthenticatedPrincipal(
            user_id=reviewer_a, tenant_id=tenant_a,
            session_id="separately-authenticated-reviewer",
            permissions=[Permission.BENCHMARK_ORACLE_REVIEW.value],
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        adapter = GovernedCuratedOracleReviewEvidence(
            tenant_id=tenant_a, subject_user_id=subject_a,
            registry_dir=tmp_path, store=store, maximum_cases=1,
        )
        recorded = await adapter.record_review(
            subject=subject, reviewer=reviewer,
            model_id=manifest.model_id, receipt_id=receipt,
        )
        assert recorded.exact_cohort_reviewer_acknowledged is True
        assert recorded.independent_ground_truth_verified is False
        assert recorded.training_authorized is False
        assert recorded.execution_authorized is False
        assert await adapter.inspect_review(
            subject=subject, model_id=manifest.model_id, receipt_id=receipt,
        ) == recorded

        numeric = await asyncio.to_thread(
            store.list_scoped_ml_predictor_outcomes,
            tenant_a, user_id=subject_a, limit=1,
        )
        assert len(numeric) == 1
        assert numeric[0]["metadata"]["schema_version"] == "ml_predictor_evidence_v1"
        assert await raw.fetchval(
            """SELECT count(*) FROM public.outcome_records
               WHERE tenant_id=$1 AND user_id=$2 AND source='intelligence.ml'""",
            uuid.UUID(tenant_a), uuid.UUID(subject_a),
        ) == 3
        reviewer_row = await raw.fetchrow(
            """SELECT outcome_id, payload FROM public.outcome_records
               WHERE tenant_id=$1 AND user_id=$2
               AND payload->'metadata'->>'schema_version'
                   = 'kcm_curated_oracle_reviewer_observation_v1'
               AND payload->'metadata'->>'review_phase' = 'confirmed'""",
            uuid.UUID(tenant_a), uuid.UUID(subject_a),
        )
        assert reviewer_row is not None
        review_id = reviewer_row["outcome_id"]
        assert (
            CanonicalEvaluationCorpus.get_cases(
                task=PredictionTask.INTENT,
            )[0].input_text not in str(reviewer_row["payload"])
        )

        with pytest.raises(OutcomeStoreError):
            await adapter.record_review(
                subject=subject, reviewer=reviewer,
                model_id=manifest.model_id, receipt_id=receipt,
            )
        assert await asyncio.to_thread(
            store.list_scoped_outcomes_by_ids,
            tenant_b, user_id=subject_b, source="intelligence.ml",
            outcome_ids=[review_id],
        ) == []
        with pytest.raises(PermissionError):
            await adapter.inspect_review(
                subject=AuthenticatedPrincipal(
                    tenant_id=tenant_b, user_id=subject_b,
                ),
                model_id=manifest.model_id, receipt_id=receipt,
            )

        # Prove actual tenant FORCE RLS using a non-superuser principal.
        async with raw.transaction():
            await raw.execute("SET LOCAL ROLE karen_kcm_oracle_ci_reader")
            await raw.execute(
                "SELECT set_config('app.current_tenant_id',$1,true)", tenant_b
            )
            assert await raw.fetchval(
                "SELECT COUNT(*) FROM public.outcome_records WHERE outcome_id=$1",
                review_id,
            ) == 0
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with raw.transaction():
                    await raw.execute(
                        """
                        INSERT INTO public.outcome_records
                          (outcome_id,tenant_id,user_id,source,payload)
                        VALUES ($1,$2,$3,'intelligence.ml','{}'::jsonb)
                        """,
                        "kcm-oracle-forbidden", uuid.UUID(tenant_a),
                        uuid.UUID(subject_a),
                    )
            await raw.execute(
                "SELECT set_config('app.current_tenant_id',$1,true)", tenant_a
            )
            assert await raw.fetchval(
                "SELECT COUNT(*) FROM public.outcome_records WHERE outcome_id=$1",
                review_id,
            ) == 1

        # Altered exact-snapshot digest fails consumption despite the real row.
        await raw.execute(
            """
            UPDATE public.outcome_records
            SET payload=jsonb_set(
                payload,'{metadata,exact_snapshot_sha256}',to_jsonb($2::text)
            ) WHERE outcome_id=$1
            """,
            review_id, "0" * 64,
        )
        assert await adapter.inspect_review(
            subject=subject, model_id=manifest.model_id, receipt_id=receipt,
        ) is None
        assert len(await asyncio.to_thread(
            store.list_scoped_ml_predictor_outcomes,
            tenant_a, user_id=subject_a, limit=1,
        )) == 1
        # The issuer's separate, append-only withdrawal must immediately
        # invalidate the previously confirmed reviewer claim without
        # deleting the numeric benchmark evidence or touching another tenant.
        await raw.execute(
            """
            UPDATE public.outcome_records
            SET payload=jsonb_set(
                payload,'{metadata,exact_snapshot_sha256}',to_jsonb($2::text)
            ) WHERE outcome_id=$1
            """,
            review_id, adapter._snapshot(
                model_id=manifest.model_id, receipt_id=receipt,
            ).snapshot_sha256,
        )
        assert await adapter.inspect_review(
            subject=subject, model_id=manifest.model_id, receipt_id=receipt,
        ) is not None
        withdrawal_id = await adapter.withdraw_review(
            subject=subject, reviewer=reviewer,
            model_id=manifest.model_id, receipt_id=receipt,
        )
        assert withdrawal_id.startswith("kcm_curated_withdrawal_")
        assert await adapter.inspect_review(
            subject=subject, model_id=manifest.model_id, receipt_id=receipt,
        ) is None
        assert await raw.fetchval(
            "SELECT COUNT(*) FROM public.outcome_records "
            "WHERE tenant_id=$1 AND user_id=$2 AND source='intelligence.ml'",
            uuid.UUID(tenant_a), uuid.UUID(subject_a),
        ) == 4
        with pytest.raises(OutcomeStoreError):
            await adapter.withdraw_review(
                subject=subject, reviewer=reviewer,
                model_id=manifest.model_id, receipt_id=receipt,
            )
        assert await asyncio.to_thread(
            store.list_scoped_outcomes_by_ids,
            tenant_b, user_id=subject_b, source="intelligence.ml",
            outcome_ids=[withdrawal_id],
        ) == []
        # Synthetic proposal through real PostgreSQL, not real Storage or
        # independent corpus review evidence.
        now = datetime.now(timezone.utc).isoformat()
        proposal_id = semantic_custody_proposal_id(tenant_a, subject_a, "b" * 64)
        proposal = {
            "outcome_id": proposal_id,
            "tenant_id": tenant_a,
            "user_id": subject_a,
            "source": "intelligence.ml",
            "recorded_at": now,
            "metadata": {
                "schema_version": SEMANTIC_CUSTODY_PROPOSAL_SCHEMA,
                "evaluator_user_id": reviewer_a,
                "plan_sha256": "c" * 64,
                "calibration_freeze_sha256": "d" * 64,
                "development_sha256": "a" * 64,
                "holdout_sha256": "b" * 64,
                "source_snapshot_sha256": "e" * 64,
                "observed_at": now,
            },
        }
        await store.save_unique_outcome_async(proposal)
        assert await asyncio.to_thread(
            store.list_scoped_outcomes_by_ids,
            tenant_a, user_id=subject_a, source="intelligence.ml",
            outcome_ids=[proposal_id],
        ) == [proposal]
        with pytest.raises(OutcomeStoreError):
            await store.save_unique_outcome_async(proposal)
        with pytest.raises(OutcomeStoreError):
            await store.save_unique_outcome_async({
                **proposal, "metadata": {
                    **proposal["metadata"], "reviewer_confirmed": True,
                },
            })
        for tenant, user in ((tenant_a, reviewer_a), (tenant_b, subject_b)):
            assert await asyncio.to_thread(
                store.list_scoped_outcomes_by_ids,
                tenant, user_id=user, source="intelligence.ml",
                outcome_ids=[proposal_id],
            ) == []
        async with raw.transaction():
            await raw.execute("SET LOCAL ROLE karen_kcm_oracle_ci_reader")
            await raw.execute(
                "SELECT set_config('app.current_tenant_id',$1,true)", tenant_b,
            )
            assert await raw.fetchval(
                "SELECT COUNT(*) FROM public.outcome_records WHERE outcome_id=$1",
                proposal_id,
            ) == 0
            await raw.execute(
                "SELECT set_config('app.current_tenant_id',$1,true)", tenant_a,
            )
            assert await raw.fetchval(
                "SELECT COUNT(*) FROM public.outcome_records WHERE outcome_id=$1",
                proposal_id,
            ) == 1
        numeric = await asyncio.to_thread(
            store.list_scoped_ml_predictor_outcomes,
            tenant_a, user_id=subject_a, limit=1,
        )
        assert len(numeric) == 1
        assert numeric[0]["metadata"]["schema_version"] == "ml_predictor_evidence_v1"
        # Three distinct real database identities, synthetic acknowledgment
        # metadata only. Authenticated human review and live Storage remain
        # separate acceptance requirements.
        semantic_reviewer = str(uuid.uuid4())
        await raw.execute(
            "INSERT INTO public.auth_users(user_id, tenant_id) VALUES ($1,$2)",
            uuid.UUID(semantic_reviewer), uuid.UUID(tenant_a),
        )
        from ai_karen_engine.core.intelligence.ml.evaluation.contracts import diagnostic_sha256

        confirmation_id = semantic_custody_review_id(proposal_id, "confirmed")
        semantic_withdrawal_id = semantic_custody_review_id(proposal_id, "withdrawn")
        confirmation = {
            "outcome_id": confirmation_id,
            "tenant_id": tenant_a,
            "user_id": subject_a,
            "source": "intelligence.ml",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "metadata": {
                "schema_version": SEMANTIC_CUSTODY_REVIEW_SCHEMA,
                "phase": "confirmed",
                "proposal_outcome_id": proposal_id,
                "proposal_sha256": diagnostic_sha256(proposal),
                "reviewer_user_id": semantic_reviewer,
                "evaluator_user_id": reviewer_a,
                "holdout_sha256": "b" * 64,
                "confirmation_outcome_id": confirmation_id,
            },
        }
        await store.save_unique_outcome_async(confirmation)
        with pytest.raises(OutcomeStoreError):
            await store.save_unique_outcome_async(confirmation)
        for metadata in (
            {**confirmation["metadata"], "reviewer_user_id": reviewer_a},
            {**confirmation["metadata"], "runtime_authorized": True},
            {**confirmation["metadata"], "confirmation_outcome_id": "foreign"},
        ):
            with pytest.raises(OutcomeStoreError):
                await store.save_unique_outcome_async({
                    **confirmation, "metadata": metadata,
                })
        reservation_id = semantic_evaluation_reservation_id(proposal_id)
        reservation = {
            "outcome_id": reservation_id, "tenant_id": tenant_a, "user_id": subject_a,
            "source": "intelligence.ml", "recorded_at": datetime.now(timezone.utc).isoformat(),
            "metadata": {
                "schema_version": SEMANTIC_EVALUATION_RESERVATION_SCHEMA,
                "proposal_outcome_id": proposal_id,
                "proposal_sha256": semantic_custody_payload_sha256(proposal),
                "confirmation_outcome_id": confirmation_id,
                "confirmation_sha256": semantic_custody_payload_sha256(confirmation),
                "holdout_sha256": "b" * 64,
                "plan_sha256": "c" * 64,
                "source_snapshot_sha256": "e" * 64,
                "reviewer_user_id": semantic_reviewer,
                "evaluator_user_id": reviewer_a,
            },
        }
        with pytest.raises(OutcomeStoreError):
            await store.save_outcome_async(reservation)
        with pytest.raises(OutcomeStoreError):
            await store.save_unique_outcome_async({
                **reservation, "metadata": {
                    **reservation["metadata"], "confirmation_sha256": "f" * 64,
                },
            })
        results = await asyncio.gather(
            store.save_unique_outcome_async(reservation),
            store.save_unique_outcome_async(reservation),
            return_exceptions=True,
        )
        assert sum(result is None for result in results) == 1
        assert sum(isinstance(result, OutcomeStoreError) for result in results) == 1
        assert await asyncio.to_thread(
            store.list_scoped_outcomes_by_ids,
            tenant_a, user_id=subject_a, source="intelligence.ml", outcome_ids=[reservation_id],
        ) == [reservation]
        recovery_actor = AuthenticatedPrincipal(
            user_id=subject_a, tenant_id=tenant_a, session_id="custodian-recovery",
        )
        recovered = await recover_semantic_reservation(
            custodian=recovery_actor, holdout_sha256="b" * 64,
            expected_plan_sha256="c" * 64, outcome_store=store,
        )
        assert recovered is not None and recovered.reservation_spent
        assert recovered.reservation_outcome_id == reservation_id
        assert recovered.execution_outcome == "unknown"
        assert not recovered.review_withdrawn
        assert not recovered.retry_authorized
        assert not recovered.runtime_authorized
        assert not recovered.promotion_eligible
        with pytest.raises(OutcomeStoreError, match="commitment"):
            await recover_semantic_reservation(
                custodian=recovery_actor, holdout_sha256="b" * 64,
                expected_plan_sha256="f" * 64, outcome_store=store,
            )
        assert await recover_semantic_reservation(
            custodian=AuthenticatedPrincipal(
                user_id=reviewer_a, tenant_id=tenant_a, session_id="other-owner",
            ), holdout_sha256="b" * 64, expected_plan_sha256="c" * 64,
            outcome_store=store,
        ) is None
        withdrawal = {
            **confirmation,
            "outcome_id": semantic_withdrawal_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "metadata": {**confirmation["metadata"], "phase": "withdrawn"},
        }
        await store.save_unique_outcome_async(withdrawal)
        with pytest.raises(OutcomeStoreError):
            await store.save_unique_outcome_async(withdrawal)
        with pytest.raises(OutcomeStoreError, match="withdrawn"):
            await store.save_unique_outcome_async(reservation)
        ids = [proposal_id, confirmation_id, semantic_withdrawal_id, reservation_id]
        persisted = await asyncio.to_thread(
            store.list_scoped_outcomes_by_ids,
            tenant_a, user_id=subject_a, source="intelligence.ml", outcome_ids=ids,
        )
        assert {row["outcome_id"]: row for row in persisted} == {
            row["outcome_id"]: row for row in (proposal, confirmation, withdrawal, reservation)
        }
        for tenant, user in ((tenant_a, reviewer_a), (tenant_b, subject_b)):
            assert await asyncio.to_thread(
                store.list_scoped_outcomes_by_ids,
                tenant, user_id=user, source="intelligence.ml", outcome_ids=ids,
            ) == []
        async with raw.transaction():
            await raw.execute("SET LOCAL ROLE karen_kcm_oracle_ci_reader")
            await raw.execute(
                "SELECT set_config('app.current_tenant_id',$1,true)", tenant_b,
            )
            assert await raw.fetchval(
                "SELECT COUNT(*) FROM public.outcome_records WHERE outcome_id=ANY($1::text[])",
                ids,
            ) == 0
        numeric = await asyncio.to_thread(
            store.list_scoped_ml_predictor_outcomes,
            tenant_a, user_id=subject_a, limit=1,
        )
        assert len(numeric) == 1
        assert numeric[0]["metadata"]["schema_version"] == "ml_predictor_evidence_v1"
        recovered = await recover_semantic_reservation(
            custodian=recovery_actor, holdout_sha256="b" * 64,
            expected_plan_sha256="c" * 64, outcome_store=store,
        )
        assert recovered is not None and recovered.review_withdrawn
        assert recovered.execution_outcome == "unknown"
        assert not recovered.retry_authorized

        # Prove both orderings with real concurrent transactions. Do not
        # infer blocking from a sleep: observe the wait edge in PostgreSQL.
        for withdrawal_first, holdout_digest in ((True, "1" * 64), (False, "2" * 64)):
            pid = semantic_custody_proposal_id(tenant_a, subject_a, holdout_digest)
            cid = semantic_custody_review_id(pid, "confirmed")
            wid = semantic_custody_review_id(pid, "withdrawn")
            rid = semantic_evaluation_reservation_id(pid)
            ordered_proposal = {
                **proposal, "outcome_id": pid,
                "metadata": {**proposal["metadata"], "holdout_sha256": holdout_digest},
            }
            await store.save_unique_outcome_async(ordered_proposal)
            ordered_confirmation = {
                **confirmation, "outcome_id": cid,
                "metadata": {
                    **confirmation["metadata"], "proposal_outcome_id": pid,
                    "confirmation_outcome_id": cid, "holdout_sha256": holdout_digest,
                    "proposal_sha256": semantic_custody_payload_sha256(ordered_proposal),
                },
            }
            await store.save_unique_outcome_async(ordered_confirmation)
            # Both event clocks are generated before lock acquisition.
            # Commit order, not caller timestamps, decides the winner.
            ordered_withdrawal = {
                **ordered_confirmation, "outcome_id": wid,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "metadata": {**ordered_confirmation["metadata"], "phase": "withdrawn"},
            }
            ordered_reservation = {
                **reservation, "outcome_id": rid,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "metadata": {
                    **reservation["metadata"], "proposal_outcome_id": pid,
                    "confirmation_outcome_id": cid, "holdout_sha256": holdout_digest,
                    "proposal_sha256": semantic_custody_payload_sha256(ordered_proposal),
                    "confirmation_sha256": semantic_custody_payload_sha256(ordered_confirmation),
                },
            }
            winner, contender = (
                (ordered_withdrawal, ordered_reservation) if withdrawal_first
                else (ordered_reservation, ordered_withdrawal)
            )
            contender_pids = asyncio.Queue(maxsize=1)

            async def append_contender():
                async with async_transaction_scope(tenant_a) as session:
                    backend = (await session.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                    await contender_pids.put(backend)
                    await store.append_in_transaction(session, contender)

            task = None
            try:
                async with async_transaction_scope(tenant_a) as session:
                    holder = (await session.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                    await store.append_in_transaction(session, winner)
                    task = asyncio.create_task(append_contender())
                    contender_pid = await asyncio.wait_for(contender_pids.get(), timeout=10)
                    async with asyncio.timeout(10):
                        while holder not in await raw.fetchval(
                            "SELECT pg_blocking_pids($1)", contender_pid,
                        ):
                            assert not task.done(), "Contender bypassed proposal row lock"
                            await asyncio.sleep(0.02)
                    assert not task.done()
                if withdrawal_first:
                    with pytest.raises(OutcomeStoreError, match="withdrawn"):
                        await asyncio.wait_for(task, timeout=10)
                else:
                    await asyncio.wait_for(task, timeout=10)
            finally:
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            observed = await asyncio.to_thread(
                store.list_scoped_outcomes_by_ids,
                tenant_a, user_id=subject_a, source="intelligence.ml",
                outcome_ids=[pid, cid, wid, rid],
            )
            assert {row["outcome_id"] for row in observed} == (
                {pid, cid, wid} if withdrawal_first else {pid, cid, wid, rid}
            )
            recovered = await recover_semantic_reservation(
                custodian=recovery_actor, holdout_sha256=holdout_digest,
                expected_plan_sha256="c" * 64, outcome_store=store,
            )
            if withdrawal_first:
                assert recovered is None
            else:
                assert recovered is not None and recovered.review_withdrawn
                assert recovered.execution_outcome == "unknown"
                assert not recovered.retry_authorized
    finally:
        await raw.close()

