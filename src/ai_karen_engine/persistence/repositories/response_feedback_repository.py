"""Atomic response feedback persistence, dormant until schema and API admission.

Caller owns the authenticated transaction and active-session authorization.
The transaction must commit before any returned receipt is exposed externally.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.core.runtime.response_feedback_contract import (
    FeedbackConflict, FeedbackMutation, FeedbackTarget, Rating,
)
from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
    PostgresConversationRepository,
)


@dataclass(frozen=True, slots=True)
class FeedbackReceipt:
    rating: Rating | None
    revision: int


@dataclass(frozen=True, slots=True)
class FeedbackState:
    rating: Rating | None
    revision: int


class FeedbackUnavailable(RuntimeError):
    """Exact response evidence is missing or no longer valid."""


class ResponseFeedbackRepository:
    """One SQL owner for rating CAS and mutation receipts; no learning writes."""

    async def read_current(
        self, session: AsyncSession, *, tenant_id: str, user_id: str,
        target: FeedbackTarget,
    ) -> FeedbackState:
        """Read current state only after locking and verifying the exact response."""
        target.validate_scope(tenant_id=tenant_id, user_id=user_id)
        proof = await PostgresConversationRepository.lock_verified_feedback_response(
            session, tenant_id=tenant_id, user_id=user_id,
            conversation_id=target.conversation_id,
            assistant_message_id=target.assistant_message_id,
        )
        if proof is None:
            raise FeedbackUnavailable("feedback_response_unverified")
        execution, response_digest = proof
        row = (await session.execute(text("""
            SELECT rating, revision, execution_id::text AS execution_id, response_digest
            FROM public.response_feedback
            WHERE tenant_id = CAST(:tenant AS uuid) AND user_id = CAST(:owner AS uuid)
              AND conversation_id = CAST(:conversation AS uuid)
              AND assistant_message_id = CAST(:message AS uuid)
        """), {
            "tenant": tenant_id, "owner": user_id,
            "conversation": target.conversation_id, "message": target.assistant_message_id,
        })).mappings().one_or_none()
        if row is None:
            return FeedbackState(None, 0)
        if row["execution_id"] != execution or row["response_digest"] != response_digest:
            raise FeedbackUnavailable("feedback_response_unverified")
        return FeedbackState(cast(Rating | None, row["rating"]), row["revision"])

    async def mutate(
        self, session: AsyncSession, *, tenant_id: str, user_id: str,
        mutation: FeedbackMutation,
    ) -> FeedbackReceipt:
        digest = mutation.request_digest(tenant_id=tenant_id, user_id=user_id)
        scope = {
            "tenant": tenant_id, "owner": user_id,
            "conversation": mutation.conversation_id,
            "message": mutation.assistant_message_id,
            "key": mutation.idempotency_key, "digest": digest,
            "expected": mutation.expected_revision, "rating": mutation.rating,
        }
        proof = await PostgresConversationRepository.lock_verified_feedback_response(
            session, tenant_id=tenant_id, user_id=user_id,
            conversation_id=mutation.conversation_id,
            assistant_message_id=mutation.assistant_message_id,
        )
        if proof is None:
            raise FeedbackUnavailable("feedback_response_unverified")
        execution, response_digest = proof
        scope.update(execution=execution, response_digest=response_digest)

        # Serialize reused keys even when they target different response rows.
        # Run/transcript locks are acquired first, matching canonical deletion.
        await session.execute(text("""
            SELECT pg_advisory_xact_lock(hashtextextended(
                'response-feedback:' || :tenant || ':' || :owner || ':' || :key, 0
            ))
        """), scope)
        prior = (await session.execute(text("""
            SELECT request_digest, rating, revision, execution_id::text AS execution_id,
                   response_digest
            FROM public.response_feedback_mutation_receipts
            WHERE tenant_id = CAST(:tenant AS uuid) AND user_id = CAST(:owner AS uuid)
              AND idempotency_key = CAST(:key AS uuid)
        """), scope)).mappings().one_or_none()
        if prior is not None:
            if (
                prior["request_digest"] != digest or prior["execution_id"] != execution
                or prior["response_digest"] != response_digest
            ):
                raise FeedbackConflict("feedback_idempotency_conflict")
            return FeedbackReceipt(cast(Rating | None, prior["rating"]), prior["revision"])

        row = (await session.execute(text("""
            SELECT revision, execution_id::text AS execution_id, response_digest
            FROM public.response_feedback
            WHERE tenant_id = CAST(:tenant AS uuid) AND user_id = CAST(:owner AS uuid)
              AND conversation_id = CAST(:conversation AS uuid)
              AND assistant_message_id = CAST(:message AS uuid)
            FOR UPDATE
        """), scope)).mappings().one_or_none()
        if row is not None and (
            row["execution_id"] != execution or row["response_digest"] != response_digest
        ):
            raise FeedbackConflict("feedback_response_conflict")
        revision = mutation.next_revision(0 if row is None else row["revision"])
        scope["revision"] = revision
        if row is None:
            statement = """
                INSERT INTO public.response_feedback
                    (tenant_id, user_id, conversation_id, assistant_message_id,
                     execution_id, response_digest, rating, revision)
                VALUES (CAST(:tenant AS uuid), CAST(:owner AS uuid),
                        CAST(:conversation AS uuid), CAST(:message AS uuid),
                        CAST(:execution AS uuid), :response_digest, :rating, :revision)
                ON CONFLICT DO NOTHING
                RETURNING revision
            """
        else:
            statement = """
                UPDATE public.response_feedback
                SET rating = :rating, revision = :revision, updated_at = clock_timestamp()
                WHERE tenant_id = CAST(:tenant AS uuid) AND user_id = CAST(:owner AS uuid)
                  AND conversation_id = CAST(:conversation AS uuid)
                  AND assistant_message_id = CAST(:message AS uuid)
                  AND execution_id = CAST(:execution AS uuid)
                  AND response_digest = :response_digest AND revision = :expected
                RETURNING revision
            """
        written = (await session.execute(text(statement), scope)).scalar_one_or_none()
        if written != revision:
            raise FeedbackConflict("feedback_revision_conflict")
        await session.execute(text("""
            INSERT INTO public.response_feedback_mutation_receipts
                (tenant_id, user_id, conversation_id, assistant_message_id,
                 execution_id, response_digest, idempotency_key, request_digest,
                 rating, revision)
            VALUES (CAST(:tenant AS uuid), CAST(:owner AS uuid),
                    CAST(:conversation AS uuid), CAST(:message AS uuid),
                    CAST(:execution AS uuid), :response_digest, CAST(:key AS uuid),
                    :digest, :rating, :revision)
        """), scope)
        return FeedbackReceipt(mutation.rating, revision)
