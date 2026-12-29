"""MI-08: real PostgreSQL proves atomic task ownership and stale-result fencing."""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.platform.memory.postgres.ledger_models import Base
from ai_karen_engine.persistence.repositories.automation_repository import (
    SqlAutomationRepository, TaskExecutionRequestConflict,
)
from ai_karen_engine.core.runtime.outcome.store import PostgresOutcomeStore
from ai_karen_engine.core.runtime.outcome.recorder import OutcomeRecorder


pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        os.getenv("KAREN_TEST_POSTGRES_MEMORY") != "1",
        reason="Requires isolated CI PostgreSQL with migrated memory tables",
    ),
]


async def _fixture_authorize_claim(session):
    """Isolated repository CAS proof; does not certify account authorization."""
    assert session.in_transaction()


async def test_sql_atomic_claim_recovery_and_old_owner_fencing():
    import asyncpg

    database_url = os.environ["DATABASE_URL"]
    connection = await asyncpg.connect(database_url)
    tenant, foreign_tenant, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    task_id = f"test-mi08-{uuid.uuid4().hex[:16]}"
    receipt_role = f"karen_ci_execution_receipt_{uuid.uuid4().hex}"
    receipt_role_created = False
    created_tables = []
    repo = SqlAutomationRepository()
    root = Path(__file__).resolve().parents[2]
    migration = (
        root / "supabase/migrations/"
        "20261016010000_28_automation_task_fenced_claims.sql"
    ).read_text(encoding="utf-8")

    # This job has an isolated PostgreSQL service. Do not modify an existing
    # deployment table or rely on runtime DDL in production code.
    exists = await connection.fetchval(
        "SELECT to_regclass('public.automation_tasks') IS NOT NULL"
    )
    existing_outcomes = await connection.fetchval(
        "SELECT to_regclass('public.outcome_records') IS NOT NULL"
    )
    existing_parents = await connection.fetchval("""
        SELECT to_regclass('public.tenants') IS NOT NULL
            OR to_regclass('public.auth_users') IS NOT NULL
            OR to_regclass('public.automation_task_execution_requests') IS NOT NULL
            OR to_regclass('public.automation_execution_requests') IS NOT NULL
    """)
    if exists or existing_outcomes or existing_parents:
        await connection.close()
        pytest.skip("Refusing destructive test DDL on existing automation schema")
    try:
        await connection.execute("CREATE TABLE public.tenants (id uuid PRIMARY KEY)")
        created_tables.append("tenants")
        await connection.execute("CREATE TABLE public.auth_users (user_id uuid PRIMARY KEY)")
        created_tables.append("auth_users")
        await connection.execute("INSERT INTO public.tenants VALUES ($1), ($2)", tenant, foreign_tenant)
        await connection.execute("INSERT INTO public.auth_users VALUES ($1)", user)
        await connection.execute((root / "supabase/migrations/"
            "20261203010000_81_automation_task_execution_requests.sql").read_text(encoding="utf-8"))
        created_tables.append("automation_task_execution_requests")
        migrated_key, migrated_attempt = uuid.uuid4(), uuid.uuid4()
        await connection.execute("""
            INSERT INTO public.automation_task_execution_requests
            (tenant_id, created_by, idempotency_key, task_id, execution_id)
            VALUES ($1, $2, $3, 'pre-upgrade-task', $4)
        """, tenant, user, migrated_key, migrated_attempt)
        await connection.execute((root / "supabase/migrations/"
            "20261203030000_83_automation_shared_execution_requests.sql").read_text(encoding="utf-8"))
        created_tables[-1] = "automation_execution_requests"
        migrated = await connection.fetchrow("""
            SELECT target_type, target_id, execution_id
            FROM public.automation_execution_requests WHERE idempotency_key=$1
        """, migrated_key)
        assert tuple(migrated) == ("Task", "pre-upgrade-task", migrated_attempt)
        await connection.execute(
            """
            CREATE TABLE public.automation_tasks (
                task_id text PRIMARY KEY,
                tenant_id uuid NOT NULL,
                created_by uuid NOT NULL,
                name text NOT NULL,
                description text NOT NULL,
                primary_agent text NOT NULL,
                primary_agent_instructions text NOT NULL DEFAULT '',
                task_type text NOT NULL,
                sub_agents jsonb NOT NULL DEFAULT '[]'::jsonb,
                status varchar(32) NOT NULL DEFAULT 'Pending',
                last_run_at timestamptz,
                last_error text,
                run_count integer NOT NULL DEFAULT 0,
                runtime_task_id text,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        created_tables.append("automation_tasks")
        await connection.execute(migration)
        # Isolated CI mirror of the pre-existing canonical outcome_records
        # migration. Do not create schema dynamically in application code.
        await connection.execute(
            """
            CREATE TABLE public.outcome_records (
                outcome_id text PRIMARY KEY,
                trajectory_id text,
                decision_observation_id text,
                request_id text,
                correlation_id text,
                message_id text,
                conversation_id text,
                session_id text,
                tenant_id uuid NOT NULL,
                user_id uuid,
                source text NOT NULL,
                recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                payload jsonb NOT NULL,
                CONSTRAINT outcome_records_source_check
                    CHECK (source IN ('runtime.execution', 'user.feedback'))
            )
            """
        )
        created_tables.append("outcome_records")
        await connection.execute(
            """
            ALTER TABLE public.outcome_records ENABLE ROW LEVEL SECURITY;
            ALTER TABLE public.outcome_records FORCE ROW LEVEL SECURITY;
            CREATE POLICY outcome_records_tenant_scope
              ON public.outcome_records FOR ALL
              USING (
                tenant_id = NULLIF(
                  current_setting('app.current_tenant_id', true), ''
                )::uuid
              )
              WITH CHECK (
                tenant_id = NULLIF(
                  current_setting('app.current_tenant_id', true), ''
                )::uuid
              )
            """
        )

        review_migration = (
            root / "supabase/migrations/"
            "20261016020000_29_saved_task_completion_review.sql"
        ).read_text(encoding="utf-8")
        await connection.execute(review_migration)
        verification_migration = (
            root / "supabase/migrations/"
            "20261016030000_30_saved_task_structured_output_verification.sql"
        ).read_text(encoding="utf-8")
        await connection.execute(verification_migration)
        await connection.execute(
            """
            ALTER TABLE public.automation_tasks ENABLE ROW LEVEL SECURITY;
            ALTER TABLE public.automation_tasks FORCE ROW LEVEL SECURITY;
            CREATE POLICY automation_tasks_tenant_scope
              ON public.automation_tasks FOR ALL
              USING (
                tenant_id = NULLIF(
                  current_setting('app.current_tenant_id', true), ''
                )::uuid
              )
              WITH CHECK (
                tenant_id = NULLIF(
                  current_setting('app.current_tenant_id', true), ''
                )::uuid
              )
            """
        )
        await connection.execute(
            """
            INSERT INTO public.automation_tasks (
                task_id, tenant_id, created_by,
                name, description, primary_agent, task_type
            ) VALUES ($1, $2, $3, 'proof', 'one owner', 'assistant', 'proof')
            """,
            task_id, tenant, user,
        )
        async def deny_claim(session):
            assert session.in_transaction()
            raise PermissionError("revoked before claim")

        with pytest.raises(PermissionError, match="revoked before claim"):
            await repo.mark_task_running(
                task_id, str(tenant), claim_token=str(uuid.uuid4()),
                lease_seconds=60, created_by=str(user), authorize_claim=deny_claim,
            )
        untouched = await repo.get_task(task_id, str(tenant), created_by=str(user))
        assert untouched["status"] == "Pending"
        assert untouched["runCount"] == 0
        assert await connection.fetchval(
            "SELECT count(*) FROM public.outcome_records"
        ) == 0

        lease_1, lease_2, lease_3 = (str(uuid.uuid4()) for _ in range(3))
        outcomes = await asyncio.gather(
            repo.mark_task_running(
                task_id, str(tenant), claim_token=lease_1, lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
            ),
            repo.mark_task_running(
                task_id, str(tenant), claim_token=lease_2, lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
            ),
        )
        assert sum(result is not None for result in outcomes) == 1
        winner = lease_1 if outcomes[0] is not None else lease_2
        loser = lease_2 if winner == lease_1 else lease_1

        assert await repo.get_task(task_id, str(foreign_tenant)) is None
        assert await repo.get_task(
            task_id, str(tenant), created_by=str(uuid.uuid4()),
        ) is None, "Same tenant does not authorize reading another creator's task"
        assert await repo.mark_task_running(
            task_id, str(tenant), claim_token=str(uuid.uuid4()),
            lease_seconds=60, created_by=str(uuid.uuid4()), authorize_claim=_fixture_authorize_claim,
        ) is None, "A same-tenant nonowner must not steal execution"
        assert await repo.renew_task_claim(
            task_id, str(tenant), claim_token=loser, lease_seconds=60,
        ) is False
        assert await repo.complete_task(
            task_id, str(tenant),
            claim_token=loser, status="ReviewRequired", last_error=None,
        ) is None
        assert await repo.renew_task_claim(
            task_id, str(tenant), claim_token=winner, lease_seconds=60,
        )

        # Lease expiry permits recovery. Old worker stays fenced, including
        # after the recovered worker has produced its real runtime result.
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET claim_expires_at = now() - interval '1 second'
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                    """
                ),
                {"task_id": task_id, "tenant_id": str(tenant)},
            )
        assert await repo.renew_task_claim(
            task_id, str(tenant), claim_token=winner, lease_seconds=60,
        ) is False
        recovered = await repo.mark_task_running(
            task_id, str(tenant), claim_token=lease_3, lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
        )
        assert recovered is not None
        assert recovered["runCount"] == 2
        assert await repo.complete_task(
            task_id, str(tenant),
            claim_token=winner, status="ReviewRequired", last_error=None,
        ) is None
        terminal = await repo.complete_task(
            task_id, str(tenant),
            claim_token=lease_3, status="ReviewRequired", last_error=None,
            runtime_task_id="correlation-verified",
            result_receipt={
                "answer_text": "Full reviewer-readable result",
                "answer_truncated": False,
                "artifact_count": 0,
                "attachment_count": 0,
                "source_refs_truncated": False,
                "source_count": 0,
                "sources": [],
            },
        )
        assert terminal is not None
        assert terminal["status"] == "ReviewRequired"
        assert terminal["executionId"] == lease_3
        assert await repo.mark_task_running(
            task_id, str(tenant), claim_token=str(uuid.uuid4()),
            lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
        ) is None, "A pending review cannot be overwritten by a new run"
        assert await repo.review_task(
            task_id, str(tenant), user_id=str(uuid.uuid4()),
            execution_id=lease_3, decision="approve", note="wrong reviewer",
        ) is None
        # Persisted SQL, not only a Python/UI check, refuses incomplete output.
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET result_receipt = jsonb_set(
                        result_receipt, '{artifact_count}', '1'::jsonb
                    )
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                    """
                ),
                {"task_id": task_id, "tenant_id": str(tenant)},
            )
        assert await repo.review_task(
            task_id, str(tenant), user_id=str(user), execution_id=lease_3,
            decision="approve", note="Cannot review hidden artifact",
        ) is None

        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await session.execute(
                text(
                    """
                    UPDATE public.automation_tasks
                    SET result_receipt = jsonb_set(
                        result_receipt, '{artifact_count}', '0'::jsonb
                    )
                    WHERE task_id = :task_id
                      AND tenant_id = CAST(:tenant_id AS uuid)
                    """
                ),
                {"task_id": task_id, "tenant_id": str(tenant)},
            )

        # Force canonical outcome persistence to fail. The review UPDATE
        # must roll back, leaving the same attempt reviewable.
        await connection.execute(
            """
            ALTER TABLE public.outcome_records
            ADD CONSTRAINT forbid_task_feedback
            CHECK (source <> 'user.feedback')
            """
        )
        with pytest.raises(Exception):
            await repo.review_task(
                task_id, str(tenant), user_id=str(user), execution_id=lease_3,
                decision="approve", note="Cannot commit without evidence",
            )
        still_pending = await repo.get_task(
            task_id, str(tenant), created_by=str(user),
        )
        assert still_pending is not None
        assert still_pending["status"] == "ReviewRequired"
        assert still_pending["reviewedAt"] is None
        # Two fenced claims were accepted (initial + recovery), regardless
        # of how many reviews were attempted. No completed review event exists
        # because the deliberately failed append must roll back with UPDATE.
        assert await connection.fetchval(
            """
            SELECT count(*) FROM public.outcome_records
            WHERE source = 'runtime.execution'
              AND payload->'metadata'->>'event_type' = 'automation.task.execution_started'
              AND payload->'metadata'->>'receipt_version' = 'automation-task-attempt.v1'
            """
        ) == 2
        assert await connection.fetchval(
            "SELECT count(*) FROM public.outcome_records WHERE source = 'user.feedback'"
        ) == 0

        # Real PostgreSQL counts only owner-signed task starts inside the
        # selected UTC day. IANA local bounds are covered in definition tests.
        now_utc = datetime.now(timezone.utc)
        day_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        summary = await repo.task_summary(
            str(tenant), created_by=str(user),
            day_start_utc=day_start, day_end_utc=day_end,
        )
        assert summary["tasks_run_today"] == 2
        assert summary["total_definitions"] == 1
        foreign_summary = await repo.task_summary(
            str(tenant), created_by=str(uuid.uuid4()),
            day_start_utc=day_start, day_end_utc=day_end,
        )
        assert foreign_summary["tasks_run_today"] == 0
        assert foreign_summary["total_definitions"] == 0
        await connection.execute(
            "ALTER TABLE public.outcome_records DROP CONSTRAINT forbid_task_feedback"
        )

        reviewed = await repo.review_task(
            task_id, str(tenant), user_id=str(user), execution_id=lease_3,
            decision="approve", note="Verified the recorded result",
        )
        assert reviewed is not None
        assert reviewed["status"] == "Success"
        assert reviewed["reviewedBy"] == str(user)
        store = PostgresOutcomeStore()
        prior = await store.list_task_reviews_async(
            task_id, tenant_id=str(tenant), user_id=str(user),
        )
        assert len(prior) == 1
        assert prior[0]["decision"] == "approve"
        assert prior[0]["execution_id"] == lease_3
        assert prior[0]["result_receipt"]["answer_text"] == "Full reviewer-readable result"
        assert prior[0]["receipt_sha256"]
        assert await store.list_task_reviews_async(
            task_id, tenant_id=str(foreign_tenant), user_id=str(user),
        ) == []
        assert await store.list_task_reviews_async(
            task_id, tenant_id=str(tenant), user_id=str(uuid.uuid4()),
        ) == []
        assert await repo.review_task(
            task_id, str(tenant), user_id=str(user), execution_id=lease_3,
            decision="approve", note="second approval",
        ) is None
        assert terminal["runtimeTaskId"] == "correlation-verified"

        # A reviewed task can run again. The original snapshot remains
        # append-only and readable by the same authenticated creator.
        lease_4 = str(uuid.uuid4())
        repeated = await repo.mark_task_running(
            task_id, str(tenant), claim_token=lease_4,
            lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
        )
        assert repeated is not None
        assert repeated["runCount"] == 3
        rerun = await repo.complete_task(
            task_id, str(tenant), claim_token=lease_4,
            status="ReviewRequired", last_error=None,
            result_receipt={
                "answer_text": "Second output, intentionally rejected",
                "answer_truncated": False,
                "artifact_count": 0,
                "attachment_count": 0,
                "source_refs_truncated": False,
                "source_count": 0,
                "sources": [],
            },
        )
        assert rerun and rerun["status"] == "ReviewRequired"
        rejected = await repo.review_task(
            task_id, str(tenant), user_id=str(user),
            execution_id=lease_4, decision="reject",
            note="Didn't meet original criteria",
        )
        assert rejected and rejected["status"] == "Rejected"
        history = await store.list_task_reviews_async(
            task_id, tenant_id=str(tenant), user_id=str(user),
        )
        assert len(history) == 2
        assert {x["decision"] for x in history} == {"approve", "reject"}
        original = next(x for x in history if x["decision"] == "approve")
        assert original["result_receipt"]["answer_text"] == "Full reviewer-readable result"
        assert next(x for x in history if x["decision"] == "reject")[
            "result_receipt"
        ]["answer_text"] == "Second output, intentionally rejected"
        assert await connection.fetchval(
            "SELECT count(*) FROM public.outcome_records"
        ) == 5  # 3 accepted starts + 2 explicit user reviews
        assert await connection.fetchval(
            """
            SELECT count(*) FROM public.outcome_records
            WHERE source = 'user.feedback'
              AND payload->>'feedback_type' = 'task_completion_confirmation'
            """
        ) == 2

        # A DB-level receipt write failure must roll back the accepted
        # claim and lifetime counter. Existing outcome history remains valid.
        await connection.execute(
            """
            ALTER TABLE public.outcome_records
            ADD CONSTRAINT forbid_new_task_start_receipt
            CHECK (
              COALESCE(
                payload->'metadata'->>'event_type',
                ''
              ) <> 'automation.task.execution_started'
            ) NOT VALID
            """
        )
        before_failed_claim = await repo.get_task(
            task_id, str(tenant), created_by=str(user),
        )
        with pytest.raises(Exception):
            await repo.mark_task_running(
                task_id, str(tenant), claim_token=str(uuid.uuid4()),
                lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
            )
        rolled_back_claim = await repo.get_task(
            task_id, str(tenant), created_by=str(user),
        )
        assert rolled_back_claim["status"] == before_failed_claim["status"] == "Rejected"
        assert rolled_back_claim["runCount"] == before_failed_claim["runCount"] == 3
        assert (await repo.task_summary(
            str(tenant), created_by=str(user),
            day_start_utc=day_start, day_end_utc=day_end,
        ))["tasks_run_today"] == 3
        await connection.execute(
            "ALTER TABLE public.outcome_records DROP CONSTRAINT forbid_new_task_start_receipt"
        )

        # A declared machine conformance policy can never be approved by
        # the user unless the actual runtime-owned checker marked it passed.
        contract = {
            "version": "structured-output.v1",
            "schema": {"type": "object", "required": ["summary"]},
        }
        async with async_transaction_scope(tenant_id=str(tenant)) as session:
            await session.execute(
                text("""
                    UPDATE public.automation_tasks
                    SET verification_contract = CAST(:contract AS jsonb)
                    WHERE task_id = :task_id
                """),
                {"task_id": task_id, "contract": json.dumps(contract)},
            )
        lease_5 = str(uuid.uuid4())
        assert await repo.mark_task_running(
            task_id, str(tenant), claim_token=lease_5,
            lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
        )
        assert await repo.complete_task(
            task_id, str(tenant), claim_token=lease_5,
            status="ReviewRequired", last_error=None,
            result_receipt={
                "answer_text": "A model said success",
                "answer_truncated": False,
                "artifact_count": 0,
                "attachment_count": 0,
                "source_refs_truncated": False,
                "source_count": 0,
                "sources": [],
                "machine_verification": {
                    "status": "failed",
                    "reason": "schema_mismatch",
                },
            },
        )
        assert await repo.review_task(
            task_id, str(tenant), user_id=str(user), execution_id=lease_5,
            decision="approve", note="I approve despite schema violation",
        ) is None
        pending_schema_review = await repo.get_task(
            task_id, str(tenant), created_by=str(user),
        )
        assert pending_schema_review["status"] == "ReviewRequired"
        assert await repo.review_task(
            task_id, str(tenant), user_id=str(user), execution_id=lease_5,
            decision="reject", note="Machine schema not satisfied",
        )

        lease_6 = str(uuid.uuid4())
        assert await repo.mark_task_running(
            task_id, str(tenant), claim_token=lease_6,
            lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
        )
        assert await repo.complete_task(
            task_id, str(tenant), claim_token=lease_6,
            status="ReviewRequired", last_error=None,
            result_receipt={
                "answer_text": "Full structured answer",
                "answer_truncated": False,
                "artifact_count": 0,
                "attachment_count": 0,
                "source_refs_truncated": False,
                "source_count": 0,
                "sources": [],
                "machine_verification": {
                    "status": "passed",
                    "contract_version": "structured-output.v1",
                    "independently_verified": False,
                },
            },
        )
        assert await repo.review_task(
            task_id, str(tenant), user_id=str(user), execution_id=lease_6,
            decision="approve", note="Checked the conforming result",
        )
        assert await connection.fetchval(
            "SELECT count(*) FROM public.outcome_records"
        ) == 9  # 5 accepted starts + 4 explicit user reviews
        assert await connection.fetchval(
            """
            SELECT count(*) FROM public.outcome_records
            WHERE source = 'runtime.execution'
              AND payload->'metadata'->>'event_type' = 'automation.task.execution_started'
            """
        ) == 5
        assert (await repo.task_summary(
            str(tenant), created_by=str(user),
            day_start_utc=day_start, day_end_utc=day_end,
        ))["tasks_run_today"] == 5

        # MI-12: real PostgreSQL stores governed tool-runtime acknowledgments
        # in the same canonical outcome table, owner/run/tenant filtered.
        recorder = OutcomeRecorder(store=PostgresOutcomeStore())
        tool_call_id = str(uuid.uuid4())
        tool_run = f"task:{task_id}:request-{uuid.uuid4().hex}"
        receipt = await recorder.record_governed_tool_outcome_async(
            tool_call_id=tool_call_id,
            trajectory_id=tool_run,
            correlation_id=f"corr-{uuid.uuid4().hex}",
            session_id="test-authenticated-session",
            tenant_id=str(tenant),
            user_id=str(user),
            policy_decision_id="policy-approved",
            tool_name="web_search",
            tool_version="1.0",
            agent_id="researcher",
            step_id="step-2",
            success=True,
            result_sha256="a" * 64,
        )
        assert receipt["source"] == "runtime.execution"
        # ON CONFLICT DO NOTHING must not masquerade as a durable append.
        from ai_karen_engine.core.runtime.outcome.store import OutcomeStoreError
        with pytest.raises(OutcomeStoreError, match="not appended"):
            await recorder.record_governed_tool_outcome_async(
                tool_call_id=tool_call_id,
                trajectory_id=tool_run,
                correlation_id="retry-correlation",
                session_id="test-authenticated-session",
                tenant_id=str(tenant),
                user_id=str(user),
                policy_decision_id="policy-approved",
                tool_name="web_search",
                tool_version="1.0",
                agent_id="researcher",
                step_id="step-2",
                success=True,
            )
        store = PostgresOutcomeStore()
        recorded_tools = await store.list_governed_tool_receipts_async(
            trajectory_id=tool_run, tenant_id=str(tenant), user_id=str(user),
        )
        assert len(recorded_tools) == 1
        assert recorded_tools[0]["outcome_id"] == receipt["outcome_id"]
        assert recorded_tools[0]["metadata"]["policy_decision_id"] == "policy-approved"
        assert recorded_tools[0]["metadata"]["independently_verified"] is False
        assert await store.list_governed_tool_receipts_async(
            trajectory_id=tool_run, tenant_id=str(foreign_tenant), user_id=str(user),
        ) == []
        assert await store.list_governed_tool_receipts_async(
            trajectory_id=tool_run, tenant_id=str(tenant), user_id=str(uuid.uuid4()),
        ) == []
        assert await store.list_governed_tool_receipts_async(
            trajectory_id="other-run", tenant_id=str(tenant), user_id=str(user),
        ) == []

        # A legacy Running record with no ownership is NOT silently stolen.
        await connection.execute(
            """
            UPDATE public.automation_tasks
            SET status='Running', claim_token=NULL, claim_expires_at=NULL
            WHERE task_id=$1
            """,
            task_id,
        )
        assert await repo.mark_task_running(
            task_id, str(tenant), claim_token=str(uuid.uuid4()),
            lease_seconds=60, created_by=str(user), authorize_claim=_fixture_authorize_claim,
        ) is None
        # A manual submission is consumed atomically with its first accepted
        # claim. Terminal failure, newer attempts and deletion do not reopen it.
        manual_task = f"test-manual-{uuid.uuid4().hex}"
        other_task = f"test-manual-{uuid.uuid4().hex}"
        for target in (manual_task, other_task):
            await connection.execute("""
                INSERT INTO public.automation_tasks (
                    task_id, tenant_id, created_by, name, description, primary_agent, task_type
                ) VALUES ($1, $2, $3, 'manual proof', 'one request', 'assistant', 'proof')
            """, target, tenant, user)

        key = uuid.uuid4()
        async def claim_manual(target, request_key, token):
            return await repo.mark_task_running(
                target, str(tenant), claim_token=token, lease_seconds=60,
                created_by=str(user), authorize_claim=_fixture_authorize_claim,
                idempotency_key=request_key,
                # This earlier receipt proof deliberately isolates target CAS.
                authorize_source=_fixture_authorize_claim if request_key.version == 5 else None,
            )

        tokens = [str(uuid.uuid4()), str(uuid.uuid4())]
        concurrent = await asyncio.gather(
            *(claim_manual(manual_task, key, token) for token in tokens),
            return_exceptions=True,
        )
        assert sum(isinstance(item, dict) for item in concurrent) == 1
        assert sum(isinstance(item, TaskExecutionRequestConflict) for item in concurrent) == 1
        winner = tokens[0] if isinstance(concurrent[0], dict) else tokens[1]
        assert await repo.complete_task(
            manual_task, str(tenant), claim_token=winner, status="Failed", last_error="proof",
        )
        for target in (manual_task, other_task):
            with pytest.raises(TaskExecutionRequestConflict) as replay:
                await claim_manual(target, key, str(uuid.uuid4()))
            assert replay.value.execution_id == (winner if target == manual_task else None)
        assert (await repo.get_task(manual_task, str(tenant), created_by=str(user)))["runCount"] == 1
        assert (await repo.get_task(other_task, str(tenant), created_by=str(user)))["runCount"] == 0

        fresh_key, fresh_token = uuid.uuid4(), str(uuid.uuid4())
        await connection.execute("""
            ALTER TABLE public.outcome_records ADD CONSTRAINT forbid_manual_start
            CHECK (COALESCE(payload->'metadata'->>'event_type', '') <> 'automation.task.execution_started')
            NOT VALID
        """)
        with pytest.raises(Exception):
            await claim_manual(manual_task, fresh_key, fresh_token)
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_execution_requests WHERE idempotency_key=$1",
            fresh_key,
        ) == 0
        assert (await repo.get_task(manual_task, str(tenant), created_by=str(user)))["runCount"] == 1
        await connection.execute("ALTER TABLE public.outcome_records DROP CONSTRAINT forbid_manual_start")
        assert await claim_manual(manual_task, fresh_key, fresh_token)
        assert await repo.complete_task(
            manual_task, str(tenant), claim_token=fresh_token, status="Failed", last_error="proof",
        )
        assert await repo.delete_task(manual_task, str(tenant), created_by=str(user))
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_execution_requests WHERE target_id=$1",
            manual_task,
        ) == 2
        # Even a recreated task ID cannot inherit a previously consumed request.
        await connection.execute("""
            INSERT INTO public.automation_tasks (
                task_id, tenant_id, created_by, name, description, primary_agent, task_type
            ) VALUES ($1, $2, $3, 'new definition', 'different', 'assistant', 'proof')
        """, manual_task, tenant, user)
        with pytest.raises(TaskExecutionRequestConflict):
            await claim_manual(manual_task, key, str(uuid.uuid4()))
        assert (await repo.get_task(manual_task, str(tenant), created_by=str(user)))["runCount"] == 0
        # Scheduled identities use the same durable receipt, not a second
        # scheduler execution registry. A later occurrence may be admitted.
        from ai_karen_engine.services.automation.execution import scheduled_occurrence_key
        due = datetime.now(timezone.utc)
        scheduled_key = scheduled_occurrence_key(
            tenant_id=str(tenant), owner_id=str(user), source_id="cron-proof", due_at=due,
        )
        scheduled_token = str(uuid.uuid4())
        assert await claim_manual(other_task, scheduled_key, scheduled_token)

        async def task_terminal(*, attempt=scheduled_token, target=other_task):
            async with async_transaction_scope(str(tenant), user_id=str(user)) as session:
                return await repo.read_scheduled_terminal_status(
                    session, tenant_id=str(tenant), created_by=str(user),
                    occurrence_key=scheduled_key, target_type="Task",
                    target_id=target, execution_id=attempt,
                )

        assert await task_terminal() is None
        assert await repo.complete_task(
            other_task, str(tenant), claim_token=scheduled_token,
            status="Failed", last_error="proof",
            result_receipt={"execution_request_id": f"automation:{scheduled_key}"},
        )
        assert await task_terminal() == "Failed"
        assert await task_terminal(attempt=str(uuid.uuid4())) is None
        assert await task_terminal(target=manual_task) is None
        with pytest.raises(TaskExecutionRequestConflict):
            await claim_manual(other_task, scheduled_key, str(uuid.uuid4()))
        assert (await repo.get_task(other_task, str(tenant), created_by=str(user)))["runCount"] == 1
        next_key = scheduled_occurrence_key(
            tenant_id=str(tenant), owner_id=str(user), source_id="cron-proof",
            due_at=due + timedelta(days=1),
        )
        next_token = str(uuid.uuid4())
        assert await claim_manual(other_task, next_key, next_token)
        assert await task_terminal() is None
        assert await repo.complete_task(
            other_task, str(tenant), claim_token=next_token, status="Failed", last_error="proof",
        )
        assert (await repo.get_task(other_task, str(tenant), created_by=str(user)))["runCount"] == 2

        # Prove the receipt policy under a non-bypass role, not just the
        # privileged isolated fixture connection.
        await connection.execute(f"CREATE ROLE {receipt_role} NOLOGIN NOSUPERUSER NOBYPASSRLS")
        receipt_role_created = True
        await connection.execute(
            f"GRANT USAGE ON SCHEMA public TO {receipt_role}"
        )
        await connection.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.automation_execution_requests TO {receipt_role}"
        )
        async with connection.transaction():
            await connection.execute(f"SET LOCAL ROLE {receipt_role}")
            assert await connection.fetchval(
                "SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname=current_user"
            ) is True
            for scope_tenant, scope_user, count in (
                ("", "", 0),
                (str(tenant), str(uuid.uuid4()), 0),
                (str(foreign_tenant), str(user), 0),
                (str(tenant), str(user), 5),
            ):
                await connection.execute(
                    "SELECT set_config('app.current_tenant_id', $1, true), "
                    "set_config('app.current_user_id', $2, true)",
                    scope_tenant, scope_user,
                )
                assert await connection.fetchval(
                    "SELECT count(*) FROM public.automation_execution_requests"
                ) == count
            assert await connection.execute(
                "UPDATE public.automation_execution_requests SET target_id='forged'"
            ) == "UPDATE 0"
            assert await connection.execute(
                "DELETE FROM public.automation_execution_requests"
            ) == "DELETE 0"
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with connection.transaction():
                    await connection.execute("""
                        INSERT INTO public.automation_execution_requests
                        (tenant_id, created_by, idempotency_key, target_type, target_id, execution_id)
                        VALUES ($1, $2, $3, 'Task', $4, $5)
                    """, foreign_tenant, user, uuid.uuid4(), manual_task, uuid.uuid4())
        await connection.execute("DELETE FROM public.auth_users WHERE user_id=$1", user)
        assert await connection.fetchval("SELECT count(*) FROM public.automation_execution_requests") == 0
    finally:
        try:
            for table in reversed(created_tables):
                await connection.execute(f"DROP TABLE public.{table}")
            if receipt_role_created:
                await connection.execute(f"DROP OWNED BY {receipt_role}")
                await connection.execute(f"DROP ROLE {receipt_role}")
        finally:
            await connection.close()


async def test_live_postgres_cron_lease_expiry_reclaims_and_fences_old_worker(monkeypatch):
    """A migrated due occurrence is reclaimable, but its stale token cannot commit."""
    import asyncpg

    database_url = os.environ["DATABASE_URL"]
    connection = await asyncpg.connect(database_url)
    repo = SqlAutomationRepository()
    root = Path(__file__).resolve().parents[2]
    cron_id = f"kcon490-cron-{uuid.uuid4().hex[:16]}"
    tenant_id, creator_id = uuid.uuid4(), uuid.uuid4()
    created = False
    queue_created = False

    try:
        exists = await connection.fetchval("""
            SELECT to_regclass('public.automation_cron_jobs') IS NOT NULL
                OR to_regclass('public.automation_queue_items') IS NOT NULL
        """)
        if exists:
            pytest.skip("Refusing to alter or drop an existing cron schema")

        # Mirror only the canonical migration-16 cron base table in isolated CI.
        # The actual migration-49 SQL upgrades this fixture before exercising
        # the production SQL repository, not a Python simulation of its claims.
        await connection.execute(
            """
            CREATE TABLE public.automation_cron_jobs (
                cron_id text PRIMARY KEY,
                tenant_id uuid NOT NULL,
                created_by uuid NOT NULL,
                task_name text NOT NULL,
                schedule text NOT NULL,
                job_type varchar(16) NOT NULL,
                target_id text NOT NULL,
                enabled boolean NOT NULL DEFAULT true,
                action varchar(16) NOT NULL DEFAULT 'execute',
                next_run_at timestamptz NOT NULL,
                last_run_at timestamptz,
                last_error text,
                claim_token uuid,
                claimed_by text,
                claimed_at timestamptz,
                claim_expires_at timestamptz,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        created = True
        for migration_file in (
            "20261113010000_49_automation_cron_timezone_identity.sql",
            "20261229010000_98_automation_cron_outcome_integrity.sql",
        ):
            migration = (root / "supabase/migrations" / migration_file).read_text(encoding="utf-8")
            await connection.execute(migration)
        await connection.execute(
            """
            ALTER TABLE public.automation_cron_jobs ENABLE ROW LEVEL SECURITY;
            ALTER TABLE public.automation_cron_jobs FORCE ROW LEVEL SECURITY;
            CREATE POLICY automation_cron_tenant_scope
              ON public.automation_cron_jobs FOR ALL
              USING (
                tenant_id = NULLIF(
                    current_setting('app.current_tenant_id', true), ''
                )::uuid
                OR current_setting('app.scheduler_worker', true) = '1'
              )
              WITH CHECK (
                tenant_id = NULLIF(
                    current_setting('app.current_tenant_id', true), ''
                )::uuid
                OR current_setting('app.scheduler_worker', true) = '1'
              )
            """
        )
        await connection.execute(
            """
            INSERT INTO public.automation_cron_jobs (
                cron_id, tenant_id, created_by, task_name, schedule, job_type,
                target_id, enabled, action, next_run_at, timezone_id, local_time
            ) VALUES (
                $1, $2, $3, 'lease recovery', '0 7 * * *', 'Task',
                'owned-task', true, 'execute',
                now() - interval '5 minutes', 'America/Detroit', '07:00:00'
            )
            """,
            cron_id, tenant_id, creator_id,
        )

        first = await repo.claim_due_cron_jobs("worker-a", limit=1)
        assert len(first) == 1
        assert first[0]["id"] == cron_id
        assert first[0]["timezone_id"] == "America/Detroit"
        old_token = first[0]["claim_token"]
        assert old_token

        # The same due instant cannot be concurrently claimed while leased.
        assert await repo.claim_due_cron_jobs("worker-b", limit=1) == []

        # Simulate scheduler interruption and lease expiry. The occurrence
        # remains due, because cancellation never advances next_run_at.
        await connection.execute(
            """
            UPDATE public.automation_cron_jobs
            SET claim_expires_at = now() - interval '1 second'
            WHERE cron_id = $1
            """,
            cron_id,
        )
        second = await repo.claim_due_cron_jobs("worker-b", limit=1)
        assert len(second) == 1
        new_token = second[0]["claim_token"]
        assert new_token and new_token != old_token
        assert second[0]["created_by"] == str(creator_id)
        assert second[0]["tenant_id"] == str(tenant_id)
        from ai_karen_engine.services.automation.execution import scheduled_occurrence_key

        def occurrence(row):
            return scheduled_occurrence_key(
                tenant_id=row["tenant_id"], owner_id=row["created_by"],
                source_id=row["id"], due_at=row["next_run_at"],
            )
        assert occurrence(first[0]) == occurrence(second[0])

        # Source lock uses the target's own authenticated transaction, not a
        # scheduler-global scope. A stale token and another tenant cannot bind.
        from ai_karen_engine.services.automation.execution import (
            ScheduledSourceClaim, ScheduledSourceClaimLost, scheduled_source_authorizer,
        )
        from ai_karen_engine.auth.models import UserData

        principal = UserData(user_id=str(creator_id), tenant_id=str(tenant_id), roles=["user"])
        def guard(token, *, target="owned-task", key=None):
            return scheduled_source_authorizer(
                ScheduledSourceClaim("cron", cron_id, token), user=principal,
                job_type="Task", target_id=target, occurrence_key=key or occurrence(second[0]),
            )

        async with async_transaction_scope(str(tenant_id), user_id=str(creator_id)) as session:
            with pytest.raises(ScheduledSourceClaimLost):
                await guard(old_token)(session)
            with pytest.raises(ScheduledSourceClaimLost):
                await guard(new_token, target="other-task")(session)
            with pytest.raises(ScheduledSourceClaimLost):
                await guard(new_token, key=uuid.uuid5(uuid.NAMESPACE_URL, "other-due"))(session)
            await guard(new_token)(session)
            await guard(new_token)(session)
        await connection.execute("UPDATE public.automation_cron_jobs SET enabled=false WHERE cron_id=$1", cron_id)
        async with async_transaction_scope(str(tenant_id), user_id=str(creator_id)) as session:
            with pytest.raises(ScheduledSourceClaimLost):
                await guard(new_token)(session)
        await connection.execute("UPDATE public.automation_cron_jobs SET enabled=true WHERE cron_id=$1", cron_id)

        assert await repo.renew_cron_claim(cron_id, old_token) is False
        next_due = datetime.now(timezone.utc) + timedelta(days=1)
        assert await repo.complete_cron_claim(
            cron_id, old_token, next_run_at=next_due,
        ) is False
        assert await repo.renew_cron_claim(cron_id, new_token) is True
        assert await repo.complete_cron_claim(
            cron_id, new_token, next_run_at=next_due, last_error=None,
        ) is True

        row = await connection.fetchrow(
            """
            SELECT next_run_at, claim_token, claimed_by, claim_expires_at,
                   timezone_id, local_time, last_error
            FROM public.automation_cron_jobs WHERE cron_id=$1
            """,
            cron_id,
        )
        assert row["next_run_at"] == next_due
        assert row["claim_token"] is None
        assert row["claimed_by"] is None
        assert row["claim_expires_at"] is None
        assert row["timezone_id"] == "America/Detroit"
        assert row["local_time"].strftime("%H:%M:%S") == "07:00:00"
        assert row["last_error"] is None
        assert await repo.claim_due_cron_jobs("worker-c", limit=1) == []

        # Isolated mirror of the migration-16 queue authority. The production
        # queue insert and cron lock are exercised against real PostgreSQL.
        await connection.execute("""
            CREATE TABLE public.automation_queue_items (
                item_id text PRIMARY KEY, queue_name text NOT NULL,
                tenant_id uuid, payload jsonb NOT NULL,
                status varchar(24) NOT NULL, claim_token uuid,
                claimed_by text, claimed_at timestamptz, claim_expires_at timestamptz,
                created_at timestamptz NOT NULL, available_at timestamptz NOT NULL,
                attempts integer NOT NULL, max_attempts integer NOT NULL,
                last_error text, completed_at timestamptz
            );
            ALTER TABLE public.automation_queue_items ENABLE ROW LEVEL SECURITY;
            ALTER TABLE public.automation_queue_items FORCE ROW LEVEL SECURITY;
            CREATE POLICY automation_queue_worker_scope ON public.automation_queue_items
                FOR ALL USING (current_setting('app.automation_worker', true) = '1')
                WITH CHECK (current_setting('app.automation_worker', true) = '1')
        """)
        queue_created = True
        await connection.execute("""
            UPDATE public.automation_cron_jobs
            SET action='enqueue', next_run_at=clock_timestamp()-interval '1 minute'
            WHERE cron_id=$1
        """, cron_id)
        claimed = (await repo.claim_due_cron_jobs("enqueue-a", limit=1))[0]
        key = occurrence(claimed)
        from ai_karen_engine.services.automation import execution
        from ai_karen_engine.persistence.repositories.postgres_queue_client import PostgresQueueClient

        # The account guard has separate integration proofs. This fixture
        # isolates the atomic source/queue persistence boundary.
        def authorized(user, *, context):
            assert user is principal and context is None
            return _fixture_authorize_claim
        monkeypatch.setattr(execution, "owned_execution_authorizer", authorized)

        async def enqueue(token, occurrence_key=key):
            return await execution.enqueue_claimed_cron_occurrence(
                source_claim=ScheduledSourceClaim("cron", cron_id, token),
                user=principal, occurrence_key=occurrence_key,
            )

        with pytest.raises(ScheduledSourceClaimLost):
            await enqueue(new_token)
        with pytest.raises(ScheduledSourceClaimLost):
            await enqueue(claimed["claim_token"], uuid.uuid5(uuid.NAMESPACE_URL, "wrong"))
        assert await connection.fetchval("SELECT count(*) FROM public.automation_queue_items") == 0

        persist = PostgresQueueClient.persist_cron_occurrence
        async def expire_after_insert(session, item):
            receipt = await persist(session, item)
            assert (await session.execute(text("SELECT current_setting('app.automation_worker', true)"))).scalar_one() == "0"
            await session.execute(text("""
                UPDATE public.automation_cron_jobs
                SET claim_expires_at=clock_timestamp()-interval '1 second'
                WHERE cron_id=:cron_id
            """), {"cron_id": cron_id})
            return receipt
        monkeypatch.setattr(PostgresQueueClient, "persist_cron_occurrence", staticmethod(expire_after_insert))
        with pytest.raises(ScheduledSourceClaimLost):
            await enqueue(claimed["claim_token"])
        assert await connection.fetchval("SELECT count(*) FROM public.automation_queue_items") == 0
        monkeypatch.setattr(PostgresQueueClient, "persist_cron_occurrence", persist)

        receipt = await enqueue(claimed["claim_token"])
        assert receipt == f"cron-occurrence:{key}"
        assert await enqueue(claimed["claim_token"]) == receipt
        assert await connection.fetchval("SELECT count(*) FROM public.automation_queue_items") == 1
        persisted = await connection.fetchrow("""
            SELECT tenant_id, payload->>'created_by' AS owner,
                payload->>'target_id' AS target, payload->>'occurrence_key' AS occurrence
            FROM public.automation_queue_items WHERE item_id=$1
        """, receipt)
        assert tuple(persisted) == (tenant_id, str(creator_id), "owned-task", str(key))

        # A crash between enqueue and recurrence acknowledgement may rotate
        # the cron claim. Recovery returns the same receipt without reopening
        # an already completed or dead-lettered queue item.
        await connection.execute("""
            UPDATE public.automation_queue_items SET status='completed', attempts=1 WHERE item_id=$1
        """, receipt)
        await connection.execute("""
            UPDATE public.automation_cron_jobs SET claim_expires_at=clock_timestamp()-interval '1 second'
            WHERE cron_id=$1
        """, cron_id)
        reclaimed = (await repo.claim_due_cron_jobs("enqueue-b", limit=1))[0]
        assert occurrence(reclaimed) == key
        assert reclaimed["claim_token"] != claimed["claim_token"]
        with pytest.raises(ScheduledSourceClaimLost):
            await enqueue(claimed["claim_token"])
        assert await enqueue(reclaimed["claim_token"]) == receipt
        completed = await connection.fetchrow("""
            SELECT status, attempts FROM public.automation_queue_items WHERE item_id=$1
        """, receipt)
        assert tuple(completed) == ("completed", 1)
        await connection.execute("""
            UPDATE public.automation_queue_items
            SET payload=jsonb_set(payload, '{target_id}', '"other-target"'::jsonb)
            WHERE item_id=$1
        """, receipt)
        with pytest.raises(ValueError, match="occurrence identity conflict"):
            await enqueue(reclaimed["claim_token"])
        assert await connection.fetchval("SELECT count(*) FROM public.automation_queue_items") == 1
    finally:
        try:
            if queue_created:
                await connection.execute("DROP TABLE public.automation_queue_items")
            if created:
                await connection.execute("DROP TABLE public.automation_cron_jobs")
        finally:
            await connection.close()


async def test_live_postgres_chat_daily_commit_replay_ownership_and_rollback(monkeypatch):
    """An authorized chat commitment creates exactly one task and one cron in SQL."""
    import asyncpg
    from datetime import time as wall_time
    from sqlalchemy.exc import IntegrityError

    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.services.automation import definitions

    database_url = os.environ["DATABASE_URL"]
    connection = await asyncpg.connect(database_url)
    repository = SqlAutomationRepository()
    root = Path(__file__).resolve().parents[2] / "supabase/migrations"
    tenant_id, owner_id = uuid.uuid4(), uuid.uuid4()
    other_tenant, other_user = uuid.uuid4(), uuid.uuid4()
    task_table_created = False
    cron_table_created = False
    receipt_table_created = False
    tenant_table_created = False
    user_table_created = False
    receipt_role_created = False
    receipt_role = f"karen_ci_task_receipt_{uuid.uuid4().hex}"

    async def resolve_canonical_agent(agent_id):
        """Isolate canonical discovery; no model or task execution is simulated."""

        return {"agent_id": agent_id, "authority": "agent_medusa"} if agent_id == "research" else None

    monkeypatch.setattr(definitions, "resolve_agent", resolve_canonical_agent)

    try:
        existing = await connection.fetch(
            """
            SELECT to_regclass('public.automation_tasks') AS tasks,
                   to_regclass('public.automation_cron_jobs') AS cron
            """
        )
        if existing[0]["tasks"] is not None or existing[0]["cron"] is not None:
            pytest.skip("Refusing destructive SQL on a pre-existing automation schema")

        await connection.execute(
            """
            CREATE TABLE public.automation_tasks (
                task_id text PRIMARY KEY,
                tenant_id uuid NOT NULL,
                created_by uuid NOT NULL,
                name text NOT NULL,
                description text NOT NULL,
                primary_agent text NOT NULL,
                primary_agent_instructions text NOT NULL DEFAULT '',
                task_type text NOT NULL,
                sub_agents jsonb NOT NULL DEFAULT '[]'::jsonb,
                status varchar(32) NOT NULL DEFAULT 'Pending',
                last_run_at timestamptz,
                last_error text,
                run_count integer NOT NULL DEFAULT 0,
                runtime_task_id text,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        task_table_created = True
        # The existing disposable memory DB has no canonical account schema
        # at this step. Refuse to mutate any pre-existing parent/receipt table.
        for table in ("tenants", "auth_users", "automation_standalone_commitment_receipts"):
            assert await connection.fetchval(
                "SELECT to_regclass($1) IS NULL", f"public.{table}",
            ), f"Refusing to modify pre-existing {table} fixture"
        await connection.execute("CREATE TABLE public.tenants (id uuid PRIMARY KEY)")
        tenant_table_created = True
        await connection.execute("CREATE TABLE public.auth_users (user_id uuid PRIMARY KEY)")
        user_table_created = True
        await connection.execute(
            "INSERT INTO public.tenants (id) VALUES ($1), ($2)", tenant_id, other_tenant,
        )
        await connection.execute(
            "INSERT INTO public.auth_users (user_id) VALUES ($1), ($2)", owner_id, other_user,
        )
        await connection.execute(
            (root / "20261202010000_80_automation_standalone_commitment_receipts.sql")
            .read_text(encoding="utf-8")
        )
        receipt_table_created = True
        # Use a real non-superuser role. Grant DML intentionally so missing
        # UPDATE/DELETE policies, not merely table ACLs, must deny mutation.
        await connection.execute(f"CREATE ROLE {receipt_role} NOLOGIN NOBYPASSRLS")
        receipt_role_created = True
        await connection.execute(f"GRANT USAGE ON SCHEMA public TO {receipt_role}")
        await connection.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON "
            f"public.automation_standalone_commitment_receipts TO {receipt_role}"
        )
        for migration_name in (
            "20261016010000_28_automation_task_fenced_claims.sql",
            "20261016020000_29_saved_task_completion_review.sql",
            "20261016030000_30_saved_task_structured_output_verification.sql",
        ):
            await connection.execute(
                (root / migration_name).read_text(encoding="utf-8")
            )

        await connection.execute(
            """
            CREATE TABLE public.automation_cron_jobs (
                cron_id text PRIMARY KEY,
                tenant_id uuid NOT NULL,
                created_by uuid NOT NULL,
                task_name text NOT NULL,
                schedule text NOT NULL,
                job_type varchar(16) NOT NULL,
                target_id text NOT NULL,
                enabled boolean NOT NULL DEFAULT true,
                action varchar(16) NOT NULL DEFAULT 'execute',
                next_run_at timestamptz NOT NULL,
                last_run_at timestamptz,
                last_error text,
                claim_token uuid,
                claimed_by text,
                claimed_at timestamptz,
                claim_expires_at timestamptz,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cron_table_created = True
        for cron_migration in (
            "20261113010000_49_automation_cron_timezone_identity.sql",
            "20261229010000_98_automation_cron_outcome_integrity.sql",
        ):
            await connection.execute(
                (root / cron_migration).read_text(encoding="utf-8")
            )
        for table in ("automation_tasks", "automation_cron_jobs"):
            await connection.execute(
                f"""
                ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;
                ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY;
                CREATE POLICY {table}_owner_scope
                  ON public.{table} FOR ALL
                  USING (
                    tenant_id = NULLIF(
                      current_setting('app.current_tenant_id', true), ''
                    )::uuid
                  )
                  WITH CHECK (
                    tenant_id = NULLIF(
                      current_setting('app.current_tenant_id', true), ''
                    )::uuid
                  )
                """
            )

        service = definitions.AutomationDefinitionService(repository=repository)
        owner = UserData(
            user_id=str(owner_id), tenant_id=str(tenant_id),
            permissions=["task_definition:create_own"],
        )
        commitment = dict(
            user=owner,
            purpose="get the latest news on Jamaica",
            primary_agent="research",
            hour_local=7,
            minute_local=15,
            timezone_id="America/Detroit",
            conversation_id=str(uuid.uuid4()),
        )

        initial = await service.create_chat_recurring_task(**commitment)
        assert initial["replayed"] is False
        task = initial["task"]
        cron = initial["cron"]
        assert task["created_by"] == cron["created_by"] == str(owner_id)
        assert task["tenant_id"] == cron["tenant_id"] == str(tenant_id)
        assert task["description"] == "get the latest news on Jamaica"
        assert task["primaryAgent"] == "research"
        assert cron["targetId"] == task["id"]
        assert cron["schedule"] == "15 7 * * *"
        assert cron["timezone_id"] == "America/Detroit"
        assert cron["local_time"] == "07:15:00"
        assert cron["enabled"] is True
        assert cron["next_run_at"].tzinfo is not None

        # A transport retry must reuse the original committed definition.
        replay = await service.create_chat_recurring_task(**commitment)
        assert replay["replayed"] is True
        assert replay["task"]["id"] == task["id"]
        assert replay["cron"]["id"] == cron["id"]

        assert (await repository.get_task(
            task["id"], str(tenant_id), created_by=str(owner_id),
        ))["id"] == task["id"]
        assert (await repository.get_cron(
            cron["id"], str(tenant_id), created_by=str(owner_id),
        ))["id"] == cron["id"]
        assert await repository.get_task(
            task["id"], str(tenant_id), created_by=str(other_user),
        ) is None
        assert await repository.get_cron(
            cron["id"], str(tenant_id), created_by=str(other_user),
        ) is None
        assert await repository.get_task(
            task["id"], str(other_tenant), created_by=str(owner_id),
        ) is None
        assert await repository.get_cron(
            cron["id"], str(other_tenant), created_by=str(owner_id),
        ) is None

        from ai_karen_engine.services.automation.definitions import (
            AutomationNotFoundError,
        )
        with pytest.raises(AutomationNotFoundError):
            await service.create_chat_recurring_task(
                **{**commitment, "primary_agent": "unregistered"},
            )

        changed = await service.create_chat_recurring_task(
            **{**commitment, "hour_local": 8},
        )
        assert changed["replayed"] is False
        assert changed["task"]["id"] != task["id"]
        assert changed["cron"]["id"] != cron["id"]

        # A task insert followed by an invalid cron constraint must roll back
        # both inserts. The repository owns this transaction, not a route.
        failed_task_id = f"task_atomic_{uuid.uuid4().hex}"
        failed_cron_id = f"cron_atomic_{uuid.uuid4().hex}"
        invalid_task = {
            "id": failed_task_id,
            "name": "invalid timezone rejection",
            "description": "Must never leave a task without its cron",
            "primaryAgent": "research",
            "primaryAgentInstructions": "test",
            "taskType": "recovery_test",
            "subAgents": [],
        }
        invalid_cron = {
            "id": failed_cron_id,
            "taskName": invalid_task["name"],
            "schedule": "15 7 * * *",
            "timezone_id": " invalid ",
            "local_time": wall_time(7, 15),
            "type": "Task",
            "targetId": failed_task_id,
            "enabled": True,
            "action": "execute",
        }
        with pytest.raises(IntegrityError):
            await repository.create_chat_scheduled_task(
                tenant_id=str(tenant_id),
                created_by=str(owner_id),
                task_record=invalid_task,
                cron_record=invalid_cron,
                next_run_at=datetime.now(timezone.utc) + timedelta(days=1),
            )
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_tasks WHERE task_id=$1",
            failed_task_id,
        ) == 0
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_cron_jobs WHERE cron_id=$1",
            failed_cron_id,
        ) == 0
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_tasks"
        ) == 2
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_cron_jobs"
        ) == 2

        # The same PostgreSQL authority must support standalone chat tasks
        # without manufacturing a schedule or a run. Race two retries.
        # This isolated storage fixture has no issued chat session. Explicitly
        # inject only a transaction witness; auth/session acceptance belongs
        # to the authenticated first-boot path, not this storage regression.
        async def storage_fixture_guard(session):
            assert session.in_transaction()

        standalone = dict(
            user=owner, authorize_write=storage_fixture_guard,
            purpose="Inspect available research tools",
            primary_agent="researcher",
            conversation_id=commitment["conversation_id"],
            commitment_id=str(uuid.uuid4()),
            acceptance_criteria="Report actual registered tools",
        )
        denied_owner = UserData(user_id=str(owner_id), tenant_id=str(tenant_id))
        with pytest.raises(PermissionError, match="task_definition_create_not_authorized"):
            await service.create_chat_task_definition(**{**standalone, "user": denied_owner})
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 0
        guard_calls = []

        async def deny_after_write(session):
            assert session.in_transaction()
            guard_calls.append(session)
            if len(guard_calls) == 2:
                raise PermissionError("fixture_revoked_before_commit")

        with pytest.raises(PermissionError, match="fixture_revoked_before_commit"):
            await service.create_chat_task_definition(**{**standalone, "authorize_write": deny_after_write})
        assert len(guard_calls) == 2 and guard_calls[0] is guard_calls[1]
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 0
        assert await connection.fetchval("SELECT count(*) FROM public.automation_tasks") == 2
        first, second = await asyncio.gather(
            service.create_chat_task_definition(**standalone),
            service.create_chat_task_definition(**standalone),
        )
        assert sorted([first["replayed"], second["replayed"]]) == [False, True]
        saved = first["task"]
        assert saved["id"] == second["task"]["id"]
        assert saved["id"] != task["id"]
        assert saved["status"] == "Pending"
        assert saved["runCount"] == 0
        assert saved["executionId"] is None
        assert saved["created_by"] == str(owner_id)
        assert saved["tenant_id"] == str(tenant_id)
        assert saved["acceptanceCriteria"] == standalone["acceptance_criteria"]
        # Both replies must attest the original DB receipt, not task.updated_at
        # or the wall clock at replay. The receipt never claims a run or cron.
        persisted_at = await connection.fetchval(
            "SELECT persisted_at FROM public.automation_standalone_commitment_receipts "
            "WHERE task_id = $1", saved["id"],
        )
        for result in (first, second):
            assert result["save_receipt"] == {
                "task_id": saved["id"],
                "task_name": saved["name"],
                "agent": saved["primaryAgent"],
                "persisted_at": persisted_at.astimezone(timezone.utc).isoformat(),
                "status": "saved",
                "replayed": result["replayed"],
            }
        await connection.execute(
            "UPDATE public.automation_tasks SET updated_at = $1 WHERE task_id = $2",
            persisted_at + timedelta(seconds=1), saved["id"],
        )
        replay_after_update = await service.create_chat_task_definition(**standalone)
        assert replay_after_update["replayed"] is True
        assert replay_after_update["save_receipt"] == {
            **first["save_receipt"], "replayed": True,
        }
        assert (await service.get_task(saved["id"], user=owner))["id"] == saved["id"]
        assert saved["id"] in {row["id"] for row in await service.list_tasks(user=owner)}

        for foreign in (
            UserData(user_id=str(other_user), tenant_id=str(tenant_id)),
            UserData(user_id=str(owner_id), tenant_id=str(other_tenant)),
        ):
            with pytest.raises(AutomationNotFoundError):
                await service.get_task(saved["id"], user=foreign)
            assert saved["id"] not in {
                row["id"] for row in await service.list_tasks(user=foreign)
            }

        with pytest.raises(ValueError, match="conflicts with an existing definition"):
            await service.create_chat_task_definition(
                **{**standalone, "purpose": "Different objective under the same commitment"},
            )
        with pytest.raises(AutomationNotFoundError):
            await service.create_chat_task_definition(
                **{**standalone, "primary_agent": "unregistered"},
            )
        from ai_karen_engine.services.automation.definitions import AutomationDefinitionError
        with pytest.raises(AutomationDefinitionError):
            await service.create_chat_task_definition(
                **{**standalone, "commitment_id": ""},
            )
        # A new explicit commitment may intentionally save identical content.
        distinct = await service.create_chat_task_definition(
            **{**standalone, "commitment_id": str(uuid.uuid4())},
        )
        assert distinct["replayed"] is False
        assert distinct["task"]["id"] != saved["id"]
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_tasks"
        ) == 4
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_cron_jobs"
        ) == 2
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 2

        # The CI connection is a superuser; SET LOCAL ROLE makes these
        # assertions exercise real owner-scoped PostgreSQL policies.
        assert await connection.fetchval(
            "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
            "WHERE oid = 'public.automation_standalone_commitment_receipts'::regclass"
        ) is True
        async with connection.transaction():
            await connection.execute(f"SET LOCAL ROLE {receipt_role}")
            assert await connection.fetchval(
                "SELECT NOT rolsuper AND NOT rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            ) is True
            for scoped_tenant, scoped_user, expected_count in (
                ("", "", 0),
                (str(tenant_id), str(other_user), 0),
                (str(other_tenant), str(owner_id), 0),
                (str(tenant_id), str(owner_id), 2),
            ):
                await connection.execute(
                    "SELECT set_config('app.current_tenant_id', $1, true), "
                    "set_config('app.current_user_id', $2, true)",
                    scoped_tenant, scoped_user,
                )
                assert await connection.fetchval(
                    "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
                ) == expected_count
            assert await connection.fetchval(
                "SELECT task_id FROM public.automation_standalone_commitment_receipts "
                "WHERE task_id = $1", saved["id"],
            ) == saved["id"]
            assert await connection.execute(
                "UPDATE public.automation_standalone_commitment_receipts "
                "SET definition_digest = $1 WHERE task_id = $2",
                "f" * 64, saved["id"],
            ) == "UPDATE 0"
            assert await connection.execute(
                "DELETE FROM public.automation_standalone_commitment_receipts "
                "WHERE task_id = $1", saved["id"],
            ) == "DELETE 0"
            for forged_tenant, forged_owner in (
                (tenant_id, other_user), (other_tenant, owner_id),
            ):
                # A nested transaction rolls back each rejected write before
                # the next hostile case; no failed statement poisons the proof.
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with connection.transaction():
                        await connection.execute(
                            "INSERT INTO public.automation_standalone_commitment_receipts "
                            "(task_id, tenant_id, created_by, definition_digest) "
                            "VALUES ($1, $2, $3, $4)",
                            f"task_{uuid.uuid4().hex}", forged_tenant, forged_owner, "a" * 64,
                        )

        # A failed task INSERT must roll back the receipt, not consume an
        # identity forever. Keep the actual SQL failure and retry unchanged.
        rollback_request = {**standalone, "commitment_id": str(uuid.uuid4()),
                            "purpose": "Rollback standalone fixture"}
        await connection.execute(
            "ALTER TABLE public.automation_tasks ADD CONSTRAINT "
            "reject_standalone_fixture CHECK (name <> 'Rollback standalone fixture')"
        )
        with pytest.raises(IntegrityError):
            await service.create_chat_task_definition(**rollback_request)
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 2
        await connection.execute(
            "ALTER TABLE public.automation_tasks DROP CONSTRAINT reject_standalone_fixture"
        )
        recovered = await service.create_chat_task_definition(**rollback_request)
        assert recovered["replayed"] is False

        # Deletion and concurrent delayed retries must never resurrect a task.
        await service.delete_task(saved["id"], user=owner)
        delayed = await asyncio.gather(
            service.create_chat_task_definition(**standalone),
            service.create_chat_task_definition(**standalone),
            return_exceptions=True,
        )
        assert all(
            isinstance(result, ValueError)
            and "no longer available" in str(result) for result in delayed
        )
        with pytest.raises(ValueError, match="conflicts with an existing definition"):
            await service.create_chat_task_definition(
                **{**standalone, "purpose": "Different objective under the same commitment"},
            )
        with pytest.raises(AutomationNotFoundError):
            await service.get_task(saved["id"], user=owner)
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_tasks WHERE task_id = $1", saved["id"],
        ) == 0
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 3
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_cron_jobs"
        ) == 2
        # The new receipt contains no task content. Exercise both parent
        # cascades on the isolated fixture, not a production account erasure.
        foreign = UserData(
            user_id=str(other_user), tenant_id=str(other_tenant),
            permissions=["task_definition:create_own"],
        )
        foreign_saved = await service.create_chat_task_definition(
            **{**standalone, "user": foreign},
        )
        await service.delete_task(foreign_saved["task"]["id"], user=foreign)
        await connection.execute("DELETE FROM public.tenants WHERE id = $1", other_tenant)
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 3
        await connection.execute("DELETE FROM public.auth_users WHERE user_id = $1", owner_id)
        assert await connection.fetchval(
            "SELECT count(*) FROM public.automation_standalone_commitment_receipts"
        ) == 0
    finally:
        if receipt_role_created:
            await connection.execute(f"DROP OWNED BY {receipt_role}")
            await connection.execute(f"DROP ROLE {receipt_role}")
        if receipt_table_created:
            await connection.execute("DROP TABLE public.automation_standalone_commitment_receipts")
        if user_table_created:
            await connection.execute("DROP TABLE public.auth_users")
        if tenant_table_created:
            await connection.execute("DROP TABLE public.tenants")
        if cron_table_created:
            await connection.execute("DROP TABLE IF EXISTS public.automation_cron_jobs")
        if task_table_created:
            await connection.execute("DROP TABLE IF EXISTS public.automation_tasks")
        await connection.close()


async def test_live_postgres_job_claim_authorization_exclusion_and_terminal_fence(monkeypatch):
    """Use actual migration 82; no inferred ownership of an old partial chain."""
    import asyncpg

    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    repo = SqlAutomationRepository()
    tenant, owner, other = (uuid.uuid4() for _ in range(3))
    job_id = f"job-proof-{uuid.uuid4().hex}"
    created = False
    receipt_tables = []
    try:
        if await connection.fetchval("""
            SELECT to_regclass('public.automation_jobs') IS NOT NULL
                OR to_regclass('public.automation_queue_items') IS NOT NULL
                OR to_regclass('public.outcome_records') IS NOT NULL
                OR to_regclass('public.tenants') IS NOT NULL
                OR to_regclass('public.auth_users') IS NOT NULL
                OR to_regclass('public.automation_task_execution_requests') IS NOT NULL
                OR to_regclass('public.automation_execution_requests') IS NOT NULL
        """):
            pytest.skip("Refusing destructive DDL on existing job schema")
        await connection.execute("CREATE TABLE public.tenants (id uuid PRIMARY KEY)")
        receipt_tables.append("tenants")
        await connection.execute("CREATE TABLE public.auth_users (user_id uuid PRIMARY KEY)")
        receipt_tables.append("auth_users")
        await connection.execute("INSERT INTO public.tenants VALUES ($1)", tenant)
        await connection.execute("INSERT INTO public.auth_users VALUES ($1), ($2)", owner, other)
        migrations = Path(__file__).resolve().parents[2] / "supabase/migrations"
        await connection.execute((migrations / "20261203010000_81_automation_task_execution_requests.sql").read_text(encoding="utf-8"))
        receipt_tables.append("automation_task_execution_requests")
        await connection.execute((migrations / "20261203030000_83_automation_shared_execution_requests.sql").read_text(encoding="utf-8"))
        receipt_tables[-1] = "automation_execution_requests"
        await connection.execute("""
            CREATE TABLE public.outcome_records (
                outcome_id text PRIMARY KEY, trajectory_id text,
                decision_observation_id text, request_id text, correlation_id text,
                message_id text, conversation_id text, session_id text,
                tenant_id uuid NOT NULL, user_id uuid, source text NOT NULL,
                recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(), payload jsonb NOT NULL
            )
        """)
        receipt_tables.append("outcome_records")
        await connection.execute("""
            CREATE TABLE public.automation_jobs (
                job_id text PRIMARY KEY, tenant_id uuid NOT NULL, created_by uuid NOT NULL,
                name text NOT NULL, description text NOT NULL,
                tasks jsonb NOT NULL DEFAULT '[]', trigger text NOT NULL DEFAULT 'Manual Run',
                status varchar(32) NOT NULL DEFAULT 'Pending',
                last_results jsonb NOT NULL DEFAULT '[]', last_run_at timestamptz,
                last_error text, created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(),
                CONSTRAINT automation_jobs_status_check CHECK (status IN ('Pending', 'Running', 'Success', 'Failed'))
            )
        """)
        created = True
        migration = Path(__file__).resolve().parents[2] / "supabase/migrations/20261203020000_82_automation_job_fenced_claims.sql"
        await connection.execute(migration.read_text(encoding="utf-8"))
        await connection.execute((migrations / "20261203040000_84_automation_job_abandonment.sql").read_text(encoding="utf-8"))
        await connection.execute("""
            INSERT INTO public.automation_jobs (job_id, tenant_id, created_by, name, description, tasks)
            VALUES ($1, $2, $3, 'Proof job', 'Proof', '[{"task_id":"task-first"},{"task_id":"task-second"}]'::jsonb)
        """, job_id, tenant, owner)

        async def denied(session):
            assert session.in_transaction()
            raise PermissionError("revoked")

        async def claim(token, *, authorizer=_fixture_authorize_claim, actor=owner, key=None):
            return await repo.mark_job_running(
                job_id, str(tenant), created_by=str(actor), claim_token=token,
                lease_seconds=60, authorize_claim=authorizer, idempotency_key=key or uuid.uuid4(),
            )

        async def finish(token, status="Success", authorizer=_fixture_authorize_claim, results=None):
            return await repo.complete_job(
                job_id, str(tenant), created_by=str(owner), claim_token=token,
                status=status, results=[] if results is None else results, last_error=None,
                authorize_success=authorizer,
            )

        # A request against unresolved inline steps must not reset the previous
        # result or consume the execution key, even with valid authorization.
        from ai_karen_engine.persistence.repositories.automation_repository import JobReferenceRecoveryRequired
        inline = '[{"name":"Legacy inline","primaryAgent":"Configured Agent"}]'
        await connection.execute("""
            UPDATE public.automation_jobs SET tasks=$2::jsonb, last_results='[{"historic":true}]',
                last_error='historic error', status='Failed', last_run_at=now()
            WHERE job_id=$1
        """, job_id, inline)
        unresolved_before = await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id=$1", job_id)
        legacy_key = uuid.uuid4()
        with pytest.raises(JobReferenceRecoveryRequired):
            await claim(str(uuid.uuid4()), key=legacy_key)
        assert await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id=$1", job_id) == unresolved_before
        assert await connection.fetchval("""
            SELECT count(*) FROM public.automation_execution_requests WHERE idempotency_key=$1
        """, legacy_key) == 0
        await connection.execute("""
            UPDATE public.automation_jobs SET tasks='[{"task_id":"task-first"},{"task_id":"task-second"}]',
                last_results='[]', last_error=NULL, status='Pending', last_run_at=NULL
            WHERE job_id=$1
        """, job_id)
        with pytest.raises(PermissionError):
            await claim(str(uuid.uuid4()), authorizer=denied)
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Pending"
        assert await claim(str(uuid.uuid4()), actor=other) is None
        tokens = [str(uuid.uuid4()), str(uuid.uuid4())]
        request_key = uuid.uuid4()
        accepted = await asyncio.gather(
            *(claim(token, key=request_key) for token in tokens), return_exceptions=True,
        )
        assert sum(isinstance(item, dict) for item in accepted) == 1
        assert sum(isinstance(item, TaskExecutionRequestConflict) for item in accepted) == 1
        winner, loser = (tokens if isinstance(accepted[0], dict) else list(reversed(tokens)))
        assert await repo.delete_job(job_id, str(tenant), created_by=str(owner)) is False
        assert await finish(loser) is None
        assert await repo.renew_job_claim(
            job_id, str(tenant), created_by=str(owner), claim_token=loser,
            lease_seconds=60, authorize_claim=_fixture_authorize_claim,
        ) is False
        with pytest.raises(PermissionError):
            await finish(winner, authorizer=denied)
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Running"
        assert await finish(winner, status="Failed")
        with pytest.raises(TaskExecutionRequestConflict) as replay:
            await claim(str(uuid.uuid4()), key=request_key)
        assert replay.value.execution_id == winner
        # A Task with the same ID is a different target, even if the key matches.
        cross_key = uuid.uuid4()
        await connection.execute("""
            INSERT INTO public.automation_execution_requests
            (tenant_id, created_by, idempotency_key, target_type, target_id, execution_id)
            VALUES ($1, $2, $3, 'Task', $4, $5)
        """, tenant, owner, cross_key, job_id, uuid.uuid4())
        with pytest.raises(TaskExecutionRequestConflict) as cross:
            await claim(str(uuid.uuid4()), key=cross_key)
        assert cross.value.execution_id is None
        # Failed request persistence must roll back a newly admitted job.
        failed_key = uuid.uuid4()
        await connection.execute(f"""
            ALTER TABLE public.automation_execution_requests ADD CONSTRAINT reject_job_receipt
            CHECK (idempotency_key <> '{failed_key}'::uuid) NOT VALID
        """)
        with pytest.raises(Exception):
            await claim(str(uuid.uuid4()), key=failed_key)
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Failed"
        assert await connection.fetchval("""
            SELECT count(*) FROM public.automation_execution_requests WHERE idempotency_key=$1
        """, failed_key) == 0
        await connection.execute("ALTER TABLE public.automation_execution_requests DROP CONSTRAINT reject_job_receipt")
        successor = str(uuid.uuid4())
        assert await claim(successor, key=failed_key)
        assert await finish(winner) is None
        assert await finish(successor) is None

        no_verification = {"status": "not_configured", "independently_verified": False}

        async def step(token, index, phase, *, actor=owner, authorizer=_fixture_authorize_claim,
                       contract_hash=None, verification=None, task_id=None):
            return await repo.record_job_step(
                job_id, str(tenant), created_by=str(actor), claim_token=token,
                step_index=index, phase=phase,
                task_definition_id=task_id or ("task-first", "task-second")[index],
                **({"authorize_start": authorizer, "verification_contract_sha256": contract_hash} if phase == "dispatch" else {
                    "runtime_status": "ok", "runtime_completed": True,
                    "machine_verification": no_verification if verification is None else verification,
                }),
            )

        # A successful runtime result is not necessarily an accepted step.
        # Bind the actual verifier commitment to the dispatch, reject a forged
        # absent contract, and enforce advancement inside PostgreSQL fencing.
        from ai_karen_engine.core.runtime.task_output_verification import assess_structured_output
        contract = {"version": "structured-output.v1", "schema": {"type": "object", "required": ["approved"]}}
        failed_verification = assess_structured_output(contract, {}, runtime_status="ok", degraded=False)
        with pytest.raises(ValueError, match="reference changed"):
            await step(successor, 0, "dispatch", task_id="task-second")
        assert await step(successor, 0, "dispatch", contract_hash=failed_verification["contract_sha256"])
        with pytest.raises(ValueError, match="does not match dispatched contract"):
            await step(successor, 0, "observed")
        assert await step(successor, 0, "observed", verification=failed_verification)
        with pytest.raises(ValueError, match="Previous job step"):
            await step(successor, 1, "dispatch")
        rejected_result = {"runtime_task_id": f"job:{successor}:step:0", "status": "ok", "success": True,
                           "task_definition_id": "task-first", "accepted": False, "machine_verification": failed_verification}
        assert await finish(successor, results=[rejected_result]) is None
        assert await finish(successor, status="Failed", results=[{**rejected_result, "accepted": True}]) is None
        assert await finish(successor, status="Failed", results=[rejected_result])
        successor = str(uuid.uuid4())
        assert await claim(successor)

        verified = assess_structured_output(contract, {"approved": True}, runtime_status="ok", degraded=False)
        assert verified["status"] == "passed"
        assert await step(successor, 0, "dispatch", contract_hash=verified["contract_sha256"])
        assert await finish(successor, status="Failed") is None
        assert await step(successor, 0, "observed", verification=verified)
        assert await finish(successor) is None
        assert await step(successor, 1, "dispatch")
        assert await step(successor, 1, "observed")
        results = [{"runtime_task_id": f"job:{successor}:step:{index}", "status": "ok", "success": True,
                    "task_definition_id": task_id, "accepted": True,
                    "machine_verification": verified if index == 0 else no_verification}
                   for index, task_id in enumerate(("task-first", "task-second"))]
        assert await finish(successor, results=list(reversed(results))) is None
        assert await finish(successor, results=[{**results[0], "success": False}, results[1]]) is None
        assert await finish(successor, results=[{**results[0], "task_definition_id": "task-second"}, results[1]]) is None
        await connection.execute("""
            ALTER TABLE public.outcome_records ADD CONSTRAINT reject_job_terminal
            CHECK (payload->'metadata'->>'event_type' <> 'automation.job.execution_terminal') NOT VALID
        """)
        with pytest.raises(Exception):
            await finish(successor, results=results)
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Running"
        await connection.execute("ALTER TABLE public.outcome_records DROP CONSTRAINT reject_job_terminal")
        assert await finish(successor, results=results)
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Success"
        assert await connection.fetchval("""
            SELECT count(*) FROM public.outcome_records
            WHERE payload->>'execution_id'=$1
              AND payload->'metadata'->>'event_type'='automation.job.execution_terminal'
        """, successor) == 1

        # Actual queue source and target CAS share the same transaction.
        # Mirror the migration-16 queue table in this isolated proof only.
        await connection.execute("""
            CREATE TABLE public.automation_queue_items (
                item_id text PRIMARY KEY, queue_name text NOT NULL,
                tenant_id uuid NOT NULL, payload jsonb NOT NULL,
                status varchar(24) NOT NULL, claim_token uuid,
                claim_expires_at timestamptz
            );
            ALTER TABLE public.automation_queue_items ENABLE ROW LEVEL SECURITY;
            ALTER TABLE public.automation_queue_items FORCE ROW LEVEL SECURITY;
            CREATE POLICY automation_queue_worker_scope ON public.automation_queue_items
                FOR ALL USING (current_setting('app.automation_worker', true) = '1')
                WITH CHECK (current_setting('app.automation_worker', true) = '1')
        """)
        receipt_tables.append("automation_queue_items")
        from ai_karen_engine.auth.models import UserData
        from ai_karen_engine.services.automation.execution import (
            ScheduledSourceClaim, ScheduledSourceClaimLost,
            scheduled_source_authorizer, legacy_queue_occurrence_key,
        )
        item_id, source_token = f"queue-{uuid.uuid4().hex}", uuid.uuid4()
        occurrence = legacy_queue_occurrence_key(
            tenant_id=str(tenant), owner_id=str(owner), item_id=item_id,
        )
        principal = UserData(user_id=str(owner), tenant_id=str(tenant), roles=["user"])
        guard = scheduled_source_authorizer(
            ScheduledSourceClaim("queue", item_id, str(source_token)),
            user=principal, job_type="Job", target_id=job_id, occurrence_key=occurrence,
        )
        await connection.execute("""
            INSERT INTO public.automation_queue_items
            VALUES ($1, 'automation', $2, $3::jsonb, 'processing', $4, clock_timestamp()-interval '1 second')
        """, item_id, tenant, json.dumps({
            "tenant_id": str(tenant), "created_by": str(owner),
            "job_type": "Sequence", "target_id": job_id,
        }), source_token)
        async def scheduled_claim(source_guard):
            return await repo.mark_job_running(
                job_id, str(tenant), created_by=str(owner), claim_token=str(uuid.uuid4()),
                lease_seconds=60, authorize_claim=_fixture_authorize_claim,
                idempotency_key=occurrence, authorize_source=source_guard,
            )
        with pytest.raises(PermissionError, match="scheduled_source_authorization_required"):
            await scheduled_claim(None)
        with pytest.raises(ScheduledSourceClaimLost):
            await scheduled_claim(guard)
        await connection.execute("""
            UPDATE public.automation_queue_items SET claim_expires_at=clock_timestamp()+interval '60 seconds'
            WHERE item_id=$1
        """, item_id)
        checks = 0
        async def expire_during_admission(session):
            nonlocal checks
            checks += 1
            await guard(session)
            assert (await session.execute(text("SELECT current_setting('app.automation_worker', true)"))).scalar_one() == "0"
            if checks == 1:
                # Deterministic expiry injection inside the locked transaction,
                # proving the second check rolls back the target CAS.
                await session.execute(text("SELECT set_config('app.automation_worker', '1', true)"))
                await session.execute(text("""
                    UPDATE public.automation_queue_items
                    SET claim_expires_at=clock_timestamp()-interval '1 second'
                    WHERE item_id=:item_id
                """), {"item_id": item_id})
                await session.execute(text("SELECT set_config('app.automation_worker', '0', true)"))
        with pytest.raises(ScheduledSourceClaimLost):
            await scheduled_claim(expire_during_admission)
        assert checks == 2
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Success"
        assert await connection.fetchval("""
            SELECT count(*) FROM public.automation_execution_requests WHERE idempotency_key=$1
        """, occurrence) == 0
        # The failed admission did not consume the occurrence; valid retry can own it.
        accepted = await scheduled_claim(guard)
        assert accepted is not None
        attempt = await connection.fetchval("""
            SELECT execution_id FROM public.automation_execution_requests WHERE idempotency_key=$1
        """, occurrence)
        assert attempt is not None

        async def job_terminal(*, execution_id=str(attempt), actor=owner):
            async with async_transaction_scope(str(tenant), user_id=str(actor)) as session:
                return await repo.read_scheduled_terminal_status(
                    session, tenant_id=str(tenant), created_by=str(actor),
                    occurrence_key=occurrence, target_type="Job",
                    target_id=job_id, execution_id=execution_id,
                )

        assert await job_terminal() is None
        from ai_karen_engine.services.automation import execution

        async def replay(**kwargs):
            # Use real admission and the persisted request conflict; isolate
            # account revalidation and the runtime which must never re-enter.
            return await scheduled_claim(execution.scheduled_source_authorizer(
                kwargs["source_claim"], user=kwargs["user"], job_type=kwargs["job_type"],
                target_id=kwargs["target_id"], occurrence_key=kwargs["occurrence_key"],
            ))

        async def recover(token=source_token):
            return await execution.execute_automation_target(
                job_type="Sequence", target_id=job_id, user=principal,
                source_id=item_id, occurrence_key=occurrence,
                source_claim=ScheduledSourceClaim("queue", item_id, str(token)),
            )

        with monkeypatch.context() as patch:
            patch.setattr(execution, "_execute_automation_target", replay)
            patch.setattr(execution, "owned_execution_authorizer",
                          lambda user, *, context: _fixture_authorize_claim)
            patch.setattr(execution, "get_automation_repository", lambda: repo)
            with pytest.raises(TaskExecutionRequestConflict):
                await recover()  # consumed but still running
            assert await finish(str(attempt), status="Failed")
            recovered = await recover()
            assert recovered == {
                "target_type": "Job", "target_id": job_id, "execution_id": str(attempt),
                "status": "Failed", "recovered_terminal": True,
                "independently_verified": False,
            }
            with pytest.raises(ScheduledSourceClaimLost):
                await recover(uuid.uuid4())
            original = repo.read_scheduled_terminal_status

            async def expire_after_read(session, **kwargs):
                status = await original(session, **kwargs)
                assert status == "Failed"
                await session.execute(text("SELECT set_config('app.automation_worker', '1', true)"))
                await session.execute(text("""
                    UPDATE public.automation_queue_items
                    SET claim_expires_at=clock_timestamp()-interval '1 second'
                    WHERE item_id=:item_id
                """), {"item_id": item_id})
                await session.execute(text("SELECT set_config('app.automation_worker', '0', true)"))
                return status

            patch.setattr(repo, "read_scheduled_terminal_status", expire_after_read)
            with pytest.raises(ScheduledSourceClaimLost):
                await recover()
            # The injected expiry rolled back; the real terminal evidence and
            # consumed request are unchanged, so the owned retry can recover.
            patch.setattr(repo, "read_scheduled_terminal_status", original)
            assert await recover() == recovered

        assert await job_terminal() == "Failed"
        assert await job_terminal(actor=other) is None
        assert await job_terminal(execution_id=str(uuid.uuid4())) is None
        with pytest.raises(TaskExecutionRequestConflict):
            await scheduled_claim(guard)

        expired = str(uuid.uuid4())
        assert await claim(expired)
        assert await job_terminal() == "Failed"
        assert await finish(expired) is None

        assert await step(winner, 0, "dispatch") is False
        assert await step(expired, 0, "dispatch", actor=other) is False
        with pytest.raises(PermissionError):
            await step(expired, 0, "dispatch", authorizer=denied)
        with pytest.raises(ValueError, match="no durable dispatch"):
            await step(expired, 0, "observed")
        with pytest.raises(ValueError, match="Previous job step"):
            await step(expired, 1, "dispatch")
        assert await step(expired, 0, "dispatch")
        with pytest.raises(Exception):
            await step(expired, 0, "dispatch")
        assert await step(expired, 0, "observed")
        assert await step(expired, 1, "dispatch")
        await connection.execute("""
            UPDATE public.automation_jobs SET claim_expires_at=clock_timestamp()-interval '1 second'
            WHERE job_id=$1
        """, job_id)
        assert await finish(expired) is None
        assert await step(expired, 1, "observed") is False
        evidence = await repo.get_job_interruption_evidence(job_id, str(tenant), created_by=str(owner))
        assert evidence["state"] == "expired_unreconciled"
        assert evidence["coverage"] == "current_claim_only"
        assert evidence["independently_verified"] is False
        assert [item["state"] for item in evidence["steps"]] == [
            "runtime_completed", "dispatch_without_result",
        ]
        assert "claim_token" not in evidence
        assert await repo.get_job_interruption_evidence(job_id, str(tenant), created_by=str(other)) is None
        assert await repo.get_job_interruption_evidence(job_id, str(uuid.uuid4()), created_by=str(owner)) is None
        rows = await connection.fetch("""
            SELECT payload->'metadata'->>'event_type' AS event,
                   payload->'metadata'->>'step_index' AS step
            FROM public.outcome_records WHERE trajectory_id=$1
              AND payload->>'execution_id'=$2
            ORDER BY step, event
        """, f"job:{job_id}", expired)
        assert [(row["event"], row["step"]) for row in rows] == [
            ("automation.job.step.dispatch", "0"),
            ("automation.job.step.observed", "0"),
            ("automation.job.step.dispatch", "1"),
        ]
        assert await claim(str(uuid.uuid4())) is None
        assert await repo.renew_job_claim(
            job_id, str(tenant), created_by=str(owner), claim_token=expired,
            lease_seconds=60, authorize_claim=_fixture_authorize_claim,
        ) is False
        await connection.execute("""
            UPDATE public.automation_jobs SET claim_token=NULL, claim_expires_at=NULL
            WHERE job_id=$1
        """, job_id)
        assert await claim(str(uuid.uuid4())) is None
        assert await repo.delete_job(job_id, str(tenant), created_by=str(owner)) is False
        legacy = await repo.get_job_interruption_evidence(job_id, str(tenant), created_by=str(owner))
        assert legacy["state"] == "legacy_unreconciled"
        assert legacy["coverage"] == "unavailable" and legacy["steps"] == []
        # Legacy Running cannot be abandoned using a previous claim revision.
        async def abandon(revision, *, actor=owner, authorizer=_fixture_authorize_claim):
            return await repo.abandon_interrupted_job(
                job_id, str(tenant), created_by=str(actor), expected_revision=revision,
                authorize_reconciliation=authorizer,
            )
        revision = evidence["reconciliation_revision"]
        assert await abandon(revision) is None
        # Restore the known expired claim for the isolated reconciliation proof.
        await connection.execute("""
            UPDATE public.automation_jobs
            SET claim_token=$2, claim_expires_at=clock_timestamp()-interval '1 second'
            WHERE job_id=$1
        """, job_id, uuid.UUID(expired))
        snapshot = await repo.get_job_interruption_evidence(job_id, str(tenant), created_by=str(owner))
        revision = snapshot["reconciliation_revision"]
        assert await abandon("0" * 64) is None
        assert await abandon(revision, actor=other) is None
        with pytest.raises(PermissionError):
            await abandon(revision, authorizer=denied)
        await connection.execute("""
            ALTER TABLE public.outcome_records ADD CONSTRAINT reject_abandonment
            CHECK (payload->'metadata'->>'event_type' <> 'automation.job.interruption_abandoned') NOT VALID
        """)
        with pytest.raises(Exception):
            await abandon(revision)
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Running"
        await connection.execute("ALTER TABLE public.outcome_records DROP CONSTRAINT reject_abandonment")
        decisions = await asyncio.gather(abandon(revision), abandon(revision))
        assert sum(isinstance(value, dict) for value in decisions) == 1
        assert (await repo.get_job(job_id, str(tenant), created_by=str(owner)))["status"] == "Abandoned"
        archived = await repo.get_job_interruption_evidence(job_id, str(tenant), created_by=str(owner))
        assert archived["state"] == "abandoned" and archived["coverage"] == "abandoned_attempt"
        assert archived["steps"] == evidence["steps"]
        assert archived["reconciliation_revision"] is None
        assert await claim(str(uuid.uuid4())) is None
        assert await finish(expired) is None
        assert await repo.delete_job(job_id, str(tenant), created_by=str(owner)) is False
        assert await connection.fetchval("""
            SELECT count(*) FROM public.outcome_records
            WHERE payload->'metadata'->>'event_type' = 'automation.job.interruption_abandoned'
        """) == 1
    finally:
        try:
            if created:
                await connection.execute("DROP TABLE public.automation_jobs")
            for table in reversed(receipt_tables):
                await connection.execute(f"DROP TABLE public.{table}")
        finally:
            await connection.close()


async def test_live_postgres_legacy_job_reference_recovery():
    """Recover only an explicit owner-reviewed revision, without changing history."""
    import asyncpg

    from ai_karen_engine.services.job_service import JobService
    from ai_karen_engine.persistence.postgres import get_postgres_engine

    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    repo = SqlAutomationRepository()
    tenant, owner, other = (uuid.uuid4() for _ in range(3))
    tables = ("automation_jobs", "automation_tasks", "automation_cron_jobs")
    created = []
    original = [
        {"name": "Old step", "primaryAgent": "Configured Agent", "instructions": "Original instructions"},
        {"task_id": "existing", "instructions": "existing override"},
    ]
    mapping = {"0": {"task_id": "selected", "keep_instructions": True}}
    try:
        for table in tables:
            assert await connection.fetchval("SELECT to_regclass($1) IS NULL", f"public.{table}")
        await connection.execute("""
            CREATE TABLE public.automation_jobs (
                job_id text PRIMARY KEY, tenant_id uuid NOT NULL, created_by uuid NOT NULL,
                name text NOT NULL, description text NOT NULL, tasks jsonb NOT NULL,
                trigger text NOT NULL DEFAULT 'Manual Run', status varchar(32) NOT NULL,
                last_results jsonb NOT NULL, last_run_at timestamptz, last_error text,
                created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now(),
                CONSTRAINT automation_jobs_status_check CHECK (status IN ('Pending', 'Running', 'Success', 'Failed'))
            )
        """)
        created.append("automation_jobs")
        await connection.execute("""
            CREATE TABLE public.automation_tasks (
                task_id text PRIMARY KEY, tenant_id uuid NOT NULL, created_by uuid NOT NULL,
                name text NOT NULL DEFAULT 'Task', description text NOT NULL DEFAULT 'Description',
                primary_agent text NOT NULL DEFAULT 'research',
                primary_agent_instructions text NOT NULL DEFAULT 'Saved instructions',
                task_type text NOT NULL DEFAULT 'general_task', sub_agents jsonb NOT NULL DEFAULT '[]',
                acceptance_criteria text NOT NULL DEFAULT '', verification_contract jsonb NOT NULL DEFAULT '{}',
                status text NOT NULL DEFAULT 'Pending', created_at timestamptz DEFAULT now(),
                updated_at timestamptz DEFAULT now()
            )
        """)
        created.append("automation_tasks")
        await connection.execute("""
            CREATE TABLE public.automation_cron_jobs (
                cron_id text PRIMARY KEY, tenant_id uuid NOT NULL, created_by uuid NOT NULL,
                target_id text NOT NULL, job_type text NOT NULL, enabled boolean NOT NULL,
                claim_token uuid
            )
        """)
        created.append("automation_cron_jobs")
        root = Path(__file__).resolve().parents[2] / "supabase/migrations"
        for migration in (
            "20261203020000_82_automation_job_fenced_claims.sql",
            "20261203040000_84_automation_job_abandonment.sql",
            "20261220010000_91_automation_job_reference_recovery.sql",
        ):
            await connection.execute((root / migration).read_text(encoding="utf-8"))
        # The preceding proof dropped/recreated this physical table. Asyncpg's
        # pooled SELECT * plans can retain the previous result-column shape.
        # Reconnect the disposable test pool after DDL, as an offline upgrade
        # also restarts admission before using the migrated schema.
        await get_postgres_engine().async_engine.dispose()
        await connection.execute("""
            INSERT INTO public.automation_jobs
                (job_id, tenant_id, created_by, name, description, tasks, status, last_results, last_error, last_run_at)
            VALUES ('legacy', $1, $2, 'Legacy', 'Owned', $3::jsonb, 'Failed',
                    '[{"old":"result"}]', 'historic error', now())
        """, tenant, owner, json.dumps(original))
        await connection.execute("""
            INSERT INTO public.automation_tasks (task_id, tenant_id, created_by)
            VALUES ('selected', $1, $2), ('existing', $1, $2), ('foreign', $1, $3)
        """, tenant, owner, other)

        async def recover(*, actor=owner, scope=tenant, decisions=mapping, revision=None,
                          authorizer=_fixture_authorize_claim):
            return await repo.recover_legacy_job_references(
                "legacy", str(scope), created_by=str(actor), mapping=decisions,
                expected_revision=revision, authorize_recovery=authorizer,
                validate_task=JobService._validate_unattended_step,
            )

        async def denied(session):
            assert session.in_transaction()
            raise PermissionError("revoked")

        before = await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id='legacy'")
        with pytest.raises(PermissionError):
            await recover(authorizer=denied)
        with pytest.raises(ValueError, match="Owned job not found"):
            await recover(actor=other)
        with pytest.raises(ValueError, match="Owned job not found"):
            await recover(scope=uuid.uuid4())
        with pytest.raises(ValueError, match="Saved task unavailable"):
            await recover(decisions={"0": {"task_id": "foreign", "keep_instructions": False}})
        with pytest.raises(ValueError, match="Missing explicit mapping"):
            await recover(decisions={})
        with pytest.raises(ValueError, match="exactly the inline"):
            await recover(decisions={**mapping, "1": mapping["0"]})
        await connection.execute("""
            INSERT INTO public.automation_cron_jobs VALUES ('schedule', $1, $2, 'legacy', 'Sequence', true, NULL)
        """, tenant, owner)
        with pytest.raises(ValueError, match="Disable and drain"):
            await recover()
        await connection.execute("UPDATE public.automation_cron_jobs SET enabled=false, claim_token=$1", uuid.uuid4())
        with pytest.raises(ValueError, match="Disable and drain"):
            await recover()
        await connection.execute("UPDATE public.automation_cron_jobs SET claim_token=NULL")
        plan = await recover()
        assert plan["status"] == "planned"
        assert plan["references"] == [
            {"index": 0, "task_id": "selected", "has_instruction_override": True},
            {"index": 1, "task_id": "existing", "has_instruction_override": True},
        ]
        assert await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id='legacy'") == before
        assert "Original instructions" not in json.dumps(plan)
        await connection.execute("UPDATE public.automation_tasks SET primary_agent_instructions='Edited' WHERE task_id='selected'")
        with pytest.raises(ValueError, match="plan changed"):
            await recover(revision=plan["plan_revision"])
        await connection.execute("UPDATE public.automation_tasks SET acceptance_criteria='Human approval' WHERE task_id='selected'")
        from ai_karen_engine.services.job_service import JobReviewRequired
        with pytest.raises(JobReviewRequired):
            await recover()
        await connection.execute("UPDATE public.automation_tasks SET acceptance_criteria='' WHERE task_id='selected'")
        plan = await recover()
        no_override = await recover(decisions={"0": {"task_id": "selected", "keep_instructions": False}})
        assert no_override["plan_revision"] != plan["plan_revision"]
        assert no_override["references"][0]["has_instruction_override"] is False
        await connection.execute("UPDATE public.automation_jobs SET tasks=$1::jsonb",
                                 json.dumps([{**original[0], "instructions": "Edited inline"}, original[1]]))
        with pytest.raises(ValueError, match="plan changed"):
            await recover(revision=plan["plan_revision"])
        await connection.execute("UPDATE public.automation_jobs SET tasks=$1::jsonb", json.dumps(original))
        await connection.execute("UPDATE public.automation_jobs SET status='Abandoned', abandoned_execution_id=$1",
                                 uuid.uuid4())
        with pytest.raises(ValueError, match="unreconciled"):
            await recover(revision=plan["plan_revision"])
        await connection.execute("UPDATE public.automation_jobs SET abandoned_execution_id=NULL, status='Running'")
        with pytest.raises(ValueError, match="unreconciled"):
            await recover(revision=plan["plan_revision"])
        await connection.execute("UPDATE public.automation_jobs SET status='Failed'")
        await connection.execute("ALTER TABLE public.automation_jobs ADD CONSTRAINT reject_recovery CHECK (legacy_reference_recovery IS NULL)")
        with pytest.raises(Exception, match="reject_recovery"):
            await recover(revision=plan["plan_revision"])
        assert await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id='legacy'") == before
        await connection.execute("ALTER TABLE public.automation_jobs DROP CONSTRAINT reject_recovery")
        applied = await recover(revision=plan["plan_revision"])
        assert applied["status"] == "recovered"
        after = await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id='legacy'")
        expected = [{"task_id": "selected", "instructions": "Original instructions"}, original[1]]
        assert json.loads(after["tasks"]) == expected
        archive = json.loads(after["legacy_reference_recovery"])
        assert archive["source_steps"] == original
        assert archive["replacement_steps"] == expected
        assert archive["plan_revision"] == plan["plan_revision"]
        for key in before.keys():
            if key not in {"tasks", "legacy_reference_recovery", "updated_at"}:
                assert before[key] == after[key], key
        assert (await recover(revision=plan["plan_revision"]))["status"] == "already_recovered"
        with pytest.raises(ValueError, match="different decision"):
            await recover(decisions={"0": {"task_id": "selected", "keep_instructions": False}},
                          revision=plan["plan_revision"])
        assert await connection.fetchrow("SELECT * FROM public.automation_jobs WHERE job_id='legacy'") == after
        assert "legacy_reference_recovery" not in await repo.get_job("legacy", str(tenant), created_by=str(owner))
    finally:
        # Retire the fixture's pooled prepared statements before dropping the
        # tables. Only ever drop tables created by this disposable CI fixture.
        if created:
            await get_postgres_engine().async_engine.dispose()
        for table in reversed(created):
            await connection.execute(f"DROP TABLE public.{table}")
        await connection.close()


async def test_job_step_journal_admits_only_the_declared_conditional_branch():
    """The dispatch fence must accept the saved alternate and reject every other reference."""
    import asyncpg

    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    repo = SqlAutomationRepository()
    tenant, owner = uuid.uuid4(), uuid.uuid4()
    claim, second_claim = str(uuid.uuid4()), str(uuid.uuid4())
    conditional_job = f"job-cond-{uuid.uuid4().hex}"
    null_condition_job = f"job-null-{uuid.uuid4().hex}"
    created = False
    try:
        if await connection.fetchval("""
            SELECT to_regclass('public.automation_jobs') IS NOT NULL
                OR to_regclass('public.outcome_records') IS NOT NULL
        """):
            pytest.skip("Refusing destructive DDL on existing job schema")
        await connection.execute("""
            CREATE TABLE public.automation_jobs (
                job_id text PRIMARY KEY,
                tenant_id uuid NOT NULL,
                created_by uuid NOT NULL,
                tasks jsonb NOT NULL,
                status varchar(32) NOT NULL,
                claim_token uuid,
                claim_expires_at timestamptz
            )
        """)
        await connection.execute("""
            CREATE TABLE public.outcome_records (
                outcome_id text PRIMARY KEY, trajectory_id text,
                decision_observation_id text, request_id text, correlation_id text,
                message_id text, conversation_id text, session_id text,
                tenant_id uuid NOT NULL, user_id uuid, source text NOT NULL,
                recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(), payload jsonb NOT NULL
            )
        """)
        created = True

        async def add_job(job_id, token, tasks):
            await connection.execute("""
                INSERT INTO public.automation_jobs
                (job_id, tenant_id, created_by, tasks, status, claim_token, claim_expires_at)
                VALUES ($1, $2, $3, $4::jsonb, 'Running', $5::uuid,
                        clock_timestamp() + interval '60 seconds')
            """, job_id, tenant, owner, json.dumps(tasks), token)

        no_verification = {"status": "not_configured", "independently_verified": False}

        async def step(job_id, token, index, phase, task_id):
            evidence = (
                {"authorize_start": _fixture_authorize_claim}
                if phase == "dispatch" else {
                    "runtime_status": "ok", "runtime_completed": True,
                    "machine_verification": no_verification,
                }
            )
            return await repo.record_job_step(
                job_id, str(tenant), created_by=str(owner), claim_token=token,
                step_index=index, phase=phase, task_definition_id=task_id, **evidence,
            )

        await add_job(conditional_job, claim, [
            {"task_id": "task-source"},
            {
                "task_id": "task-primary",
                "when": {"source_step": 0, "field": "ready", "equals": True},
                "else_task_id": "task-alt",
            },
        ])
        assert await step(conditional_job, claim, 0, "dispatch", "task-source")
        assert await step(conditional_job, claim, 0, "observed", "task-source")
        # The alternate declared on the conditional step is a journaled identity.
        assert await step(conditional_job, claim, 1, "dispatch", "task-alt")
        assert await step(conditional_job, claim, 1, "observed", "task-alt")
        with pytest.raises(ValueError, match="reference changed"):
            await step(conditional_job, claim, 1, "dispatch", "task-unlisted")
        # An unconditional step has no alternate identity, even for the same job.
        with pytest.raises(ValueError, match="reference changed"):
            await step(conditional_job, claim, 0, "dispatch", "task-alt")

        # A null "when" is not a conditional step; its stale alternate must not match.
        await add_job(null_condition_job, second_claim, [
            {"task_id": "task-source"},
            {"task_id": "task-primary", "when": None, "else_task_id": "task-alt"},
        ])
        assert await step(null_condition_job, second_claim, 0, "dispatch", "task-source")
        assert await step(null_condition_job, second_claim, 0, "observed", "task-source")
        with pytest.raises(ValueError, match="reference changed"):
            await step(null_condition_job, second_claim, 1, "dispatch", "task-alt")
    finally:
        if created:
            from ai_karen_engine.persistence.postgres import get_postgres_engine
            await get_postgres_engine().async_engine.dispose()
            await connection.execute(
                "DROP TABLE IF EXISTS public.outcome_records, public.automation_jobs"
            )
        await connection.close()
