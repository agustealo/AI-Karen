"""Real PostgreSQL draft CAS and artifact ownership proof on disposable CI DB."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import socket
import sys
from threading import Event
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import uvicorn
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ai_karen_engine.auth import auth_service
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.services.auth.auth_service import AuthService
from ai_karen_engine.services.auth.config import AuthConfig, Environment
from ai_karen_engine.database.models import AuthSession, AuthUser, Base, Tenant
from ai_karen_engine.core.runtime.chat_runtime import AttachmentAdmissionDenied, ChatRuntime
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext, ChatExecutionRequest
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
)
from ai_karen_engine.core.runtime.owned_history_projection import (
    UnreplayableHistory, project_owned_history,
)
from ai_karen_engine.services.response.response_contracts import ResponseContract
from ai_karen_engine.services.response.response_validator import ResponseValidator
from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter
from ai_karen_engine.core.runtime.policy.runtime_policy import (
    PolicyEvaluationRequest,
    RuntimePolicyEnforcer,
)
from ai_karen_engine.persistence.repositories import chat_run_repository
from ai_karen_engine.services.database.repositories.artifact_store import VerifiedArtifactText
from ai_karen_engine.services.database.repositories.conversation_repository import (
    COMPLETED_ATTACHMENT_RECEIPT_KEY,
    Message,
    build_completed_attachment_receipt,
    canonical_message_digest,
    draft_attachment_selection_digest,
)
from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
    PostgresConversationRepository,
)


@pytest.mark.asyncio
async def test_attachment_draft_atomic_cas_and_owner_scope(monkeypatch, tmp_path):
    await _exercise_attachment_draft(monkeypatch, tmp_path)


@pytest.mark.asyncio
async def test_attachment_draft_live_private_storage(monkeypatch, tmp_path):
    """Opt-in: read a preseeded synthetic object; never mutate remote Storage."""
    if os.getenv("KAREN_TEST_CHAT_LIVE_STORAGE") != "1":
        pytest.skip("Requires explicit live chat Storage acceptance opt-in")
    if os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") != "1":
        pytest.fail("Live chat Storage requires disposable PostgreSQL")
    # Pytest's default prepend import mode exposes the adjacent test module.
    # Reuse the existing guarded local/hosted target verification unchanged.
    from test_live_code_artifact_revocation_postgres import _live_storage_target

    origin = _live_storage_target()
    fixture_ids = []
    for name in ("KAREN_TEST_CHAT_LIVE_TENANT_ID", "KAREN_TEST_CHAT_LIVE_ARTIFACT_ID"):
        value = os.getenv(name, "")
        try:
            if str(UUID(value)) != value:
                raise ValueError("noncanonical")
        except (ValueError, TypeError, AttributeError):
            pytest.fail(f"Invalid synthetic Storage fixture identifier: {name}")
        fixture_ids.append(value)
    if len(set(fixture_ids)) != 2:
        pytest.fail("Synthetic Storage fixture identifiers must be distinct")
    await _exercise_attachment_draft(
        monkeypatch, tmp_path, live_storage=(origin, *fixture_ids),
    )


async def _exercise_attachment_draft(monkeypatch, tmp_path, *, live_storage=None):
    if os.getenv("KAREN_TEST_DISPOSABLE_DATABASE") != "1":
        pytest.skip("Requires explicit disposable PostgreSQL opt-in")
    dsn = os.environ["CHAT_TEST_DATABASE_URL"]
    parsed = urlparse(dsn)
    if (
        parsed.scheme != "postgresql+asyncpg"
        or parsed.hostname not in ("127.0.0.1", "localhost")
        or parsed.port != 5432
        or parsed.path != "/ai_karen"
        or parsed.query or parsed.fragment
    ):
        raise ValueError("Refusing non-disposable database")
    # Separate database within the disposable CI cluster; no existing tables
    # are dropped or replaced, and the actual draft migrations are applied.
    db_name = "draft_proof_" + uuid4().hex
    admin = create_async_engine(dsn, isolation_level="AUTOCOMMIT")
    engine = None
    created = False
    live_platform = None
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        created = True
        from sqlalchemy.engine import make_url
        engine = create_async_engine(make_url(dsn).set(database=db_name))
        root = Path(__file__).resolve().parents[2]
        migrations = root / "supabase/migrations"
        async with engine.begin() as conn:
            # Reuse canonical ORM authentication tables in the disposable DB.
            await conn.run_sync(lambda sync: Base.metadata.create_all(
                sync, tables=[Tenant.__table__, AuthUser.__table__, AuthSession.__table__],
            ))
            for sql in (
                """CREATE TABLE public.conversations (
                    conversation_id uuid PRIMARY KEY, tenant_id uuid NOT NULL,
                    user_id uuid NOT NULL,
                    session_id text, title text, is_active boolean DEFAULT true,
                    summary text, tags text[] DEFAULT '{}',
                    created_at timestamptz DEFAULT NOW(), updated_at timestamptz DEFAULT NOW(),
                    conversation_metadata jsonb NOT NULL DEFAULT '{}'::jsonb
                )""",
                """CREATE TABLE public.messages (
                    message_id uuid PRIMARY KEY,
                    conversation_id uuid NOT NULL REFERENCES public.conversations(conversation_id),
                    role text NOT NULL, content text NOT NULL,
                    message_metadata jsonb NOT NULL, created_at timestamptz NOT NULL
                )""",
                """CREATE TABLE public.files (
                    file_id text PRIMARY KEY, tenant_id text NOT NULL,
                    owner_user_id uuid NOT NULL, sha256 text NOT NULL,
                    deleted_at timestamp, name text, mime_type text,
                    bytes integer, storage_uri text
                )""",
            ):
                await conn.execute(text(sql))
        # Execute migration scripts through asyncpg because each contains
        # multiple SQL statements and its own transaction boundary.
        async with engine.connect() as conn:
            raw = await conn.get_raw_connection()
            for name in (
                "20261026010000_47_conversation_composer_drafts.sql",
                "20261124010000_73_composer_draft_attachment_references.sql",
                "20261025020000_43_runtime_chat_run_ledger.sql",
                "20261025030000_44_runtime_chat_replay_identity.sql",
                "20261025040000_45_runtime_chat_replay_digest.sql",
                "20261125010000_74_runtime_chat_single_active_run.sql",
                "20261125020000_75_runtime_chat_submission_identity.sql",
                "20261125030000_76_runtime_chat_unresolved_run.sql",
                "20261128010000_79_runtime_chat_retry_receipt.sql",
                "20261215020000_89_runtime_chat_model_connection.sql",
            ):
                await raw.driver_connection.execute(
                    (migrations / name).read_text(encoding="utf-8")
                )
        tenant, other_tenant, owner, other_owner, conversation = [
            str(uuid4()) for _ in range(5)
        ]
        if live_storage is not None:
            tenant = live_storage[1]
        source, foreign, archived, cross_tenant = [str(uuid4()) for _ in range(4)]
        digest = "a" * 64
        ref = {"source_id": source, "revision": digest}
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory.begin() as session:
            for tid in (tenant, other_tenant):
                session.add(Tenant(
                    id=UUID(tid), name="Draft proof tenant",
                    slug=f"draft-{tid}", is_active=True,
                ))
            await session.flush()
            for uid in (owner, other_owner):
                session.add(AuthUser(
                    user_id=UUID(uid), tenant_id=UUID(tenant),
                    email=f"{uid}@example.invalid", username=f"draft-{uid}",
                    full_name="Draft proof", password_hash="not-used-for-bearer-session",
                    roles=["admin"], preferences={}, is_verified=True, is_active=True,
                ))
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO conversations (conversation_id, tenant_id, user_id) VALUES (CAST(:c AS uuid), CAST(:t AS uuid), CAST(:u AS uuid))"
            ), {"c": conversation, "t": tenant, "u": owner})
            for sid, tid, uid in (
                (source, tenant, owner), (foreign, tenant, other_owner),
                (archived, tenant, owner), (cross_tenant, other_tenant, owner),
            ):
                await conn.execute(text(
                    "INSERT INTO files (file_id, tenant_id, owner_user_id, sha256, deleted_at) VALUES (:s, :t, CAST(:u AS uuid), :d, NULL)"
                ), {"s": sid, "t": tid, "u": uid, "d": digest})
            await conn.execute(text("UPDATE files SET deleted_at = NOW() WHERE file_id = :s"), {"s": archived})
        repo = PostgresConversationRepository(factory)

        @asynccontextmanager
        async def real_scope(tenant_id, *, user_id):
            async with factory() as session:
                async with session.begin():
                    await session.execute(
                        text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                        {"tenant": tenant_id},
                    )
                    await session.execute(
                        text("SELECT set_config('app.current_user_id', :owner, true)"),
                        {"owner": user_id},
                    )
                    yield session

        monkeypatch.setattr(chat_run_repository, "async_transaction_scope", real_scope)
        monkeypatch.setattr(
            chat_run_repository.SqlChatRunRepository, "_attention_enabled",
            staticmethod(lambda: False),
        )
        runs = chat_run_repository.SqlChatRunRepository()

        # Independent text-only conversation; real committed retry evidence.
        connection_thread = str(uuid4())
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO conversations (conversation_id, tenant_id, user_id) "
                "VALUES (CAST(:c AS uuid), CAST(:t AS uuid), CAST(:u AS uuid))"
            ), {"c": connection_thread, "t": tenant, "u": owner})
        selection = chat_run_repository.ChatRunModelSelection("personal", "openai", "m1", uuid4())
        assert (await repo.put_composer_draft(
            connection_thread, tenant, user_id=owner, content="bound text", expected_revision=0,
        )).success

        async def connection_admit(run_id, revision, chosen):
            return await runs.admit(
                tenant_id=tenant, user_id=owner, conversation_id=connection_thread,
                transport_run_id=run_id, request_id=run_id, correlation_id=run_id,
                submission_id=f"draft-v1-{revision}", submitted_text="bound text",
                model_selection=chosen,
            )

        async def observe_connection(revision, *, principal=owner, tenant_scope=tenant):
            return await runs.read_submission_model_connection(
                tenant_id=tenant_scope, user_id=principal,
                conversation_id=connection_thread, submission_id=f"draft-v1-{revision}",
            )

        assert await observe_connection(1) == ("not_admitted", None, None)
        original = await connection_admit("connection-original", 1, selection)
        assert original is not None and original.model_selection == selection
        assert await observe_connection(1) == ("admitted", "draft-v1-1", selection)
        assert await observe_connection(2) == ("not_admitted", None, None)
        assert await runs.finish(original, status="failed", error_code="CHAT_TEST_TERMINAL")
        assert await runs.advance_failed_draft_revision(
            tenant_id=tenant, user_id=owner, conversation_id=connection_thread,
            submission_id=original.submission_id, submitted_text="bound text", attachment_references=[],
        ) == 2
        # The same read path used by the authenticated recovery coordinator
        # must observe the exact committed predecessor, not any foreign row.
        assert await observe_connection(2) == ("prepared_retry", "draft-v1-1", selection)
        for principal, tenant_scope in ((other_owner, tenant), (owner, other_tenant)):
            assert await observe_connection(2, principal=principal, tenant_scope=tenant_scope) == (
                "not_admitted", None, None,
            )

        for index, changed in enumerate((
            None,
            chat_run_repository.ChatRunModelSelection("shared", "openai", "m1"),
            chat_run_repository.ChatRunModelSelection("personal", "other", "m1", selection.credential_id),
            chat_run_repository.ChatRunModelSelection("personal", "openai", "m2", selection.credential_id),
            chat_run_repository.ChatRunModelSelection("personal", "openai", "m1", uuid4()),
        )):
            with pytest.raises(chat_run_repository.DraftSubmissionConflict, match="model_selection_conflict"):
                await connection_admit(f"connection-mismatch-{index}", 2, changed)
        assert await observe_connection(2) == ("prepared_retry", "draft-v1-1", selection)
        successor = await connection_admit("connection-successor", 2, selection)
        assert successor is not None and successor.model_selection == selection
        assert await observe_connection(2) == ("admitted", "draft-v1-2", selection)
        assert await observe_connection(3) == ("not_admitted", None, None)
        assert await connection_admit("connection-duplicate", 2, selection) is None
        async with real_scope(tenant, user_id=owner) as session:
            records = (await session.execute(text("""
                SELECT model_connection_selection FROM public.runtime_chat_runs
                WHERE conversation_id = CAST(:conversation AS uuid)
                ORDER BY created_at
            """), {"conversation": connection_thread})).scalars().all()
            import json
            assert records == [json.loads(selection.to_json()), json.loads(selection.to_json())]
        assert await runs.finish(successor, status="cancelled")

        async def admit(run_id, revision, refs, content="draft", *, principal=owner):
            return await runs.admit(
                tenant_id=tenant, user_id=principal, conversation_id=conversation,
                transport_run_id=run_id, request_id=run_id, correlation_id=run_id,
                submission_id=f"draft-v2-{revision}-" + draft_attachment_selection_digest(refs),
                submitted_text=content, submitted_attachment_references=refs,
            )

        async def count_runs(run_id, *, principal=owner):
            async with real_scope(tenant, user_id=principal) as session:
                return (await session.execute(
                    text("SELECT count(*) FROM public.runtime_chat_runs WHERE transport_run_id = :run"),
                    {"run": run_id},
                )).scalar_one()

        async def write(revision, refs, content="draft"):
            return await repo.put_composer_draft_with_attachments(
                conversation, tenant, user_id=owner, content=content,
                expected_revision=revision, attachment_references=refs,
            )

        initial = await repo.get_composer_draft_with_attachments(conversation, tenant, user_id=owner)
        assert initial.success and initial.data == {"text": "", "revision": 0, "attachment_references": []}
        for sid in (foreign, archived, cross_tenant, str(uuid4())):
            denied = await write(0, [{"source_id": sid, "revision": digest}])
            assert not denied.success and denied.error == "composer_attachment_unavailable"
        assert not (await write(0, [{**ref, "revision": "b" * 64}])).success
        assert not (await write(0, [ref, ref])).success
        saved = await write(0, [ref])
        assert saved.success and saved.data == {"text": "draft", "revision": 1, "attachment_references": [ref]}
        # A persisted selection is not an admitted chat run. Until the
        # attachment-aware execution contract is wired, even the exact
        # submitted revision and text must fail the text-only run fence.
        async with async_sessionmaker(engine)() as session:
            async with session.begin():
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                    {"tenant": tenant},
                )
                await session.execute(
                    text("SELECT set_config('app.current_user_id', :owner, true)"),
                    {"owner": owner},
                )
                assert not await repo.lock_matching_submission_draft(
                    session, tenant_id=tenant, user_id=owner,
                    conversation_id=conversation, revision=1, submitted_text="draft",
                )
        # Use a digest that matches the submitted hints but not the persisted
        # selection, so the actual SQL lock (not the hash check) rejects it.
        for run_id, revision, refs, content, principal in (
            ("substitution", 1, [{**ref, "revision": "b" * 64}], "draft", owner),
            ("stale", 2, [ref], "draft", owner),
            ("wrong-text", 1, [ref], "different", owner),
            ("foreign-owner", 1, [ref], "draft", other_owner),
        ):
            with pytest.raises(chat_run_repository.DraftSubmissionConflict):
                await admit(run_id, revision, refs, content, principal=principal)
            assert await count_runs(run_id, principal=principal) == 0

        lease = await admit("first", 1, [ref])
        assert lease is not None
        assert await count_runs("first") == 1
        assert await admit("duplicate", 1, [ref]) is None
        assert await runs.finish(lease, status="failed", error_code="CHAT_TEST_TERMINAL")
        assert await admit("failed-replay", 1, [ref]) is None
        assert await count_runs("failed-replay") == 0
        retained = await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )
        assert retained.success and retained.data == saved.data
        assert not (await repo.get_composer_draft(conversation, tenant, user_id=owner)).success
        assert not (await repo.put_composer_draft(
            conversation, tenant, user_id=owner, content="legacy", expected_revision=1,
        )).success
        assert not (await repo.get_composer_draft_with_attachments(conversation, tenant, user_id=other_owner)).success
        assert not (await repo.get_composer_draft_with_attachments(conversation, other_tenant, user_id=owner)).success
        assert not (await write(0, [], "stale")).success
        results = await asyncio.gather(write(1, [ref], "left"), write(1, [ref], "right"))
        assert sum(result.success for result in results) == 1
        current = await repo.get_composer_draft_with_attachments(conversation, tenant, user_id=owner)
        assert current.success and current.data["revision"] == 2
        assert current.data["attachment_references"] == [ref]
        assert current.data["text"] in {"left", "right"}
        in_flight = await admit("second", 2, [ref], current.data["text"])
        assert in_flight is not None
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE files SET deleted_at = NOW() WHERE file_id = :s"), {"s": source})
        assert not (await write(2, [ref])).success
        cleared = await write(2, [], "cleared")
        assert cleared.success and cleared.data["revision"] == 3
        # A newer CAS edit while the admitted run is live must survive stop.
        assert await runs.finish(in_flight, status="cancelled")
        assert await admit("cancelled-replay", 2, [ref], current.data["text"]) is None
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == cleared.data
        legacy = await repo.get_composer_draft(conversation, tenant, user_id=owner)
        assert legacy.success and legacy.data == {"text": "cleared", "revision": 3}
        # Removing the selection through the canonical CAS makes only the
        # new text-only revision eligible; the previously attached revision
        # cannot be replayed as an ordinary chat submission.
        async with async_sessionmaker(engine)() as session:
            async with session.begin():
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                    {"tenant": tenant},
                )
                await session.execute(
                    text("SELECT set_config('app.current_user_id', :owner, true)"),
                    {"owner": owner},
                )
                for revision, submitted_text, expected in (
                    (1, "draft", False),
                    (2, current.data["text"], False),
                    # Matching current text isolates the stale revision fence.
                    (1, "cleared", False),
                    (2, "cleared", False),
                    (3, "different text", False),
                    (3, "cleared", True),
                ):
                    assert await repo.lock_matching_submission_draft(
                        session, tenant_id=tenant, user_id=owner,
                        conversation_id=conversation, revision=revision,
                        submitted_text=submitted_text,
                    ) is expected

        # Completion proof: real PostgreSQL transactions, actual context/policy
        # and issuer binding, with controlled account and verified text fixtures.
        # No live authentication, Storage download or model inference is claimed.
        body = "Controlled private document."
        active_ref = {
            "source_id": live_storage[2] if live_storage else str(uuid4()),
            "revision": hashlib.sha256(body.encode()).hexdigest(),
        }
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO files (file_id, tenant_id, owner_user_id, sha256, deleted_at) VALUES (:s, :t, CAST(:u AS uuid), :d, NULL)"
            ), {"s": active_ref["source_id"], "t": tenant, "u": owner, "d": active_ref["revision"]})
        issuer = object.__new__(AuthService)
        issuer._runtime_witness_key = secrets.token_bytes(32)
        account = SimpleNamespace(
            id=owner, tenant_id=tenant, status="active", is_verified=True, roles=["admin"],
        )
        issuer.revalidate_session_identity = AsyncMock(return_value=account)
        issuer.revalidate_issued_session_in_transaction = AsyncMock(return_value=account)
        monkeypatch.setattr(auth_service, "get_auth_service", AsyncMock(return_value=issuer))

        async def private_context(run, *, document_auth=None, bearer=None, unbound=False):
            ctx = ChatExecutionContext(
                user_id=owner, tenant_id=tenant, conversation_id=conversation,
                session_id="completion-proof", request_id=run.request_id,
                correlation_id=run.correlation_id,
                roles=["admin"] if document_auth else [],
                permissions=["data:read"],
                authenticated_user=UserData(
                    user_id=owner, tenant_id=tenant, is_active=True, is_verified=True,
                    roles=["admin"] if document_auth else [],
                    permissions=["data:read"],
                ),
            )
            principal = ctx.authenticated_user
            if document_auth is None:
                witness = issuer._issue_session_witness(
                    session_id=str(uuid4()), user_id=owner, tenant_id=tenant,
                    access_token_digest="a" * 64,
                )
                witness_issuer = issuer
            else:
                account, witness = await document_auth.validate_session_with_witness(bearer)
                assert account is not None and witness is not None
                assert account.id == owner and account.tenant_id == tenant
                assert account.roles == principal.roles
                witness_issuer = document_auth
            assert witness_issuer.bind_issued_session_principal(witness, principal)
            principal._runtime_session_witness = (principal, witness)
            if unbound:
                assert document_auth is not None
                return ctx
            policy = RuntimePolicyEnforcer()
            decision = await policy.evaluate(PolicyEvaluationRequest(
                user_id=owner, tenant_id=tenant, session_id=ctx.session_id,
                correlation_id=ctx.correlation_id,
                action="content-intelligence" if document_auth else "general_assist",
                roles=list(ctx.roles), permissions=["data:read"],
                requested_capabilities=(
                    ["content-intelligence", "data:read"] if document_auth else ["data:read"]
                ),
                attachment_references=[active_ref], max_model_calls=0 if document_auth else 2,
                **({
                    "document_operation": {"operation": "search", "query": "private"},
                    "execution_topology": {"plugin_candidates": ["content-intelligence"]},
                } if document_auth else {}),
            ))
            assert decision.allowed
            policy.bind_chat_model_policy(context=ctx, decision=decision)
            plan = decision.to_authorized_plan()
            plan.resource_scope["attachment_references"] = [
                dict(item) for item in decision.runtime_constraints["attachment_references"]
            ]
            meter = ExecutionBudgetMeter(plan.budget)
            ctx.bind_runtime_model_authority(plan, meter)
            meter.start()
            ctx.bind_runtime_attachment_scope(plan, meter, [active_ref])
            await ctx.revalidate_runtime_attachment_session()
            if document_auth is not None:
                return ctx  # Real runtime admission binds document evidence below.
            ctx.bind_runtime_attachment_documents(
                plan, meter, [VerifiedArtifactText(
                    artifact_id=active_ref["source_id"],
                    tenant_id=tenant,
                    user_id=owner,
                    filename="controlled.txt",
                    mime_type="text/plain",
                    sha256=active_ref["revision"],
                    text=body,
                )],
            )
            return ctx

        def pair(run, content):
            messages = [
                Message(
                    id=str(uuid4()), conversation_id=conversation, tenant_id=tenant,
                    role=role, content=value, metadata={
                        "source": "chat_runtime", "transcript_actor": role,
                        "authorized_user_id": owner, "request_id": run.request_id,
                        "correlation_id": run.correlation_id,
                        "session_id": "completion-proof", "conversation_id": conversation,
                    },
                )
                for role, value in (("user", content), ("assistant", "Controlled response"))
            ]
            messages[1].metadata[COMPLETED_ATTACHMENT_RECEIPT_KEY] = (
                build_completed_attachment_receipt(messages[0], run.submission_id, [active_ref])
            )
            return messages

        async def readback(run, ctx, messages):
            return await repo.read_committed_turn(
                conversation_id=conversation, tenant_id=tenant, user_id=owner,
                request_id=run.request_id, correlation_id=run.correlation_id,
                session_id=ctx.session_id, user_message_id=messages[0].id,
                assistant_message_id=messages[1].id, user_text=messages[0].content,
                assistant_text=messages[1].content, private_execution=ctx, run_lease=run,
                expected_assistant_digest=canonical_message_digest(messages[1]),
            )

        async def observe(run):
            async with real_scope(tenant, user_id=owner) as session:
                status = (await session.execute(text(
                    "SELECT status FROM public.runtime_chat_runs WHERE execution_id = CAST(:id AS uuid)"
                ), {"id": run.execution_id})).scalar_one()
                count = (await session.execute(text(
                    "SELECT count(*) FROM public.messages WHERE message_metadata->>'request_id' = :req"
                ), {"req": run.request_id})).scalar_one()
                return status, count

        attached = await write(3, [active_ref], "Complete attached draft")
        assert attached.success and attached.data["revision"] == 4
        completing = await admit("complete-private", 4, [active_ref], attached.data["text"])
        assert completing is not None
        ctx = await private_context(completing)
        messages = pair(completing, attached.data["text"])
        # Refusal without the private context cannot change any of the three stores.
        denied = await repo.add_completed_turn(*messages, run_lease=completing)
        assert not denied.success and denied.error == "attachment_session_denied"
        assert await observe(completing) == ("running", 0)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == attached.data

        # The caller cannot substitute a different historical receipt even with
        # an otherwise valid private execution and lease.
        receipt = messages[1].metadata.pop(COMPLETED_ATTACHMENT_RECEIPT_KEY)
        forged = await repo.add_completed_turn(
            *messages, run_lease=completing, private_execution=ctx,
        )
        assert not forged.success and forged.error == "attachment_session_denied"
        assert await observe(completing) == ("running", 0)
        messages[1].metadata[COMPLETED_ATTACHMENT_RECEIPT_KEY] = receipt

        # A real database error during retirement must roll back BOTH messages
        # and the already-staged terminal UPDATE, not just the draft change.
        async with engine.begin() as conn:
            # Sequences are not rolled back. This witness proves that the
            # injected fault was reached, not an unrelated earlier SQL error.
            await conn.execute(text("CREATE SEQUENCE retirement_fault_witness"))
            await conn.execute(text("""
                CREATE FUNCTION reject_draft_retirement() RETURNS trigger
                LANGUAGE plpgsql AS $retirement$
                BEGIN
                    PERFORM nextval('retirement_fault_witness');
                    RAISE EXCEPTION 'controlled retirement failure' USING ERRCODE = '23514';
                END;
                $retirement$
            """))
            await conn.execute(text("""
                CREATE TRIGGER reject_retirement BEFORE UPDATE ON public.conversation_composer_drafts
                FOR EACH ROW WHEN (NEW.draft_text = '' AND OLD.draft_text <> '')
                EXECUTE FUNCTION reject_draft_retirement()
            """))
        failed = await repo.add_completed_turn(
            *messages, run_lease=completing, private_execution=ctx,
        )
        assert not failed.success and failed.error == "completed_turn_write_failed"
        assert failed.metadata["commit_outcome_uncertain"] is False
        assert failed.metadata["failure_class"] == "database_integrity_failure"
        async with engine.connect() as conn:
            witness = (await conn.execute(text(
                "SELECT last_value, is_called FROM retirement_fault_witness"
            ))).one()
            assert tuple(witness) == (1, True)
        assert await observe(completing) == ("running", 0)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == attached.data
        assert not (await readback(completing, ctx, messages)).success
        async with engine.begin() as conn:
            await conn.execute(text("DROP TRIGGER reject_retirement ON public.conversation_composer_drafts"))

        # Inject an exception after the real commit, not a fabricated receipt.
        class LostCommitReceiptSession(AsyncSession):
            async def __aexit__(self, exc_type, exc_value, traceback):
                await super().__aexit__(exc_type, exc_value, traceback)
                if exc_type is None:
                    raise RuntimeError("controlled post-commit receipt loss")

        lost_repo = PostgresConversationRepository(async_sessionmaker(
            engine, class_=LostCommitReceiptSession, expire_on_commit=False,
        ))
        uncertain = await lost_repo.add_completed_turn(
            *messages, run_lease=completing, private_execution=ctx,
        )
        assert not uncertain.success and uncertain.error == "completed_turn_write_failed"
        assert uncertain.metadata["commit_outcome_uncertain"] is True
        assert await observe(completing) == ("completed", 2)
        recovered = await readback(completing, ctx, messages)
        assert recovered.success and recovered.data is True
        attachment_gateway = ConversationRuntimeGateway(repository=repo)

        async def attached_history(*, text_only=False):
            snapshot = await attachment_gateway.get_owned_snapshot(ctx, message_limit=501)
            proofs = await runs.completed_replay_attestations(
                tenant_id=tenant, user_id=owner, conversation_id=conversation,
            )
            return project_owned_history(snapshot, attestations=proofs,
                                         text_continuation=text_only)

        original_history = await attached_history()
        assert [event for event in original_history["replayEvents"]
                if event["name"] == "karen.verified_attachment_history.v1"] == [{
            "type": "CUSTOM", "name": "karen.verified_attachment_history.v1",
            "messageId": messages[1].id,
            "value": {"user_message_id": messages[0].id, "attachment_count": 1},
        }]
        assert active_ref["source_id"] not in str(original_history)
        assert active_ref["revision"] not in str(original_history)
        assert (await attached_history(text_only=True))["replayEvents"] == []
        async with engine.begin() as conn:
            saved = (await conn.execute(text(
                "SELECT message_metadata FROM public.messages WHERE message_id = CAST(:id AS uuid)"
            ), {"id": messages[1].id})).scalar_one()
            assert saved[COMPLETED_ATTACHMENT_RECEIPT_KEY] == receipt
            await conn.execute(text(
                "UPDATE public.messages SET message_metadata = message_metadata || "
                "'{\"tampered\": true}'::jsonb WHERE message_id = CAST(:id AS uuid)"
            ), {"id": messages[0].id})
        assert not (await readback(completing, ctx, messages)).success
        with pytest.raises(UnreplayableHistory):
            await attached_history()
        async with engine.begin() as conn:
            await conn.execute(text(
                "UPDATE public.messages SET message_metadata = message_metadata - 'tampered' "
                "WHERE message_id = CAST(:id AS uuid)"
            ), {"id": messages[0].id})
        assert (await readback(completing, ctx, messages)).success
        assert await attached_history() == original_history
        retired = await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )
        assert retired.success and retired.data == {
            "text": "", "revision": 5, "attachment_references": [],
        }
        assert await admit("completion-replay", 4, [active_ref], attached.data["text"]) is None
        assert await observe(completing) == ("completed", 2)

        # An older successful private execution must not retire a newer draft.
        original = await write(5, [active_ref], "Original private question")
        assert original.success and original.data["revision"] == 6
        older = await admit("older-completion", 6, [active_ref], original.data["text"])
        assert older is not None
        older_ctx = await private_context(older)
        newer = await write(6, [active_ref], "Newer private question")
        assert newer.success and newer.data["revision"] == 7
        older_messages = pair(older, original.data["text"])
        completed = await repo.add_completed_turn(
            *older_messages, run_lease=older, private_execution=older_ctx,
        )
        assert completed.success and completed.data == 2
        assert await observe(older) == ("completed", 2)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == newer.data

        cancelled = await admit("cancel-before-completion", 7, [active_ref], newer.data["text"])
        assert cancelled is not None
        cancelled_ctx = await private_context(cancelled)
        assert await runs.finish(cancelled, status="cancelled")
        denied = await repo.add_completed_turn(
            *pair(cancelled, newer.data["text"]),
            run_lease=cancelled, private_execution=cancelled_ctx,
        )
        assert not denied.success and denied.error == "chat_run_commit_not_authorized"
        assert await observe(cancelled) == ("cancelled", 0)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == newer.data
        # Exact reconciliation must return the original committed submission,
        # not the most recent run. Exercise the real ledger under a temporary
        # non-bypass PostgreSQL role, not the fixture's database creator.
        # Role creation and grants are rolled back with the transaction.
        role = "submission_reader_" + uuid4().hex
        async with factory() as session:
            await session.begin()
            try:
                await session.execute(text(
                    f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOBYPASSRLS'
                ))
                await session.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
                await session.execute(text(
                    'GRANT SELECT ON public.runtime_chat_runs, public.conversations, '
                    f'public.messages TO "{role}"'
                ))
                await session.execute(text(f'SET LOCAL ROLE "{role}"'))
                role_evidence = (await session.execute(text(
                    "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles "
                    "WHERE rolname = current_user"
                ))).one()
                assert tuple(role_evidence) == (role, False, False)

                @asynccontextmanager
                async def restricted_scope(tenant_id, *, user_id):
                    await session.execute(text(
                        "SELECT set_config('app.current_tenant_id', :tenant, true)"
                    ), {"tenant": tenant_id})
                    await session.execute(text(
                        "SELECT set_config('app.current_user_id', :owner, true)"
                    ), {"owner": user_id})
                    yield session

                async def submission_status(run, *, tid=tenant, uid=owner, cid=conversation):
                    return await runs.read_submission_status(
                        tenant_id=tid, user_id=uid, conversation_id=cid,
                        submission_id=run.submission_id,
                    )

                with monkeypatch.context() as restricted:
                    restricted.setattr(
                        chat_run_repository, "async_transaction_scope", restricted_scope,
                    )
                    assert await submission_status(completing) == {
                        "runId": "complete-private", "submissionId": completing.submission_id,
                        "status": "completed", "cancel_requested": False,
                        "cancellation_confirmed": False,
                    }
                    assert (await submission_status(older))["runId"] == "older-completion"
                    assert (await submission_status(cancelled))["status"] == "cancelled"
                    assert (await submission_status(lease))["status"] == "failed"
                    assert await submission_status(completing, uid=other_owner) is None
                    assert await submission_status(completing, tid=other_tenant) is None
                    assert await submission_status(completing, cid=str(uuid4())) is None
                    assert await runs.read_submission_status(
                        tenant_id=tenant, user_id=owner, conversation_id=conversation,
                        submission_id="unknown-submission",
                    ) is None
                    # Verify that RLS itself denies foreign rows even without
                    # the repository's redundant explicit owner predicates.
                    for tid, uid in ((tenant, other_owner), (other_tenant, owner)):
                        async with restricted_scope(tid, user_id=uid) as scoped:
                            count = (await scoped.execute(text(
                                "SELECT count(*) FROM public.runtime_chat_runs "
                                "WHERE submission_id = :submission"
                            ), {"submission": completing.submission_id})).scalar_one()
                            assert count == 0
            finally:
                await session.rollback()
        assert await observe(completing) == ("completed", 2)
        assert await observe(cancelled) == ("cancelled", 0)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == newer.data
        # Exercise actual runtime persistence and canonical history on a separate
        # conversation without attachments. The source/model boundary is a
        # controlled fixture; PostgreSQL writes, run attestation and reads are real.
        citation_thread = str(uuid4())
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO conversations (conversation_id, tenant_id, user_id) "
                "VALUES (CAST(:c AS uuid), CAST(:t AS uuid), CAST(:u AS uuid))"
            ), {"c": citation_thread, "t": tenant, "u": owner})
        gateway = ConversationRuntimeGateway(repo)
        runtime = object.__new__(ChatRuntime)
        runtime._conversation_gateway = gateway
        runtime._emitter = MagicMock()
        runtime._freeze_persona_snapshot = AsyncMock(return_value=SimpleNamespace(
            status="none", persona_id=None, memory_filter_required=False,
        ))
        url = "https://example.org/history"
        answer = "Source: " + url
        sources = [{"url": url, "evidence_level": "fetched_page",
                    "content": "controlled source passage"}]
        verdict = ResponseValidator().validate(answer, ResponseContract(
            purpose="tool_synthesis", requires_live_data=True,
            tool_results=[{"sources": sources}],
        ))
        assert verdict.valid and verdict.verified_citation_urls == (url,)

        async def citation_run(run_id):
            run = await runs.admit(
                tenant_id=tenant, user_id=owner, conversation_id=citation_thread,
                transport_run_id=run_id, request_id=run_id, correlation_id=run_id,
            )
            assert run is not None
            context = ChatExecutionContext(
                tenant_id=tenant, user_id=owner, session_id=citation_thread,
                conversation_id=citation_thread, request_id=run_id, correlation_id=run_id,
            )
            context.authenticated_user = UserData(
                user_id=owner, tenant_id=tenant, roles=["user"], permissions=[],
                is_active=True, is_verified=True,
            )
            request = ChatExecutionRequest(
                context=context, messages=[{"role": "user", "content": "Research history"}],
                runtime_run_lease=run,
            )
            metadata = {
                "actual_provider": "fixture-local", "actual_model": "fixture-model",
                "runtime_engine": "fixture", "response_source": "grounded_search_model",
                "answer_composition_status": "grounded_model", "degraded_mode": False,
                "provider_attempts": [
                    {"type": "tool", "id": "internet_search", "status": "success"},
                ],
                "sources": sources,
                "verified_citation_receipt_v1": {
                    "schema_version": 1, "request_id": run_id,
                    "answer_sha256": hashlib.sha256(answer.encode()).hexdigest(),
                    "source_kind": "tool", "source_id": "internet_search",
                    "urls": verdict.verified_citation_urls,
                },
            }
            return run, request, metadata

        async def citation_attestations(*, tid=tenant, uid=owner):
            return await runs.completed_replay_attestations(
                tenant_id=tid, user_id=uid, conversation_id=citation_thread,
            )

        citation, request, metadata = await citation_run("citation-completion")
        # Fail the assistant INSERT after the user INSERT. The nontransactional
        # witness distinguishes a reached fault from unrelated setup failure.
        async with engine.begin() as conn:
            await conn.execute(text("CREATE SEQUENCE citation_fault_witness"))
            await conn.execute(text("""
                CREATE FUNCTION reject_citation_write() RETURNS trigger
                LANGUAGE plpgsql AS $citation$
                BEGIN
                    PERFORM nextval('citation_fault_witness');
                    RAISE EXCEPTION 'controlled citation write failure' USING ERRCODE = '23514';
                END;
                $citation$
            """))
            await conn.execute(text("""
                CREATE TRIGGER reject_citation BEFORE INSERT ON public.messages
                FOR EACH ROW WHEN (NEW.role = 'assistant'
                    AND NEW.message_metadata ? 'verified_citation_receipt_v1')
                EXECUTE FUNCTION reject_citation_write()
            """))
        failed = await runtime._persist_transcript(request, answer, metadata)
        assert not failed.success
        assert await observe(citation) == ("running", 0)
        assert await citation_attestations() == {}
        async with engine.begin() as conn:
            witness = (await conn.execute(text(
                "SELECT last_value, is_called FROM citation_fault_witness"
            ))).one()
            assert tuple(witness) == (1, True)
            await conn.execute(text("DROP TRIGGER reject_citation ON public.messages"))

        persisted = await runtime._persist_transcript(request, answer, metadata)
        assert persisted.success and persisted.persisted_messages == 2
        assert await observe(citation) == ("completed", 2)
        snapshot = await gateway.get_owned_snapshot(request.context, message_limit=501)
        assert len(snapshot.messages) == 2
        assistant = snapshot.messages[-1]
        assert assistant.role == "assistant"
        assert assistant.metadata["verified_citation_receipt_v1"] == {
            **metadata["verified_citation_receipt_v1"], "urls": [url],
        }
        proofs = await citation_attestations()
        assert proofs == {assistant.id: (citation.request_id, canonical_message_digest(assistant))}
        history = project_owned_history(snapshot, attestations=proofs)
        assert [event for event in history["replayEvents"]
                if event["name"] == "karen.verified_citations.v1"] == [{
            "type": "CUSTOM", "name": "karen.verified_citations.v1",
            "messageId": assistant.id, "value": {"urls": [url]},
        }]
        assert "controlled source passage" not in str(history)
        assert project_owned_history(snapshot, attestations=proofs,
                                     text_continuation=True)["replayEvents"] == []

        # Change actual stored JSONB without updating the completed-run digest.
        async with engine.begin() as conn:
            await conn.execute(text("""
                UPDATE public.messages
                SET message_metadata = jsonb_set(message_metadata,
                    '{verified_citation_receipt_v1,source_id}', '"other-tool"'::jsonb)
                WHERE message_id = CAST(:id AS uuid)
            """), {"id": assistant.id})
        tampered = await gateway.get_owned_snapshot(request.context, message_limit=501)
        with pytest.raises(UnreplayableHistory):
            project_owned_history(tampered, attestations=await citation_attestations())
        async with engine.begin() as conn:
            await conn.execute(text("""
                UPDATE public.messages
                SET message_metadata = jsonb_set(message_metadata,
                    '{verified_citation_receipt_v1,source_id}', '"internet_search"'::jsonb)
                WHERE message_id = CAST(:id AS uuid)
            """), {"id": assistant.id})
        restored = await gateway.get_owned_snapshot(request.context, message_limit=501)
        assert project_owned_history(restored, attestations=await citation_attestations()) == history

        stopped, stopped_request, stopped_meta = await citation_run("citation-cancelled")
        assert await runs.finish(stopped, status="cancelled")
        assert not (await runtime._persist_transcript(stopped_request, answer, stopped_meta)).success
        assert await observe(stopped) == ("cancelled", 0)
        assert await citation_attestations() == proofs

        # Reuse the existing restricted-role pattern: no creator-role bypass
        # can make foreign ledger attestations appear legitimate.
        role = "citation_reader_" + uuid4().hex
        async with factory() as session:
            await session.begin()
            try:
                await session.execute(text(
                    f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOBYPASSRLS'
                ))
                await session.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
                await session.execute(text(
                    'GRANT SELECT ON public.runtime_chat_runs, public.conversations, '
                    f'public.messages TO "{role}"'
                ))
                await session.execute(text(f'SET LOCAL ROLE "{role}"'))
                assert tuple((await session.execute(text(
                    "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles "
                    "WHERE rolname = current_user"
                ))).one()) == (role, False, False)

                @asynccontextmanager
                async def citation_scope(tenant_id, *, user_id):
                    await session.execute(text(
                        "SELECT set_config('app.current_tenant_id', :tenant, true)"
                    ), {"tenant": tenant_id})
                    await session.execute(text(
                        "SELECT set_config('app.current_user_id', :owner, true)"
                    ), {"owner": user_id})
                    yield session

                with monkeypatch.context() as restricted:
                    restricted.setattr(chat_run_repository, "async_transaction_scope", citation_scope)
                    assert await citation_attestations() == proofs
                    assert await citation_attestations(uid=other_owner) == {}
                    assert await citation_attestations(tid=other_tenant) == {}
                    for tid, uid in ((tenant, other_owner), (other_tenant, owner)):
                        async with citation_scope(tid, user_id=uid) as scoped:
                            count = (await scoped.execute(text(
                                "SELECT count(*) FROM public.runtime_chat_runs "
                                "WHERE request_id = :request"
                            ), {"request": citation.request_id})).scalar_one()
                            assert count == 0
            finally:
                await session.rollback()

        # Explicit retry only advances the original retained revision. The
        # completed/cancelled ledger rows and transcript are never rewritten.
        async def retry(lease, content, refs, *, principal=owner, tid=tenant):
            return await runs.advance_failed_draft_revision(
                tenant_id=tid, user_id=principal, conversation_id=conversation,
                submission_id=lease.submission_id, submitted_text=content,
                attachment_references=refs,
            )

        async def retry_observation(lease, *, principal=owner, tid=tenant):
            return await runs.read_failed_draft_revision(
                tenant_id=tid, user_id=principal, conversation_id=conversation,
                submission_id=lease.submission_id,
            )

        async def retry_eligibility(lease, *, principal=owner, tid=tenant):
            observed = await retry_observation(lease, principal=principal, tid=tid)
            if observed["eligible"]:
                return int(lease.submission_id.split("-")[2])
            return None

        assert await retry_eligibility(completing) is None
        assert await retry_eligibility(cancelled, principal=other_owner) is None
        assert await retry_eligibility(cancelled, tid=other_tenant) is None
        assert await retry_eligibility(cancelled) == 7
        assert await retry(completing, attached.data["text"], [active_ref]) is None
        assert await retry(cancelled, newer.data["text"], [active_ref], principal=other_owner) is None
        assert await retry(cancelled, newer.data["text"], [active_ref], tid=other_tenant) is None
        assert await retry(cancelled, "different text", [active_ref]) is None
        # A failure after the SQL UPDATE but before commit must roll back
        # the revision, preserving eligibility. Observe the write inside
        # the actual transaction before injecting the failure.
        @asynccontextmanager
        async def rollback_retry_scope(tenant_id, *, user_id):
            async with real_scope(tenant_id, user_id=user_id) as session:
                yield session
                revision = (await session.execute(text("""
                    SELECT revision FROM public.conversation_composer_drafts
                    WHERE tenant_id = CAST(:tenant AS uuid)
                      AND user_id = CAST(:owner AS uuid)
                      AND conversation_id = CAST(:conversation AS uuid)
                """), {"tenant": tenant, "owner": owner,
                       "conversation": conversation})).scalar_one()
                assert revision == 8
                marker = (await session.execute(text("""
                    SELECT retry_prepared_revision FROM public.runtime_chat_runs
                    WHERE execution_id = CAST(:execution AS uuid)
                """), {"execution": cancelled.execution_id})).scalar_one()
                assert marker == 8
                raise RuntimeError("controlled retry rollback")

        with monkeypatch.context() as fault:
            fault.setattr(chat_run_repository, "async_transaction_scope", rollback_retry_scope)
            with pytest.raises(RuntimeError, match="controlled retry rollback"):
                await retry(cancelled, newer.data["text"], [active_ref])
        assert await retry_eligibility(cancelled) == 7
        assert (await retry_observation(cancelled))["prepared_revision"] is None
        assert await observe(cancelled) == ("cancelled", 0)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == newer.data

        # Two explicit retry requests for the same original identity may
        # produce at most one revision advance.
        retried = await asyncio.gather(
            retry(cancelled, newer.data["text"], [active_ref]),
            retry(cancelled, newer.data["text"], [active_ref]),
        )
        assert retried.count(8) == 1 and retried.count(None) == 1
        assert await retry_observation(cancelled) == {
            "eligible": False, "prepared_revision": 8, "prepared_current": True,
        }
        for principal, tid in [(other_owner, tenant), (owner, other_tenant)]:
            assert await retry_observation(cancelled, principal=principal, tid=tid) == {
                "eligible": False, "prepared_revision": None, "prepared_current": False,
            }
        assert await retry_eligibility(cancelled) is None
        assert await retry(cancelled, newer.data["text"], [active_ref]) is None
        assert await observe(cancelled) == ("cancelled", 0)
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == {**newer.data, "revision": 8}
        failed_retry = await admit("retry-fails", 8, [active_ref], newer.data["text"])
        assert failed_retry is not None
        assert await retry_observation(cancelled) == {
            "eligible": False, "prepared_revision": 8, "prepared_current": False,
        }
        assert await retry(failed_retry, newer.data["text"], [active_ref]) is None
        assert await retry_eligibility(failed_retry) is None
        assert await runs.finish(failed_retry, status="failed", error_code="CHAT_TEST_TERMINAL")
        # The successor's failed terminal state retains the same draft and
        # removes the unresolved fence, but it has already been admitted.
        # Only the successor can now authorize another retry preparation.
        assert await retry_observation(cancelled) == {
            "eligible": False, "prepared_revision": 8, "prepared_current": False,
        }
        assert await retry_eligibility(failed_retry) == 8
        # A successful database commit followed by a lost response must
        # not allow the old submission to advance a second time.
        @asynccontextmanager
        async def lost_retry_receipt_scope(tenant_id, *, user_id):
            async with real_scope(tenant_id, user_id=user_id) as session:
                yield session
            raise RuntimeError("controlled lost retry receipt")

        with monkeypatch.context() as fault:
            fault.setattr(chat_run_repository, "async_transaction_scope", lost_retry_receipt_scope)
            with pytest.raises(RuntimeError, match="controlled lost retry receipt"):
                await retry(failed_retry, newer.data["text"], [active_ref])
        assert await retry_eligibility(failed_retry) is None
        assert await retry_observation(failed_retry) == {
            "eligible": False, "prepared_revision": 9, "prepared_current": True,
        }
        assert await retry(failed_retry, newer.data["text"], [active_ref]) is None
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == {**newer.data, "revision": 9}
        assert await observe(failed_retry) == ("failed", 0)
        assert await admit("retry-original-replay", 8, [active_ref], newer.data["text"]) is None
        # A newer explicit edit is never overwritten by retry recovery.
        latest = await write(9, [active_ref], "Newer retry draft")
        assert latest.success and latest.data["revision"] == 10
        assert await retry_observation(failed_retry) == {
            "eligible": False, "prepared_revision": 9, "prepared_current": False,
        }
        assert await retry(failed_retry, newer.data["text"], [active_ref]) is None
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == latest.data
        # Expired leases and orphaned rows remain unresolved, not retryable.
        expired = await admit("retry-expired", 10, [active_ref], latest.data["text"])
        assert expired is not None
        async with real_scope(tenant, user_id=owner) as session:
            await session.execute(text("""
                UPDATE public.runtime_chat_runs
                SET lease_expires_at = NOW() - INTERVAL '1 second'
                WHERE execution_id = CAST(:execution AS uuid)
            """), {"execution": expired.execution_id})
        assert await retry_eligibility(expired) is None
        assert await retry(expired, latest.data["text"], [active_ref]) is None
        assert await admit("retry-orphan-reconcile", 10, [active_ref], latest.data["text"]) is None
        assert await observe(expired) == ("orphaned", 0)
        assert await retry_eligibility(expired) is None
        assert await retry(expired, latest.data["text"], [active_ref]) is None
        assert (await repo.get_composer_draft_with_attachments(
            conversation, tenant, user_id=owner,
        )).data == latest.data
        assert issuer.revalidate_issued_session_in_transaction.await_count >= 5
        for call in issuer.revalidate_issued_session_in_transaction.await_args_list:
            assert isinstance(call.args[3], AsyncSession)

        # Document-specific durable authority and real kernel execution.
        # HTTP transport and signing are controlled; SQL metadata, bounded
        # repository retrieval, runtime admission and plugin execution are real.
        from ai_karen_engine.config.runtime import get_runtime_settings
        from ai_karen_engine.core.runtime import direct_capability_executor as direct_module
        from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
        from ai_karen_engine.extensions import plugin_kernel as kernel_module
        from ai_karen_engine.services.plugin_service import PluginService

        from ai_karen_engine.services.database.repositories import supabase_artifact_store as storage_module

        raw_body = body.encode("utf-8")
        object_key = f"{tenant}/{active_ref['source_id']}/content"
        async with engine.begin() as conn:
            await conn.execute(text(
                "UPDATE files SET name = 'controlled.txt', mime_type = 'text/plain', "
                "bytes = :size, storage_uri = :uri WHERE file_id = :id"
            ), {"size": len(raw_body), "uri": f"supabase://artifacts/{object_key}",
                "id": active_ref["source_id"]})
        signed_keys = []
        fetched_paths = []
        stream_entered = asyncio.Event()
        stream_closed = asyncio.Event()
        fault = None
        revoke_during_read = None

        if live_storage is not None:
            from ai_karen_engine.integrations.supabase_client import SupabasePlatformClient

            live_platform = SupabasePlatformClient()
            live_platform.initialize(url=live_storage[0])
            assert live_platform.storage is not None
            assert live_platform.url == live_storage[0]
            try:
                bucket = live_platform.storage.get_bucket("artifacts")
            except Exception:
                pytest.fail("Unable to attest disposable private artifacts bucket")
            public = bucket.get("public") if isinstance(bucket, dict) else getattr(bucket, "public", None)
            assert public is False, "Live chat proof requires a private artifacts bucket"
            store = storage_module.SupabaseArtifactStore(factory, live_platform)
        else:
            class SignedBucket:
                def create_signed_url(self, key, lifetime):
                    signed_keys.append(key)
                    assert key == object_key and lifetime == 60
                    return {"signedURL": f"/storage/v1/object/sign/artifacts/{key}?token=fixture"}

            bucket = SignedBucket()
            platform = SimpleNamespace(
                url="https://storage.example.test",
                storage=SimpleNamespace(from_=lambda name: bucket if name == "artifacts" else None),
            )
            store = storage_module.SupabaseArtifactStore(factory, platform)

            class DocumentBody(httpx.AsyncByteStream):
                async def __aiter__(self):
                    stream_entered.set()
                    if fault == "tampered":
                        yield b"X" + raw_body[1:]
                    elif fault == "read_timeout":
                        raise httpx.ReadTimeout("controlled stream timeout")
                    elif fault == "retrieval_revoked":
                        assert revoke_during_read is not None
                        await revoke_during_read()
                        yield raw_body
                    elif fault == "retrieval_cancelled":
                        yield raw_body[:1]
                        await asyncio.Event().wait()
                    else:
                        yield raw_body

                async def aclose(self):
                    stream_closed.set()

            def storage_response(request):
                assert request.method == "GET"
                assert request.url.host == "storage.example.test"
                assert request.url.path == f"/storage/v1/object/sign/artifacts/{object_key}"
                assert request.headers["Range"] == f"bytes=0-{len(raw_body) - 1}"
                fetched_paths.append(request.url.path)
                if fault == "missing_object":
                    return httpx.Response(404)
                return httpx.Response(206, headers={
                    "Content-Range": f"bytes 0-{len(raw_body) - 1}/{len(raw_body)}",
                }, stream=DocumentBody())

            storage_transport = httpx.MockTransport(storage_response)
            original_client = httpx.AsyncClient
            monkeypatch.setattr(storage_module.httpx, "AsyncClient", lambda *args, **kwargs:
                original_client(*args, transport=storage_transport, **kwargs))
        monkeypatch.setattr(runtime, "_attachment_artifact_store", lambda: store)
        for tid, uid in ((tenant, other_owner), (other_tenant, owner)):
            denied = await store.read_owner_active_text_bounded(active_ref["source_id"], tid, uid)
            assert not denied.success and denied.data is None
        assert not signed_keys and not fetched_paths

        plugin_root = tmp_path / "plugins"
        source = kernel_module.PluginKernel.canonical_extensions_root() / "content-intelligence"
        shutil.copytree(source, plugin_root / "content-intelligence", ignore=shutil.ignore_patterns(
            "__pycache__", ".karen-manual-enabled", ".karen-manual-disabled",
        ))
        monkeypatch.setattr(kernel_module, "_CANONICAL_PLUGIN_ROOT", plugin_root)
        monkeypatch.setattr(get_runtime_settings().features, "enable_chat_document_operations", True)
        executor = direct_module.DirectCapabilityExecutor()
        document_decision = ExecutionDecision(
            intent="content-intelligence", max_model_calls=0,
            required_capabilities=["content-intelligence", "data:read"],
            plugin_candidates=["content-intelligence"],
            policy_constraints={"direct_capability": True},
        )
        secret = f"draft-proof-{uuid4().hex}{uuid4().hex}"
        real_auth = AuthService(AuthConfig(
            environment=Environment.LOCAL, jwt_secret_key=secret, bcrypt_rounds=10,
        ))
        real_auth._initialized = True
        # Select the disposable DB, retaining _session_scope's context-local
        # transaction reuse (overriding _session_scope would bypass that fence).
        real_auth._db_client = SimpleNamespace(get_async_session=factory)
        monkeypatch.setattr(auth_service, "get_auth_service", AsyncMock(return_value=real_auth))
        command = "Search my attached documents for: private"
        failures = ("tampered", "read_timeout", "missing_object",
                    "retrieval_revoked", "retrieval_cancelled")
        scenarios = ("success", "revoked", "post_kernel_revoked", "role_changed")
        if live_storage is None:
            # Run faults before role_changed, which permanently changes the account.
            scenarios = failures + ("worker_cancelled", "worker_disconnected") + scenarios
        for scenario in scenarios:
            fault = scenario if scenario in failures else None
            stream_entered.clear()
            stream_closed.clear()
            conversation = str(uuid4())
            session_token = uuid4()
            now = datetime.now(timezone.utc)
            bearer = jwt.encode({
                "sub": owner, "tenant_id": tenant,
                "iss": "ai-karen", "aud": "ai-karen-users",
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
                "jti": str(session_token),
            }, secret, algorithm="HS256")
            async with factory.begin() as session:
                session.add(AuthSession(
                    session_token=session_token, user_id=UUID(owner),
                    access_token=bearer, refresh_token=uuid4().hex,
                    expires_in=3600, is_active=True,
                ))
                await session.execute(text(
                    "INSERT INTO conversations (conversation_id, tenant_id, user_id) "
                    "VALUES (CAST(:c AS uuid), CAST(:t AS uuid), CAST(:u AS uuid))"
                ), {"c": conversation, "t": tenant, "u": owner})

            draft = await write(0, [active_ref], command)
            assert draft.success and draft.data["revision"] == 1
            run = ctx = plan = meter = request = None
            if scenario not in ("worker_cancelled", "worker_disconnected"):
                run = await admit(f"document-{scenario}", 1, [active_ref], command)
                assert run is not None
                ctx = await private_context(run, document_auth=real_auth, bearer=bearer)
                from ai_karen_engine.core.runtime.document_operation_contract import (
                    runtime_content_operation_digest,
                )
                plan, meter = vars(ctx)["_runtime_model_authority"]
                assert plan.resource_scope["document_operation_digest"] == (
                    runtime_content_operation_digest([active_ref], {
                        "operation": "search", "query": "private",
                    })
                )
                assert plan.budget.max_model_calls == 0 and plan.budget.max_tool_calls == 1
                assert ctx.original_runtime_model_plan(meter) is plan
                await ctx.revalidate_runtime_attachment_session()
                # Prove a live transaction can also validate the original witness.
                async with factory.begin() as session:
                    await ctx.revalidate_runtime_attachment_session(db_session=session)
                request = ChatExecutionRequest(
                    context=ctx, messages=[{"role": "user", "content": command}],
                    attachment_references=[active_ref], runtime_run_lease=run,
                )
            async def revoke_session():
                async with factory.begin() as session:
                    row = await session.get(AuthSession, session_token)
                    assert row is not None and row.is_active
                    row.is_active = False
                    row.invalidated_at = datetime.now(timezone.utc).replace(tzinfo=None)
                    row.invalidation_reason = "document-proof"

            revoke_during_read = revoke_session
            if fault is not None:
                prior_reads = len(fetched_paths)
                if fault == "retrieval_cancelled":
                    task = asyncio.create_task(runtime._admit_attachments(request, plan, meter))
                    try:
                        await asyncio.wait_for(stream_entered.wait(), timeout=5)
                        task.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await task
                    finally:
                        if not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
                else:
                    with pytest.raises(AttachmentAdmissionDenied, match="attachment_admission_denied"):
                        await runtime._admit_attachments(request, plan, meter)
                assert len(fetched_paths) == prior_reads + 1
                assert len(signed_keys) == len(fetched_paths)
                if fault != "missing_object":
                    assert stream_entered.is_set() and stream_closed.is_set()
                if fault == "retrieval_revoked":
                    with pytest.raises(PermissionError):
                        await ctx.revalidate_runtime_attachment_session()
                with pytest.raises(PermissionError):
                    ctx.runtime_attachment_evidence()
                assert meter.tool_calls == 0 and meter.model_calls == 0
                # Probe the canonical downstream path even if a caller attempts
                # to dispatch after admission has failed.
                service = PluginService()
                kernel = kernel_module.PluginKernel(plugin_root)
                try:
                    await kernel.initialize()
                    assert await kernel.enable("content-intelligence")
                    service.kernel = kernel
                    service.initialized = True
                    with monkeypatch.context() as hooks:
                        hooks.setattr(direct_module, "get_plugin_service", lambda: service)
                        invoke = AsyncMock(wraps=kernel.execute)
                        hooks.setattr(kernel, "execute", invoke)
                        with pytest.raises(PermissionError):
                            await executor.execute(
                                request=request, decision=document_decision, plan=plan, meter=meter,
                            )
                        invoke.assert_not_awaited()
                    assert kernel.active_executions() == {}
                    assert meter.tool_calls == 0 and meter.model_calls == 0
                finally:
                    await kernel.cleanup()
                assert await observe(run) == ("running", 0)
                assert (await repo.get_composer_draft_with_attachments(
                    conversation, tenant, user_id=owner,
                )).data == draft.data
                terminal = "cancelled" if fault in ("retrieval_revoked", "retrieval_cancelled") else "failed"
                assert await runs.finish(run, status=terminal, **(
                    {"error_code": "CHAT_ATTACHMENT_ADMISSION_DENIED"} if terminal == "failed" else {}
                ))
                assert await observe(run) == (terminal, 0)
                assert (await repo.get_composer_draft_with_attachments(
                    conversation, tenant, user_id=owner,
                )).data == draft.data
                continue

            if scenario not in ("worker_cancelled", "worker_disconnected"):
                prior_reads = len(fetched_paths)
                await runtime._admit_attachments(request, plan, meter)
                if live_storage is None:
                    assert len(fetched_paths) == prior_reads + 1
                    assert len(signed_keys) == len(fetched_paths)
                evidence = ctx.runtime_attachment_evidence()
                assert len(evidence) == 1 and evidence[0].text == body
                assert evidence[0].sha256 == active_ref["revision"]

            audit_codes = []

            def record_audit(event):
                audit_codes.append((event["status"], event.get("error_code")))

            service = PluginService()
            kernel = kernel_module.PluginKernel(plugin_root, audit_sink=record_audit)
            try:
                await kernel.initialize()
                assert await kernel.enable("content-intelligence")
                service.kernel = kernel
                service.initialized = True
                with monkeypatch.context() as hooks:
                    hooks.setattr(direct_module, "get_plugin_service", lambda: service)
                    if scenario in ("worker_cancelled", "worker_disconnected"):
                        # Keep real lexical computation; only hold its entry.
                        instance = kernel.loader.load_extension("content-intelligence")
                        handler = sys.modules[type(instance).__module__]
                        original_execute = handler.execute
                        started, release, computed = Event(), Event(), Event()
                        calls = []

                        def held_execute(params):
                            calls.append(params["operation"])
                            started.set()
                            if not release.wait(10):
                                raise RuntimeError("test_worker_release_timeout")
                            output = original_execute(params)
                            computed.set()
                            return output

                        hooks.setattr(handler, "execute", held_execute)
                        from fastapi import FastAPI
                        from ai_karen_engine.auth import auth_middleware
                        from ai_karen_engine.core.security.auth_config import auth_config
                        from ai_karen_engine.core.runtime import conversation_runtime_gateway as gateway_module
                        from ai_karen_engine.api_routes.chat import runtime as chat_ingress
                        from ai_karen_engine.core.runtime import chat_run_lifecycle as lifecycle

                        coordinator = lifecycle.ChatRunCoordinator(runs)
                        hooks.setattr(lifecycle, "get_conversation_runtime_gateway", lambda: gateway)
                        hooks.setattr(lifecycle, "_heartbeat_seconds", lambda: 0.05)
                        hooks.setattr(chat_ingress, "get_chat_run_coordinator", lambda: coordinator)
                        features = get_runtime_settings().features
                        hooks.setattr(features, "enable_ag_ui_bridge", True)
                        hooks.setattr(features, "enable_ag_ui_durable_runs", True)
                        hooks.setattr(features, "enable_ag_ui_attachment_submission", False)
                        hooks.setattr(features, "enable_ag_ui_event_journal", False)

                        from ai_karen_engine.core.runtime.chat_runtime_contract import (
                            PersonaExecutionSnapshot,
                        )
                        full_runtime = ChatRuntime(conversation_gateway=gateway)
                        hooks.setattr(gateway_module, "get_conversation_runtime_gateway", lambda: gateway)
                        canonical_auth = object.__new__(auth_middleware.SecureAuthMiddleware)
                        canonical_auth.jwt_secret = secret
                        canonical_auth.jwt_algorithm = "HS256"
                        canonical_auth.redis_client = None
                        hooks.setattr(auth_middleware, "get_auth_middleware", lambda: canonical_auth)
                        hooks.setattr(auth_config, "should_bypass_auth", lambda: False)
                        app = FastAPI()
                        app.include_router(chat_ingress.router, prefix="/api")
                        # Start the real server only after all test dependencies
                        # are configured. Use a distinct client constructor so the
                        # controlled Storage transport cannot intercept loopback traffic.
                        listener = None
                        server = None
                        server_task = None
                        client = None
                        owner_headers = {"Authorization": f"Bearer {bearer}"}
                        foreign_session = uuid4()
                        foreign_bearer = jwt.encode({
                            "sub": other_owner, "tenant_id": tenant,
                            "iss": "ai-karen", "aud": "ai-karen-users",
                            "iat": int(now.timestamp()),
                            "exp": int((now + timedelta(minutes=10)).timestamp()),
                            "jti": str(foreign_session),
                        }, secret, algorithm="HS256")
                        async with factory.begin() as session:
                            session.add(AuthSession(
                                session_token=foreign_session, user_id=UUID(other_owner),
                                access_token=foreign_bearer, refresh_token=uuid4().hex,
                                expires_in=3600, is_active=True,
                            ))
                        foreign_headers = {"Authorization": f"Bearer {foreign_bearer}"}
                        run_id = f"document-{scenario}"
                        disconnected = scenario == "worker_disconnected"
                        payload = {
                            "threadId": conversation, "runId": run_id,
                            "messages": [{
                                "id": "draft-v2-1-" + draft_attachment_selection_digest([active_ref]),
                                "role": "user", "content": command,
                            }],
                            "forwardedProps": {"attachment_references": [active_ref]},
                        }
                        stop_path = f"/api/chat/ag-ui/runs/{conversation}/{run_id}/cancel"
                        status_path = f"/api/chat/ag-ui/runs/{conversation}/{run_id}/status"
                        policy = RuntimePolicyEnforcer()

                        retry_run_id = f"{run_id}-recovery"
                        retry_requests = []

                        async def controlled_cortex(runtime_request):
                            nonlocal request, ctx, run
                            lease = runtime_request.runtime_run_lease
                            assert lease is not None
                            if lease.transport_run_id == run_id:
                                request = runtime_request
                                ctx = request.context
                                run = lease
                            else:
                                assert lease.transport_run_id == retry_run_id
                                retry_requests.append(runtime_request)
                            policy_context = runtime_request.context
                            assert lease.conversation_id == original_conversation
                            assert policy_context.user_id == owner and policy_context.tenant_id == tenant
                            assert policy_context.roles == ["admin"] and policy_context.permissions == []
                            assert "_runtime_model_authority" not in vars(policy_context)
                            assert not policy_context.has_runtime_attachment_scope()
                            issued = await policy.evaluate(PolicyEvaluationRequest(
                                user_id=policy_context.user_id, tenant_id=policy_context.tenant_id,
                                session_id=policy_context.session_id, correlation_id=policy_context.correlation_id,
                                roles=list(policy_context.roles), permissions=list(policy_context.permissions),
                                action="content-intelligence", max_model_calls=0,
                                requested_capabilities=["content-intelligence", "data:read"],
                                attachment_references=runtime_request.attachment_references,
                                document_operation={"operation": "search", "query": "private"},
                                execution_topology={"plugin_candidates": ["content-intelligence"]},
                            ))
                            assert issued.allowed
                            policy.bind_chat_model_policy(context=policy_context, decision=issued)
                            return ExecutionDecision(
                                intent="content-intelligence",
                                policy_decision_id=issued.decision_id,
                                policy_version=issued.policy_version,
                                max_model_calls=0,
                                required_capabilities=["content-intelligence", "data:read"],
                                plugin_candidates=["content-intelligence"],
                                policy_constraints={
                                    **issued.runtime_constraints,
                                    "direct_capability": True,
                                    "max_tool_calls": 1,
                                },
                            )

                        async def frozen_persona(runtime_request):
                            snapshot = PersonaExecutionSnapshot(
                                user_id=runtime_request.context.user_id,
                                tenant_id=runtime_request.context.tenant_id, status="none",
                            )
                            runtime_request.persona_snapshot = snapshot
                            return snapshot

                        hooks.setattr(full_runtime, "_resolve_gate", AsyncMock(return_value=None))
                        hooks.setattr(full_runtime, "_freeze_persona_snapshot", frozen_persona)
                        hooks.setattr(full_runtime, "_decide", controlled_cortex)
                        hooks.setattr(full_runtime, "_record_learning_decision", AsyncMock(return_value=None))
                        hooks.setattr(full_runtime, "_record_trajectory_completion", AsyncMock())
                        hooks.setattr(full_runtime, "_record_execution_outcome", AsyncMock())
                        hooks.setattr(full_runtime, "_attachment_artifact_store", lambda: store)
                        hooks.setattr(full_runtime, "_grounded_personal_response", lambda *args, **kwargs: None)
                        hooks.setattr(full_runtime, "_is_explicit_save_turn", lambda *args: False)
                        forbidden_provider = AsyncMock(side_effect=AssertionError("unexpected provider execution"))
                        hooks.setattr(full_runtime, "_run_simple", forbidden_provider)
                        hooks.setattr(chat_ingress, "get_chat_runtime", lambda: full_runtime)
                        prior_runtime_reads = len(fetched_paths)

                        wire_started = asyncio.Event()

                        original_packets = []

                        async def collect_wire(wire_payload=payload):
                            packets = original_packets if wire_payload is payload else []
                            async with client.stream(
                                "POST", "/api/chat/ag-ui", headers=owner_headers, json=wire_payload,
                            ) as response:
                                assert response.status_code == 200
                                assert response.headers["content-type"].startswith("text/event-stream")
                                async for line in response.aiter_lines():
                                    packets.append(line)
                                    if line.startswith("data: "):
                                        event = json.loads(line[6:])
                                        if event.get("type") == "RUN_STARTED":
                                            assert event["runId"] == wire_payload["runId"]
                                            assert event["threadId"] == original_conversation
                                            wire_started.set()
                            return packets

                        invocation = None
                        original_conversation = conversation
                        try:
                            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                            listener.bind(("127.0.0.1", 0))
                            listener.listen(16)
                            listener.setblocking(False)
                            port = listener.getsockname()[1]
                            server = uvicorn.Server(uvicorn.Config(
                                app, log_level="error", lifespan="off", access_log=False,
                            ))
                            server_task = asyncio.create_task(server.serve(sockets=[listener]))
                            for _ in range(300):
                                if server.started:
                                    break
                                if server_task.done():
                                    await server_task
                                    raise AssertionError("Uvicorn failed to start")
                                await asyncio.sleep(0.025)
                            assert server.started
                            client = original_client(
                                base_url=f"http://127.0.0.1:{port}",
                                timeout=httpx.Timeout(8.0, connect=3.0), trust_env=False,
                            )
                            # Denials must happen before runtime or durable admission.
                            anonymous = await client.post("/api/chat/ag-ui", json=payload)
                            assert anonymous.status_code == 401
                            disabled = await client.post("/api/chat/ag-ui", headers=owner_headers, json=payload)
                            assert disabled.status_code == 404
                            assert disabled.json()["detail"] == "AG-UI attachment submission unavailable"
                            assert await count_runs(run_id) == 0
                            assert calls == [] and request is None
                            # Explicitly opt into the existing rollout contract for this proof only.
                            hooks.setattr(features, "enable_ag_ui_attachment_submission", True)
                            foreign = await client.post("/api/chat/ag-ui", headers=foreign_headers, json=payload)
                            assert foreign.status_code == 404
                            assert foreign.json()["detail"] == "Conversation is unavailable"
                            assert await count_runs(run_id) == 0
                            assert calls == [] and request is None
                            invocation = asyncio.create_task(collect_wire())
                            worker_started = asyncio.create_task(asyncio.to_thread(started.wait, 5))
                            try:
                                done, _ = await asyncio.wait(
                                    {invocation, worker_started},
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if invocation in done:
                                    packets = invocation.result()
                                    events = [json.loads(packet[6:]) for packet in packets
                                              if packet.startswith("data: ")]
                                    # Only event types and allowlisted error codes, never document
                                    # content, credentials or arbitrary runtime error strings.
                                    codes = [
                                        event.get("code") for event in events
                                        if event.get("code") in {
                                            "CHAT_ATTACHMENT_ADMISSION_DENIED",
                                            "CHAT_STREAM_ERROR", "CHAT_STREAM_CANCELLED",
                                        }
                                    ]
                                    pytest.fail(
                                        f"HTTP execution ended before worker entry; "
                                        f"events={[event.get('type') for event in events]}, "
                                        f"codes={codes}, storage_reads={len(fetched_paths) - prior_runtime_reads}"
                                    )
                                assert worker_started.result(), "Lexical worker did not start"
                            finally:
                                if not worker_started.done():
                                    worker_started.cancel()
                                    await asyncio.gather(worker_started, return_exceptions=True)
                            await asyncio.wait_for(wire_started.wait(), timeout=5)
                            assert not invocation.done()
                            worker = instance._worker
                            assert worker is not None and not worker.done()
                            assert len(kernel.active_executions()) == 1
                            plan, meter = vars(ctx)["_runtime_model_authority"]
                            assert ctx.original_runtime_model_plan(meter) is plan
                            assert len(fetched_paths) == prior_runtime_reads + 1
                            assert ctx.runtime_attachment_evidence()[0].text == body
                            assert meter.tool_calls == 1 and meter.model_calls == 0
                            assert (await client.post(stop_path)).status_code == 401
                            assert (await client.post(stop_path, headers=foreign_headers)).status_code == 404
                            assert (await client.get(status_path, headers=foreign_headers)).status_code == 404
                            assert await observe(run) == ("running", 0)
                            if disconnected:
                                # Closing the live response closes its unfinished TCP
                                # stream. Do not send an authenticated Stop request.
                                invocation.cancel()
                                with pytest.raises(asyncio.CancelledError):
                                    await invocation
                                packets = original_packets
                                for _ in range(100):
                                    if await observe(run) == ("cancelled", 0):
                                        break
                                    await asyncio.sleep(0.05)
                                assert await observe(run) == ("cancelled", 0)
                            else:
                                response = await client.post(stop_path, headers=owner_headers)
                                assert response.status_code == 202
                                assert response.json() == {
                                    "status": "cancelling", "cancel_requested": True,
                                    "cancellation_confirmed": False,
                                }
                                packets = await asyncio.wait_for(invocation, 5)
                            events = [json.loads(packet[6:]) for packet in packets
                                      if packet.startswith("data: ")]
                            assert events[0]["type"] == "RUN_STARTED"
                            if disconnected:
                                assert not any(event["type"] == "RUN_ERROR" for event in events)
                            else:
                                assert events[-1]["type"] == "RUN_ERROR"
                                assert events[-1]["code"] == "CHAT_STREAM_CANCELLED"
                            assert not any(event["type"] in {"RUN_FINISHED", "TEXT_MESSAGE_CONTENT"}
                                           for event in events)
                            forbidden_provider.assert_not_awaited()
                            assert body not in "".join(packets)
                            assert kernel.active_executions() == {}
                            assert instance._worker is worker and not worker.done()
                            assert not computed.is_set()
                            assert audit_codes == []
                            assert await observe(run) == ("cancelled", 0)
                            confirmed = await client.get(status_path, headers=owner_headers)
                            assert confirmed.status_code == 200
                            assert confirmed.json() == {
                                "status": "cancelled", "cancel_requested": not disconnected,
                                "cancellation_confirmed": not disconnected,
                            }

                            async def fresh_request(label):
                                nonlocal conversation
                                conversation = str(uuid4())
                                async with factory.begin() as session:
                                    await session.execute(text(
                                        "INSERT INTO conversations (conversation_id, tenant_id, user_id) "
                                        "VALUES (CAST(:c AS uuid), CAST(:t AS uuid), CAST(:u AS uuid))"
                                    ), {"c": conversation, "t": tenant, "u": owner})
                                fresh_draft = await write(0, [active_ref], command)
                                assert fresh_draft.success
                                fresh_run = await admit(label, 1, [active_ref], command)
                                assert fresh_run is not None
                                fresh_ctx = await private_context(
                                    fresh_run, document_auth=real_auth, bearer=bearer,
                                )
                                fresh_plan, fresh_meter = vars(fresh_ctx)["_runtime_model_authority"]
                                fresh = ChatExecutionRequest(
                                    context=fresh_ctx, messages=[{"role": "user", "content": command}],
                                    attachment_references=[active_ref], runtime_run_lease=fresh_run,
                                )
                                await runtime._admit_attachments(fresh, fresh_plan, fresh_meter)
                                return fresh_run, fresh_draft, fresh, fresh_plan, fresh_meter

                            overlap, overlap_draft, busy_request, busy_plan, busy_meter = await fresh_request(
                                f"{run_id}-overlap"
                            )
                            with pytest.raises(PermissionError, match="content_source_execution_denied"):
                                await executor.execute(
                                    request=busy_request, decision=document_decision,
                                    plan=busy_plan, meter=busy_meter,
                                )
                            assert busy_meter.tool_calls == 1 and busy_meter.model_calls == 0
                            assert calls == ["search"]
                            assert instance._worker is worker and not worker.done()
                            assert audit_codes == [("failed", "execution_error")]
                            assert await runs.finish(
                                overlap, status="failed", error_code="CHAT_TEST_TERMINAL",
                            )
                            assert await observe(overlap) == ("failed", 0)
                            assert (await repo.get_composer_draft_with_attachments(
                                conversation, tenant, user_id=owner,
                            )).data == overlap_draft.data

                            release.set()
                            await asyncio.wait_for(asyncio.shield(worker), 5)
                            assert computed.is_set() and instance._worker is None
                            assert audit_codes == [("failed", "execution_error")]
                            assert await observe(run) == ("cancelled", 0)

                            conversation = original_conversation
                            assert (await repo.get_composer_draft_with_attachments(
                                conversation, tenant, user_id=owner,
                            )).data == draft.data
                            retry_path = (
                                f"/api/chat/ag-ui/draft-retry/{conversation}/{run.submission_id}"
                            )
                            retry_body = {
                                "submitted_text": command, "attachment_references": [active_ref],
                            }
                            assert (await client.get(retry_path)).status_code == 401
                            assert (await client.get(retry_path, headers=foreign_headers)).status_code == 404
                            assert (await client.post(
                                retry_path, headers=foreign_headers, json=retry_body,
                            )).status_code == 404
                            eligible = await client.get(retry_path, headers=owner_headers)
                            assert eligible.status_code == 200
                            assert eligible.json() == {
                                "submission_id": run.submission_id, "eligible": True,
                                "prepared_revision": None, "prepared_current": False,
                            }
                            assert (await client.post(
                                retry_path, headers=owner_headers,
                                json={**retry_body, "submitted_text": command + " changed"},
                            )).status_code == 409
                            # A changed attachment selection violates the digest
                            # embedded in the original submission identity.
                            for altered_refs in ([], [{**active_ref, "revision": "0" * 64}]):
                                rejected = await client.post(
                                    retry_path, headers=owner_headers,
                                    json={**retry_body, "attachment_references": altered_refs},
                                )
                                assert rejected.status_code == 422
                                assert rejected.json() == {"detail": "Invalid draft retry request"}
                            assert (await repo.get_composer_draft_with_attachments(
                                conversation, tenant, user_id=owner,
                            )).data == draft.data
                            preparations = await asyncio.gather(*(
                                client.post(retry_path, headers=owner_headers, json=retry_body)
                                for _ in range(2)
                            ))
                            assert sorted(item.status_code for item in preparations) == [200, 409]
                            assert next(item for item in preparations if item.status_code == 200).json() == {
                                "submission_id": run.submission_id, "revision": 2,
                            }
                            assert (await repo.get_composer_draft_with_attachments(
                                conversation, tenant, user_id=owner,
                            )).data == {**draft.data, "revision": 2}
                            prepared = await client.get(retry_path, headers=owner_headers)
                            assert prepared.status_code == 200
                            assert prepared.json() == {
                                "submission_id": run.submission_id, "eligible": False,
                                "prepared_revision": 2, "prepared_current": True,
                            }
                            assert await observe(run) == ("cancelled", 0)
                            assert await count_runs(retry_run_id) == 0 and retry_requests == []
                            assert calls == ["search"]
                            retry_payload = {
                                **payload, "runId": retry_run_id,
                                "messages": [{
                                    **payload["messages"][0],
                                    "id": "draft-v2-2-" + draft_attachment_selection_digest([active_ref]),
                                }],
                            }
                            before_retry_reads = len(fetched_paths)
                            retry_packets = await asyncio.wait_for(collect_wire(retry_payload), 8)
                            retry_events = [json.loads(packet[6:]) for packet in retry_packets
                                            if packet.startswith("data: ")]
                            assert retry_events[0]["type"] == "RUN_STARTED"
                            assert retry_events[-1]["type"] == "RUN_FINISHED"
                            assert not any(event["type"] == "RUN_ERROR" for event in retry_events)
                            assert len(retry_requests) == 1 and calls == ["search", "search"]
                            fresh = retry_requests[0]
                            recovery = fresh.runtime_run_lease
                            assert recovery.execution_id != run.execution_id
                            assert recovery.request_id != run.request_id
                            assert recovery.conversation_id == run.conversation_id
                            assert len(fetched_paths) == before_retry_reads + 1
                            fresh_plan, fresh_meter = vars(fresh.context)["_runtime_model_authority"]
                            assert fresh.context.original_runtime_model_plan(fresh_meter) is fresh_plan
                            assert fresh_meter.tool_calls == 1 and fresh_meter.model_calls == 0
                            assert await observe(recovery) == ("completed", 2)
                            owned = await gateway.get_owned_snapshot(fresh.context)
                            assert len(owned.messages) == 2
                            assert owned.messages[0].content == command
                            answer = owned.messages[1].content
                            assert body in answer and "lexical" in answer.lower()
                            assert owned.messages[1].metadata["answer_composition_status"] == "source_observation"
                            assert "".join(event.get("delta", "") for event in retry_events
                                           if event["type"] == "TEXT_MESSAGE_CONTENT") == answer
                            assert (await repo.get_composer_draft_with_attachments(
                                conversation, tenant, user_id=owner,
                            )).data == {"text": "", "revision": 3, "attachment_references": []}
                            replay = await client.post(
                                "/api/chat/ag-ui", headers=owner_headers, json=retry_payload,
                            )
                            assert replay.status_code == 409
                            replay_new_run = await client.post(
                                "/api/chat/ag-ui", headers=owner_headers,
                                json={**retry_payload, "runId": f"{run_id}-replay"},
                            )
                            assert replay_new_run.status_code == 409
                            assert await count_runs(f"{run_id}-replay") == 0
                            assert await count_runs(retry_run_id) == 1
                            assert len(retry_requests) == 1 and calls == ["search", "search"]
                            assert len(fetched_paths) == before_retry_reads + 1
                            assert await observe(recovery) == ("completed", 2)
                            assert await observe(run) == ("cancelled", 0)
                            assert audit_codes == [("failed", "execution_error"), ("success", None)]
                            assert kernel.active_executions() == {}
                            forbidden_provider.assert_not_awaited()
                        finally:
                            release.set()
                            if invocation is not None and not invocation.done():
                                invocation.cancel()
                                await asyncio.gather(invocation, return_exceptions=True)
                            try:
                                if client is not None:
                                    await client.aclose()
                            finally:
                                try:
                                    if server is not None:
                                        server.should_exit = True
                                    if server_task is not None:
                                        try:
                                            await asyncio.wait_for(server_task, timeout=10)
                                        finally:
                                            if not server_task.done():
                                                server_task.cancel()
                                                await asyncio.gather(server_task, return_exceptions=True)
                                finally:
                                    if listener is not None:
                                        listener.close()
                                    conversation = original_conversation
                        assert await observe(run) == ("cancelled", 0)
                        assert (await repo.get_composer_draft_with_attachments(
                            conversation, tenant, user_id=owner,
                        )).data == {"text": "", "revision": 3, "attachment_references": []}
                        assert meter.tool_calls == 1 and meter.model_calls == 0
                        continue
                    if scenario == "post_kernel_revoked":
                        # Interpose a real committed revocation after the actual
                        # kernel returns, before ContentSourceHost publishes.
                        invoke = kernel.execute

                        async def execute_then_revoke(invocation):
                            result = await invoke(invocation)
                            assert result.status == "success"
                            await revoke_session()
                            return result

                        hooks.setattr(kernel, "execute", execute_then_revoke)
                        with pytest.raises(PermissionError):
                            await executor.execute(
                                request=request, decision=document_decision, plan=plan, meter=meter,
                            )
                    else:
                        result = await executor.execute(
                            request=request, decision=document_decision, plan=plan, meter=meter,
                        )
                        assert result.success
                        answer, metadata = await runtime._compose_direct_capability_answer(
                            request, document_decision, plan, meter,
                            result, result.normalized_metadata(),
                        )
                        assert body in answer and "lexical" in answer.lower()
                        assert metadata["answer_composition_status"] == "source_observation"
                        assert metadata["actual_provider"] is None
                        assert metadata["actual_model"] is None
                        assert metadata["structured_content"] == {}
                assert audit_codes == [("success", None)]
                assert meter.tool_calls == 1 and meter.model_calls == 0
                assert kernel.active_executions() == {}
            finally:
                await kernel.cleanup()

            if scenario == "post_kernel_revoked":
                assert await observe(run) == ("running", 0)
                assert (await repo.get_composer_draft_with_attachments(
                    conversation, tenant, user_id=owner,
                )).data == draft.data
                with pytest.raises(PermissionError):
                    await ctx.revalidate_runtime_attachment_session()
                assert await runs.finish(run, status="cancelled")
                assert await observe(run) == ("cancelled", 0)
                continue

            if scenario == "success":
                saved = await runtime._persist_transcript(request, answer, metadata)
                assert saved.success and saved.persisted_messages == 2
                assert await observe(run) == ("completed", 2)
                owned = await gateway.get_owned_snapshot(ctx)
                assert [message.content for message in owned.messages] == [command, answer]
                assert owned.messages[-1].metadata["answer_composition_status"] == "source_observation"
                assert (await repo.get_composer_draft_with_attachments(
                    conversation, tenant, user_id=owner,
                )).data["attachment_references"] == []
                continue

            # Commit a real SQL change AFTER admission and preflight.
            if scenario == "revoked":
                await revoke_session()
            else:
                async with factory.begin() as session:
                    row = await session.get(AuthUser, UUID(owner))
                    assert row is not None
                    row.roles = ["user"]

            # Invoke the repository directly to reach its transactional fence
            # even when the runtime's earlier publication check would deny.
            messages = pair(run, command)
            messages[1].content = answer
            denied = await repo.add_completed_turn(
                *messages, run_lease=run, private_execution=ctx,
            )
            assert not denied.success and denied.error == "attachment_session_denied"
            assert await observe(run) == ("running", 0)
            assert (await repo.get_composer_draft_with_attachments(
                conversation, tenant, user_id=owner,
            )).data == draft.data
            assert not (await readback(run, ctx, messages)).success
            rejected = await runtime._persist_transcript(request, answer, metadata)
            assert not rejected.success and rejected.reason == "attachment_session_denied"
            assert await observe(run) == ("running", 0)
            assert await runs.finish(run, status="cancelled")
            assert await observe(run) == ("cancelled", 0)
            assert (await repo.get_composer_draft_with_attachments(
                conversation, tenant, user_id=owner,
            )).data == draft.data
    finally:
        if live_platform is not None:
            live_platform.reset()
        if engine is not None:
            await engine.dispose()
        try:
            if created:
                async with admin.connect() as conn:
                    await conn.execute(text(f'DROP DATABASE "{db_name}"'))
        finally:
            await admin.dispose()
