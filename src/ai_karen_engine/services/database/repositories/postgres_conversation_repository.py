"""PostgreSQL-backed conversation repository implementation.

Converges duplicate conversation stores (conversations + chat_conversations)
behind a single canonical interface with tenant scoping.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_karen_engine.persistence.repositories.chat_run_repository import (
    ChatRunLease, draft_attachment_digest_from_submission_id, draft_revision_from_submission_id,
)
from ai_karen_engine.services.database.repositories.conversation_repository import canonical_message_digest

from ai_karen_engine.services.database.repositories.conversation_repository import (
    COMPLETED_ATTACHMENT_RECEIPT_KEY,
    Conversation,
    ConversationCollection,
    ConversationHybridSearchHit,
    ConversationHybridSearchPage,
    ConversationHybridSearchQuery,
    ConversationOrganizationCandidate,
    ConversationQuery,
    ConversationTextSearchHit,
    ConversationTextSearchPage,
    ConversationTextSearchQuery,
    ConversationRepository,
    Message,
    RepositoryResult,
    validate_draft_attachment_references,
    draft_attachment_selection_digest,
    verify_completed_attachment_receipt,
)
from ai_karen_engine.core.runtime.conversation_organization import (
    normalize_collection_description,
    normalize_collection_name,
)
from ai_karen_engine.core.runtime.conversation_title import (
    TITLE_USER_MAX_LENGTH,
    current_title_revision,
    derive_deterministic_conversation_title,
)
from ai_karen_engine.services.database.repositories.observability import (
    instrument_repository,
)

logger = logging.getLogger(__name__)


def _composer_draft_failure_class(exc: Exception) -> str:
    """Return safe operational reason without SQL, identifiers or draft contents.

    SQLAlchemy typically wraps driver failures in .orig; only the PostgreSQL
    SQLSTATE is trusted here, never the exception's string representation.
    """
    original = getattr(exc, "orig", None)
    state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if state == "42P01":
        return "draft_schema_missing"
    if state in ("42501", "28000"):
        return "draft_permission_denied"
    if state in ("42703", "42804", "42P07"):
        return "draft_schema_incompatible"
    if state in ("08000", "08001", "08003", "08006", "57P01"):
        return "database_connection_unavailable"
    if state in ("23503", "23514"):
        return "draft_integrity_failure"
    return "database_failure_unclassified"



_ALLOWED_TURN_FAILURE_CODES = frozenset({
    "chat_run_transcript_scope_mismatch",
    "chat_run_commit_not_authorized",
    "conversation_persona_scope_invalid",
    "conversation_persona_scope_mismatch",
    "message_idempotency_conflict",
    "incomplete_turn_replay",
    "attachment_session_denied",
})


def _repository_failure_class(exc: Exception) -> str:
    """Classify SQL failures without formatting SQLAlchemy's parameters."""
    original = getattr(exc, "orig", None)
    state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if state in ("42501", "28000"):
        return "database_permission_denied"
    if state in ("42P01", "42703", "42804", "42P07"):
        return "database_schema_incompatible"
    if state in ("23503", "23505", "23514"):
        return "database_integrity_failure"
    if state in ("08000", "08001", "08003", "08006", "57P01"):
        return "database_connection_unavailable"
    return "database_failure_unclassified"


def _repository_failure(
    operation: str, exc: Exception, *,
    error_code: str = "conversation_storage_unavailable",
) -> RepositoryResult:
    """One fail-closed boundary for logs and result metadata, without SQL."""
    failure_class = _repository_failure_class(exc)
    logger.error(
        "conversation_repository_operation_failed",
        extra={
            "operation": operation,
            "error_type": type(exc).__name__,
            "failure_class": failure_class,
        },
    )
    return RepositoryResult(
        success=False, error=error_code,
        metadata={"failure_class": failure_class},
    )


class PostgresConversationRepository(ConversationRepository):
    """PostgreSQL conversation repository.

    Canonical source is the migration-owned ``conversations`` + ``messages``
    tables. Conversation ownership is always tenant-scoped. The ``messages``
    table intentionally has no tenant column; message ownership is derived from
    its parent conversation, matching the production RLS policy.
    """

    def __init__(self, session_factory):
        self._session_factory = session_factory
        self._conversation_table = "conversations"
        self._message_table = "messages"

    @staticmethod
    async def lock_verified_feedback_response(
        session: AsyncSession, *, tenant_id: str, user_id: str,
        conversation_id: str, assistant_message_id: str,
    ) -> tuple[str, str] | None:
        """Verify immutable response evidence within an authenticated transaction.

        Return execution ID and canonical digest only. The caller owns
        transaction lifetime, active-session authorization and any rating write.
        Never use this result outside the transaction that holds these locks.
        """
        from ai_karen_engine.persistence.repositories.chat_run_repository import (
            SqlChatRunRepository,
        )

        proof = await SqlChatRunRepository().lock_exact_completed_response(
            tenant_id=tenant_id, user_id=user_id,
            conversation_id=conversation_id, assistant_message_id=assistant_message_id,
            db_session=session,
        )
        if proof is None:
            return None
        execution_id, request_id, digest, user_message_id = proof
        if user_message_id == assistant_message_id:
            return None
        scope = {
            "tenant": tenant_id, "owner": user_id, "conversation": conversation_id,
            "assistant": assistant_message_id, "user_message": user_message_id,
        }
        owner = await session.execute(
            text("""
                SELECT 1 FROM public.conversations
                WHERE conversation_id = CAST(:conversation AS uuid)
                  AND tenant_id = CAST(:tenant AS uuid)
                  AND user_id = CAST(:owner AS uuid)
                FOR SHARE
            """),
            scope,
        )
        if owner.scalar_one_or_none() is None:
            return None
        result = await session.execute(
            text("""
                SELECT message_id::text AS message_id, role, content, message_metadata
                FROM public.messages
                WHERE conversation_id = CAST(:conversation AS uuid)
                  AND message_id IN (CAST(:assistant AS uuid), CAST(:user_message AS uuid))
                ORDER BY message_id
                FOR SHARE
            """),
            scope,
        )
        rows = result.mappings().all()
        if len(rows) != 2:
            return None
        messages = {str(row["message_id"]): row for row in rows}
        for identity, role in ((user_message_id, "user"), (assistant_message_id, "assistant")):
            row = messages.get(identity)
            if row is None or row["role"] != role:
                return None
            try:
                metadata = row["message_metadata"]
                if isinstance(metadata, str):
                    metadata = json.loads(metadata)
                if not isinstance(metadata, dict) or metadata.get("request_id") != request_id:
                    return None
                if role == "assistant" and canonical_message_digest(Message(
                    id=identity, conversation_id=conversation_id, tenant_id=tenant_id,
                    role=role, content=row["content"], metadata=metadata,
                )) != digest:
                    return None
            except (ValueError, TypeError, OverflowError):
                return None
        return execution_id, digest

    async def _session(self) -> AsyncSession:
        return self._session_factory()

    @instrument_repository(
        operation="health_check", repository="PostgresConversationRepository"
    )
    async def health_check(self) -> RepositoryResult:
        try:
            async with await self._session() as session:
                await session.execute(text("SELECT 1"))
            return RepositoryResult(success=True)
        except Exception as exc:
            return _repository_failure("health_check", exc)

    @instrument_repository(
        operation="create_conversation", repository="PostgresConversationRepository"
    )
    async def create_conversation(
        self, conversation: Conversation
    ) -> RepositoryResult[str]:
        start = time.perf_counter()
        try:
            async with await self._session() as session:
                await session.execute(
                    text(
                        f"""
                        INSERT INTO {self._conversation_table}
                            (conversation_id, tenant_id, user_id, session_id, title, is_active,
                             summary, tags, conversation_metadata, created_at, updated_at)
                        VALUES
                            (:id, :tenant_id, :user_id, :session_id, :title, :is_active,
                             :summary, :tags, :metadata, :created_at, :updated_at)
                        """
                    ),
                    {
                        "id": conversation.id,
                        "tenant_id": conversation.tenant_id,
                        "user_id": conversation.user_id,
                        "session_id": conversation.session_id,
                        "title": conversation.title,
                        "is_active": conversation.is_active,
                        "summary": conversation.summary,
                        "tags": conversation.tags,
                        "metadata": json.dumps(conversation.metadata),
                        "created_at": conversation.created_at,
                        "updated_at": conversation.updated_at,
                    },
                )
                await session.commit()
                latency = time.perf_counter() - start
                logger.debug(
                    "create_conversation id=%s latency_ms=%.2f",
                    conversation.id,
                    latency * 1000,
                )
                return RepositoryResult(success=True, data=conversation.id)
        except Exception as exc:
            return _repository_failure("create_conversation", exc)

    @instrument_repository(
        operation="get_conversation", repository="PostgresConversationRepository"
    )
    async def get_conversation(
        self, conversation_id: str, tenant_id: str,
        *, db_session: Optional[AsyncSession] = None,
    ) -> RepositoryResult[Optional[Conversation]]:
        try:
            async with (
                nullcontext(db_session) if db_session is not None else await self._session()
            ) as session:
                result = await session.execute(
                    text(
                        f"""
                        SELECT conversation_id, tenant_id, user_id, session_id, title, is_active,
                               summary, tags, conversation_metadata, created_at, updated_at
                        FROM {self._conversation_table}
                        WHERE conversation_id = :id AND tenant_id = :tenant_id
                        """
                    ),
                    {"id": conversation_id, "tenant_id": tenant_id},
                )
                row = result.fetchone()
                if not row:
                    return RepositoryResult(success=True, data=None)
                return RepositoryResult(
                    success=True,
                    data=self._row_to_conversation(row),
                )
        except Exception as exc:
            return _repository_failure("get_conversation", exc)

    @instrument_repository(
        operation="get_conversation_by_session",
        repository="PostgresConversationRepository",
    )
    async def get_conversation_by_session(
        self,
        session_id: str,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[Optional[Conversation]]:
        try:
            async with await self._session() as session:
                result = await session.execute(
                    text(
                        f"""
                        SELECT conversation_id, tenant_id, user_id, session_id, title, is_active,
                               summary, tags, conversation_metadata, created_at, updated_at
                        FROM {self._conversation_table}
                        WHERE tenant_id = :tenant_id
                          AND user_id = :user_id
                          AND session_id = :session_id
                        ORDER BY updated_at DESC
                        LIMIT 1
                        """
                    ),
                    {
                        "session_id": session_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                    },
                )
                row = result.fetchone()
                if not row:
                    return RepositoryResult(success=True, data=None)
                return RepositoryResult(
                    success=True,
                    data=self._row_to_conversation(row),
                )
        except Exception as exc:
            return _repository_failure("get_conversation_by_session", exc)

    @instrument_repository(
        operation="list_conversations", repository="PostgresConversationRepository"
    )
    async def list_conversations(
        self, query: ConversationQuery
    ) -> RepositoryResult[Sequence[Conversation]]:
        start = time.perf_counter()
        if (query.before_updated_at is None) != (query.before_conversation_id is None):
            return RepositoryResult(success=False, error="invalid_conversation_cursor")
        before_updated_at: Optional[datetime] = None
        before_conversation_id: Optional[str] = None
        if query.before_updated_at is not None:
            if not isinstance(query.before_updated_at, datetime):
                return RepositoryResult(success=False, error="invalid_conversation_cursor")
            before_updated_at = (
                query.before_updated_at.astimezone(timezone.utc).replace(tzinfo=None)
                if query.before_updated_at.tzinfo is not None
                else query.before_updated_at
            )
            try:
                before_conversation_id = str(uuid.UUID(str(query.before_conversation_id)))
            except (ValueError, TypeError, AttributeError):
                return RepositoryResult(success=False, error="invalid_conversation_cursor")
        try:
            clauses = ["tenant_id = :tenant_id"]
            params: Dict[str, Any] = {"tenant_id": query.tenant_id}

            if query.user_id:
                clauses.append("user_id = :user_id")
                params["user_id"] = query.user_id
            if query.is_active is not None:
                clauses.append("is_active = :is_active")
                params["is_active"] = query.is_active
            if query.tags:
                clauses.append("tags @> :tags")
                params["tags"] = query.tags
            if query.created_after:
                clauses.append("created_at >= :created_after")
                params["created_after"] = query.created_after
            collection_uuid: Optional[str] = None
            tenant_uuid: Optional[str] = None
            user_uuid: Optional[str] = None
            if query.collection_id is not None:
                try:
                    collection_uuid = str(uuid.UUID(str(query.collection_id)))
                except (ValueError, TypeError, AttributeError):
                    return RepositoryResult(success=False, error="invalid_conversation_collection_id")
                try:
                    tenant_uuid = str(uuid.UUID(str(query.tenant_id)))
                    if not query.user_id:
                        raise ValueError("missing_user_id")
                    user_uuid = str(uuid.UUID(str(query.user_id)))
                except (ValueError, TypeError, AttributeError):
                    return RepositoryResult(success=False, error="invalid_conversation_collection_scope")
            if before_updated_at is not None and before_conversation_id is not None:
                clauses.append(
                    "(COALESCE(updated_at, created_at, TIMESTAMP '1970-01-01'), conversation_id) < "
                    "(CAST(:before_updated_at AS timestamp), CAST(:before_conversation_id AS uuid))"
                )
                params["before_updated_at"] = before_updated_at
                params["before_conversation_id"] = before_conversation_id
            if collection_uuid is not None:
                clauses.append(
                    "COALESCE(conversation_metadata::jsonb -> 'persona_scope_id', 'null'::jsonb) = 'null'::jsonb"
                )
                clauses.append(
                    f"""EXISTS (
                        SELECT 1 FROM public.conversation_collection_members ccm
                        WHERE ccm.collection_id = CAST(:collection_id AS uuid)
                          AND ccm.conversation_id = {self._conversation_table}.conversation_id
                          AND ccm.tenant_id = {self._conversation_table}.tenant_id
                          AND ccm.user_id = {self._conversation_table}.user_id
                    )"""
                )
                params["collection_id"] = collection_uuid

            where = " AND ".join(clauses)
            sql = f"""
                SELECT conversation_id, tenant_id, user_id, session_id, title, is_active,
                       summary, tags, conversation_metadata, created_at, updated_at
                FROM {self._conversation_table}
                WHERE {where}
                ORDER BY COALESCE(updated_at, created_at, TIMESTAMP '1970-01-01') DESC, conversation_id DESC
                LIMIT :limit OFFSET :offset
            """
            params["limit"] = query.limit
            params["offset"] = 0 if before_updated_at is not None else query.offset

            async with await self._session() as session:
                if collection_uuid is not None:
                    from ai_karen_engine.persistence.postgres.transactions import (
                        apply_authenticated_transaction_context,
                    )

                    await session.execute(text("SET TRANSACTION READ ONLY"))
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )
                result = await session.execute(text(sql), params)
                rows = result.fetchall()
                conversations = [self._row_to_conversation(row) for row in rows]
                latency = time.perf_counter() - start
                logger.debug(
                    "list_conversations returned=%d latency_ms=%.2f",
                    len(conversations),
                    latency * 1000,
                )
                return RepositoryResult(success=True, data=conversations)
        except Exception as exc:
            return _repository_failure("list_conversations", exc)

    @instrument_repository(
        operation="search_owned_text", repository="PostgresConversationRepository"
    )
    async def search_owned_text(self, query: ConversationTextSearchQuery) -> RepositoryResult:
        """Read a bounded ordinary-history page; no metadata or model access.

        The caller must establish authenticated authority. Private-persona
        discovery is excluded. Ordering is deterministic, not a cross-request
        MVCC snapshot.
        """
        try:
            query.validate()
            tenant_id = str(uuid.UUID(query.tenant_id))
            user_id = str(uuid.UUID(query.user_id))
            before_id = str(uuid.UUID(query.before_conversation_id)) if query.before_conversation_id else None
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_search_query")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await apply_authenticated_transaction_context(
                    session, tenant_id=tenant_id, user_id=user_id,
                )
                await session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
                result = await session.execute(
                    text("""
                        WITH owned AS (
                            SELECT c.conversation_id, c.title,
                                   COALESCE(c.updated_at, c.created_at,
                                            TIMESTAMP '1970-01-01') AS sort_at,
                                   strpos(lower(COALESCE(c.title, '')), lower(:needle)) AS title_position
                            FROM conversations c
                            WHERE c.tenant_id = :tenant_id AND c.user_id = :user_id
                              AND c.is_active IS TRUE
                              AND jsonb_typeof(COALESCE(c.conversation_metadata, '{}'::jsonb)) = 'object'
                              AND COALESCE(c.conversation_metadata->'persona_scope_id',
                                           'null'::jsonb) = 'null'::jsonb
                        )
                        SELECT c.conversation_id, left(COALESCE(c.title, ''), 240) AS title,
                               c.sort_at,
                               CASE WHEN c.title_position > 0 THEN 'title' ELSE 'message' END AS match_kind,
                               CASE WHEN c.title_position > 0 THEN
                                   substring(c.title FROM greatest(1, c.title_position - 40) FOR 240)
                                   ELSE m.excerpt END AS excerpt,
                               m.message_id
                        FROM owned c
                        LEFT JOIN LATERAL (
                            SELECT msg.message_id,
                                   substring(msg.content FROM greatest(
                                       1, strpos(lower(msg.content), lower(:needle)) - 40
                                   ) FOR 240) AS excerpt
                            FROM messages msg
                            WHERE msg.conversation_id = c.conversation_id AND c.title_position = 0
                              AND msg.role IN ('user', 'assistant')
                              AND jsonb_typeof(COALESCE(msg.message_metadata, '{}'::jsonb)) = 'object'
                              AND COALESCE(msg.message_metadata->'persona_scope_id',
                                           'null'::jsonb) = 'null'::jsonb
                              AND strpos(lower(msg.content), lower(:needle)) > 0
                            ORDER BY msg.created_at DESC NULLS LAST, msg.message_id DESC
                            LIMIT 1
                        ) m ON TRUE
                        WHERE (c.title_position > 0 OR m.message_id IS NOT NULL)
                          AND (CAST(:before_at AS timestamp) IS NULL OR
                               (c.sort_at, c.conversation_id) <
                               (CAST(:before_at AS timestamp), CAST(:before_id AS uuid)))
                        ORDER BY c.sort_at DESC, c.conversation_id DESC
                        LIMIT :fetch_limit
                    """),
                    {
                        "tenant_id": tenant_id, "user_id": user_id,
                        "needle": query.text.strip(),
                        "before_at": query.before_updated_at, "before_id": before_id,
                        "fetch_limit": query.limit + 1,
                    },
                )
                rows = result.fetchall()
                hits = tuple(
                    ConversationTextSearchHit(
                        conversation_id=str(row.conversation_id), title=row.title,
                        updated_at=row.sort_at, match_kind=row.match_kind, excerpt=row.excerpt,
                        message_id=str(row.message_id) if row.message_id else None,
                    )
                    for row in rows[:query.limit]
                )
                return RepositoryResult(
                    success=True,
                    data=ConversationTextSearchPage(hits=hits, has_more=len(rows) > query.limit),
                )
        except Exception as exc:
            return _repository_failure("search_owned_text", exc)

    @instrument_repository(
        operation="has_owned_conversation_embeddings",
        repository="PostgresConversationRepository",
    )
    async def has_owned_conversation_embeddings(
        self, tenant_id: str, user_id: str,
    ) -> RepositoryResult[bool]:
        """Read-only check whether any owned non-private conversation has vector memory."""
        try:
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_search_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await apply_authenticated_transaction_context(
                    session, tenant_id=tenant_uuid, user_id=user_uuid,
                )
                await session.execute(text("SET LOCAL statement_timeout = '500ms'"))
                result = await session.execute(
                    text("""
                        SELECT EXISTS (
                            SELECT 1
                            FROM memory_items mi
                            JOIN conversations c
                              ON c.conversation_id = mi.conversation_id
                            WHERE c.tenant_id = CAST(:tenant_id AS uuid)
                              AND c.user_id = CAST(:user_id AS uuid)
                              AND mi.tenant_id = CAST(:tenant_id AS uuid)
                              AND mi.user_id = CAST(:user_id AS uuid)
                              AND mi.embeddings IS NOT NULL
                              AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                              AND COALESCE(mi.metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                        ) AS has_vectors
                    """),
                    {"tenant_id": tenant_uuid, "user_id": user_uuid},
                )
                row = result.fetchone()
                return RepositoryResult(success=True, data=bool(getattr(row, "has_vectors", False)))
        except Exception as exc:
            return _repository_failure("has_owned_conversation_embeddings", exc)

    @instrument_repository(
        operation="search_owned_hybrid",
        repository="PostgresConversationRepository",
    )
    async def search_owned_hybrid(
        self, query: ConversationHybridSearchQuery,
    ) -> RepositoryResult[ConversationHybridSearchPage]:
        """Hybrid PostgreSQL lexical + full-text + qualified pgvector search on owned non-private conversations."""
        try:
            query.validate()
            tenant_id = str(uuid.UUID(query.tenant_id))
            user_id = str(uuid.UUID(query.user_id))
            before_id = (
                str(uuid.UUID(query.before_conversation_id))
                if query.before_conversation_id
                else None
            )
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_search_query")

        use_semantic_vec = bool(query.include_semantic and query.query_embedding is not None)
        vector_literal = (
            "[" + ",".join(f"{float(v):.6f}" for v in query.query_embedding) + "]"
            if use_semantic_vec and query.query_embedding is not None
            else None
        )
        semantic_status = (
            "applied"
            if use_semantic_vec
            else ("disabled" if not query.include_semantic else "no_indexed_vectors")
        )
        retrieval_mode = (
            "hybrid_lexical_fts_semantic" if use_semantic_vec else "lexical_and_fts"
        )

        semantic_join_sql = (
            """
            LEFT JOIN LATERAL (
                SELECT mi.memory_id,
                       left(COALESCE(mi.content, ''), 240) AS sem_excerpt,
                       GREATEST(0.0, 1.0 - (mi.embeddings <=> CAST(:query_vec AS vector))) AS cos_sim
                FROM memory_items mi
                WHERE mi.conversation_id = o.conversation_id
                  AND mi.tenant_id = CAST(:tenant_id AS uuid)
                  AND mi.user_id = CAST(:user_id AS uuid)
                  AND COALESCE(mi.metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                  AND mi.embeddings IS NOT NULL
                  AND (1.0 - (mi.embeddings <=> CAST(:query_vec AS vector))) >= 0.45
                ORDER BY mi.embeddings <=> CAST(:query_vec AS vector) ASC
                LIMIT 1
            ) sem_hit ON TRUE
            """
            if use_semantic_vec
            else """
            LEFT JOIN LATERAL (
                SELECT NULL::text AS memory_id,
                       NULL::text AS sem_excerpt,
                       0.0::double precision AS cos_sim
            ) sem_hit ON TRUE
            """
        )

        cursor_sql = (
            """
            WHERE (CAST(:before_at AS timestamp) IS NULL OR
                   (sort_at, conversation_id) < (CAST(:before_at AS timestamp), CAST(:before_id AS uuid)))
            ORDER BY sort_at DESC, conversation_id DESC
            """
            if query.sort == "recent"
            else """
            WHERE (CAST(:before_at AS timestamp) IS NULL OR
                   (relevance_score, sort_at, conversation_id) <
                   (CAST(:before_score AS double precision), CAST(:before_at AS timestamp), CAST(:before_id AS uuid)))
            ORDER BY relevance_score DESC, sort_at DESC, conversation_id DESC
            """
        )

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await apply_authenticated_transaction_context(
                    session, tenant_id=tenant_id, user_id=user_id,
                )
                await session.execute(text("SET LOCAL statement_timeout = '2000ms'"))
                params: Dict[str, Any] = {
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "needle": query.text.strip(),
                    "include_archived": query.include_archived,
                    "updated_after": query.updated_after,
                    "updated_before": query.updated_before,
                    "before_score": float(query.before_score) if query.before_score is not None else None,
                    "before_at": query.before_updated_at,
                    "before_id": before_id,
                    "fetch_limit": query.limit + 1,
                }
                if use_semantic_vec:
                    params["query_vec"] = vector_literal

                result = await session.execute(
                    text(
                        f"""
                        WITH owned AS (
                            SELECT c.conversation_id,
                                   left(COALESCE(c.title, ''), 240) AS title,
                                   COALESCE(c.summary, '') AS summary,
                                   c.is_active,
                                   COALESCE(c.updated_at, c.created_at, TIMESTAMP '1970-01-01') AS sort_at,
                                   strpos(lower(COALESCE(c.title, '')), lower(:needle)) AS title_pos,
                                   strpos(lower(COALESCE(c.summary, '')), lower(:needle)) AS summary_pos
                            FROM conversations c
                            WHERE c.tenant_id = CAST(:tenant_id AS uuid)
                              AND c.user_id = CAST(:user_id AS uuid)
                              AND (:include_archived IS TRUE OR c.is_active IS TRUE)
                              AND jsonb_typeof(COALESCE(c.conversation_metadata, '{{}}'::jsonb)) = 'object'
                              AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                              AND (CAST(:updated_after AS timestamp) IS NULL
                                   OR COALESCE(c.updated_at, c.created_at, TIMESTAMP '1970-01-01') >= CAST(:updated_after AS timestamp))
                              AND (CAST(:updated_before AS timestamp) IS NULL
                                   OR COALESCE(c.updated_at, c.created_at, TIMESTAMP '1970-01-01') <= CAST(:updated_before AS timestamp))
                        ),
                        q AS (
                            SELECT websearch_to_tsquery('english', :needle) AS en_q,
                                   plainto_tsquery('simple', :needle) AS simple_q
                        ),
                        candidates AS (
                            SELECT o.conversation_id,
                                   o.title,
                                   o.summary,
                                   o.is_active,
                                   o.sort_at,
                                   o.title_pos,
                                   o.summary_pos,
                                   (
                                       (numnode(q.en_q) > 0 AND to_tsvector('english', concat_ws(' ', o.title, o.summary)) @@ q.en_q)
                                       OR (numnode(q.simple_q) > 0 AND to_tsvector('simple', concat_ws(' ', o.title, o.summary)) @@ q.simple_q)
                                   ) AS header_fts_matched,
                                   GREATEST(
                                       CASE WHEN numnode(q.en_q) > 0
                                            THEN ts_rank_cd(to_tsvector('english', concat_ws(' ', o.title, o.summary)), q.en_q)
                                            ELSE 0.0 END,
                                       CASE WHEN numnode(q.simple_q) > 0
                                            THEN ts_rank_cd(to_tsvector('simple', concat_ws(' ', o.title, o.summary)), q.simple_q)
                                            ELSE 0.0 END
                                   ) AS header_fts_rank,
                                   msg_hit.message_id,
                                   COALESCE(msg_hit.msg_exact, FALSE) AS msg_exact,
                                   COALESCE(msg_hit.msg_rank, 0.0) AS msg_rank,
                                   msg_hit.msg_excerpt,
                                   COALESCE(sem_hit.cos_sim, 0.0) AS sem_cos_sim,
                                   sem_hit.sem_excerpt
                            FROM owned o
                            CROSS JOIN q
                            LEFT JOIN LATERAL (
                                SELECT msg.message_id,
                                       (strpos(lower(msg.content), lower(:needle)) > 0) AS msg_exact,
                                       GREATEST(
                                           CASE WHEN numnode(q.en_q) > 0
                                                THEN ts_rank_cd(to_tsvector('english', msg.content), q.en_q)
                                                ELSE 0.0 END,
                                           CASE WHEN numnode(q.simple_q) > 0
                                                THEN ts_rank_cd(to_tsvector('simple', msg.content), q.simple_q)
                                                ELSE 0.0 END
                                       ) AS msg_rank,
                                       CASE WHEN strpos(lower(msg.content), lower(:needle)) > 0
                                            THEN substring(msg.content FROM greatest(1, strpos(lower(msg.content), lower(:needle)) - 40) FOR 240)
                                            ELSE left(
                                                COALESCE(
                                                    NULLIF(
                                                        ts_headline(
                                                            'english',
                                                            msg.content,
                                                            CASE WHEN numnode(q.en_q) > 0 THEN q.en_q ELSE q.simple_q END,
                                                            'StartSel="", StopSel="", MaxFragments=1, MaxWords=28, MinWords=8, ShortWord=2'
                                                        ),
                                                        ''
                                                    ),
                                                    left(msg.content, 240)
                                                ),
                                                240
                                            )
                                       END AS msg_excerpt
                                FROM messages msg
                                WHERE msg.conversation_id = o.conversation_id
                                  AND msg.role IN ('user', 'assistant')
                                  AND jsonb_typeof(COALESCE(msg.message_metadata, '{{}}'::jsonb)) = 'object'
                                  AND COALESCE(msg.message_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                                  AND (
                                      strpos(lower(msg.content), lower(:needle)) > 0
                                      OR (numnode(q.en_q) > 0 AND to_tsvector('english', msg.content) @@ q.en_q)
                                      OR (numnode(q.simple_q) > 0 AND to_tsvector('simple', msg.content) @@ q.simple_q)
                                  )
                                ORDER BY (CASE WHEN strpos(lower(msg.content), lower(:needle)) > 0 THEN 0 ELSE 1 END) ASC,
                                         GREATEST(
                                             CASE WHEN numnode(q.en_q) > 0 THEN ts_rank_cd(to_tsvector('english', msg.content), q.en_q) ELSE 0.0 END,
                                             CASE WHEN numnode(q.simple_q) > 0 THEN ts_rank_cd(to_tsvector('simple', msg.content), q.simple_q) ELSE 0.0 END
                                         ) DESC,
                                         msg.created_at DESC NULLS LAST,
                                         msg.message_id DESC
                                LIMIT 1
                            ) msg_hit ON TRUE
                            {semantic_join_sql}
                            WHERE o.title_pos > 0
                               OR o.summary_pos > 0
                               OR (
                                   (numnode(q.en_q) > 0 AND to_tsvector('english', concat_ws(' ', o.title, o.summary)) @@ q.en_q)
                                   OR (numnode(q.simple_q) > 0 AND to_tsvector('simple', concat_ws(' ', o.title, o.summary)) @@ q.simple_q)
                               )
                               OR msg_hit.message_id IS NOT NULL
                               OR COALESCE(sem_hit.cos_sim, 0.0) >= 0.45
                        ),
                        scored AS (
                            SELECT conversation_id,
                                   title,
                                   sort_at,
                                   is_active,
                                   CASE
                                       WHEN title_pos > 0 THEN 'title'
                                       WHEN summary_pos > 0 THEN 'summary'
                                       WHEN msg_exact IS TRUE THEN 'message'
                                       WHEN header_fts_matched OR message_id IS NOT NULL THEN 'fts'
                                       ELSE 'semantic'
                                   END AS match_kind,
                                   array_remove(ARRAY[
                                       CASE WHEN title_pos > 0 THEN 'title_exact' END,
                                       CASE WHEN summary_pos > 0 THEN 'summary_exact' END,
                                       CASE WHEN msg_exact IS TRUE THEN 'message_exact' END,
                                       CASE WHEN header_fts_matched OR (message_id IS NOT NULL AND NOT msg_exact) THEN 'full_text' END,
                                       CASE WHEN sem_cos_sim >= 0.45 THEN 'semantic' END
                                   ], NULL) AS match_signals,
                                   round((
                                       (CASE WHEN title_pos > 0 THEN 3.0 ELSE 0.0 END)
                                       + (CASE WHEN summary_pos > 0 THEN 2.2 ELSE 0.0 END)
                                       + (CASE WHEN msg_exact IS TRUE THEN 2.0 ELSE 0.0 END)
                                       + (CASE WHEN header_fts_matched THEN 0.8 + LEAST(1.5, header_fts_rank * 1.5) ELSE 0.0 END)
                                       + (CASE WHEN message_id IS NOT NULL AND NOT msg_exact THEN 1.0 + LEAST(1.0, msg_rank) ELSE 0.0 END)
                                       + (CASE WHEN sem_cos_sim >= 0.45 THEN sem_cos_sim * 1.25 ELSE 0.0 END)
                                   )::numeric, 6)::double precision AS relevance_score,
                                   CASE
                                       WHEN title_pos > 0 THEN substring(title FROM greatest(1, title_pos - 40) FOR 240)
                                       WHEN summary_pos > 0 THEN substring(summary FROM greatest(1, summary_pos - 40) FOR 240)
                                       WHEN message_id IS NOT NULL THEN left(COALESCE(NULLIF(msg_excerpt, ''), summary, title, ''), 240)
                                       WHEN header_fts_matched THEN left(COALESCE(NULLIF(summary, ''), title, ''), 240)
                                       ELSE left(COALESCE(NULLIF(sem_excerpt, ''), summary, title, ''), 240)
                                   END AS excerpt,
                                   message_id
                            FROM candidates
                        )
                        SELECT conversation_id, title, sort_at, is_active,
                               match_kind, match_signals, relevance_score,
                               excerpt, message_id
                        FROM scored
                        {cursor_sql}
                        LIMIT :fetch_limit
                        """
                    ),
                    params,
                )
                rows = result.fetchall()
                hits = tuple(
                    ConversationHybridSearchHit(
                        conversation_id=str(row.conversation_id),
                        title=row.title or "",
                        updated_at=row.sort_at,
                        is_active=bool(row.is_active),
                        match_kind=row.match_kind,
                        match_signals=tuple(row.match_signals or ()),
                        relevance_score=float(row.relevance_score),
                        excerpt=row.excerpt or "",
                        message_id=str(row.message_id) if row.message_id else None,
                    )
                    for row in rows[:query.limit]
                )
                return RepositoryResult(
                    success=True,
                    data=ConversationHybridSearchPage(
                        hits=hits,
                        has_more=len(rows) > query.limit,
                        retrieval_mode=retrieval_mode,
                        semantic_status=semantic_status,
                    ),
                )
        except Exception as exc:
            return _repository_failure("search_owned_hybrid", exc)

    @instrument_repository(
        operation="count_conversations",
        repository="PostgresConversationRepository",
    )
    async def count_conversations(
        self,
        query: ConversationQuery,
    ) -> RepositoryResult[int]:
        try:
            clauses = ["tenant_id = :tenant_id"]
            params: Dict[str, Any] = {"tenant_id": query.tenant_id}
            if query.user_id:
                clauses.append("user_id = :user_id")
                params["user_id"] = query.user_id
            if query.is_active is not None:
                clauses.append("is_active = :is_active")
                params["is_active"] = query.is_active
            if query.tags:
                clauses.append("tags @> :tags")
                params["tags"] = query.tags
            if query.created_after:
                clauses.append("created_at >= :created_after")
                params["created_after"] = query.created_after
            collection_uuid: Optional[str] = None
            tenant_uuid: Optional[str] = None
            user_uuid: Optional[str] = None
            if query.collection_id is not None:
                try:
                    collection_uuid = str(uuid.UUID(str(query.collection_id)))
                except (ValueError, TypeError, AttributeError):
                    return RepositoryResult(success=False, error="invalid_conversation_collection_id")
                try:
                    tenant_uuid = str(uuid.UUID(str(query.tenant_id)))
                    if not query.user_id:
                        raise ValueError("missing_user_id")
                    user_uuid = str(uuid.UUID(str(query.user_id)))
                except (ValueError, TypeError, AttributeError):
                    return RepositoryResult(success=False, error="invalid_conversation_collection_scope")
                clauses.append(
                    "COALESCE(conversation_metadata::jsonb -> 'persona_scope_id', 'null'::jsonb) = 'null'::jsonb"
                )
                clauses.append(
                    f"""EXISTS (
                        SELECT 1 FROM public.conversation_collection_members ccm
                        WHERE ccm.collection_id = CAST(:collection_id AS uuid)
                          AND ccm.conversation_id = {self._conversation_table}.conversation_id
                          AND ccm.tenant_id = {self._conversation_table}.tenant_id
                          AND ccm.user_id = {self._conversation_table}.user_id
                    )"""
                )
                params["collection_id"] = collection_uuid

            async with await self._session() as session:
                if collection_uuid is not None:
                    from ai_karen_engine.persistence.postgres.transactions import (
                        apply_authenticated_transaction_context,
                    )

                    await session.execute(text("SET TRANSACTION READ ONLY"))
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )
                result = await session.execute(
                    text(
                        f"""
                        SELECT COUNT(*) AS total
                        FROM {self._conversation_table}
                        WHERE {" AND ".join(clauses)}
                        """
                    ),
                    params,
                )
                return RepositoryResult(success=True, data=int(result.scalar_one()))
        except Exception as exc:
            return _repository_failure("count_conversations", exc)

    @instrument_repository(
        operation="update_conversation", repository="PostgresConversationRepository"
    )
    async def update_conversation(
        self, conversation: Conversation
    ) -> RepositoryResult[bool]:
        start = time.perf_counter()
        try:
            async with await self._session() as session:
                result = await session.execute(
                    text(
                        f"""
                        UPDATE {self._conversation_table}
                        SET session_id = :session_id,
                            title = :title,
                            is_active = :is_active,
                            summary = :summary,
                            tags = :tags,
                            conversation_metadata = :metadata,
                            updated_at = :updated_at
                        WHERE conversation_id = :id AND tenant_id = :tenant_id
                          AND COALESCE(conversation_metadata::jsonb ->> 'persona_scope_id', '')
                              = COALESCE(CAST(:expected_persona_scope_id AS text), '')
                        """
                    ),
                    {
                        "id": conversation.id,
                        "tenant_id": conversation.tenant_id,
                        "expected_persona_scope_id": (conversation.metadata or {}).get("persona_scope_id"),
                        "session_id": conversation.session_id,
                        "title": conversation.title,
                        "is_active": conversation.is_active,
                        "summary": conversation.summary,
                        "tags": conversation.tags,
                        "metadata": json.dumps(conversation.metadata),
                        "updated_at": conversation.updated_at,
                    },
                )
                await session.commit()
                latency = time.perf_counter() - start
                logger.debug(
                    "update_conversation id=%s latency_ms=%.2f",
                    conversation.id,
                    latency * 1000,
                )
                return RepositoryResult(success=True, data=result.rowcount > 0)
        except Exception as exc:
            return _repository_failure("update_conversation", exc)

    @instrument_repository(
        operation="update_title_if_eligible",
        repository="PostgresConversationRepository",
    )
    async def update_title_if_eligible(
        self,
        conversation_id: str,
        tenant_id: str,
        *,
        user_id: str,
        title: str,
        expected_title_revision: int,
        title_source: str = "generated",
    ) -> RepositoryResult[bool]:
        """Atomically update a non-user-authored title with CAS revision check."""
        clean_title = " ".join(str(title or "").strip().split())
        if not clean_title or len(clean_title) > TITLE_USER_MAX_LENGTH:
            return RepositoryResult(success=False, error="invalid_conversation_title")
        if title_source not in {"generated", "default"}:
            return RepositoryResult(success=False, error="invalid_conversation_title_source")
        if (
            type(expected_title_revision) is not int
            or expected_title_revision < 0
        ):
            return RepositoryResult(success=False, error="invalid_conversation_title_revision")
        try:
            conv_uuid = str(uuid.UUID(str(conversation_id)))
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_title_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    result = await session.execute(
                        text(
                            f"""
                            UPDATE {self._conversation_table}
                            SET title = :title,
                                conversation_metadata = jsonb_set(
                                    jsonb_set(
                                        COALESCE(conversation_metadata::jsonb, '{{}}'::jsonb),
                                        '{{title_source}}',
                                        to_jsonb(CAST(:title_source AS text)),
                                        true
                                    ),
                                    '{{title_revision}}',
                                    to_jsonb(CAST(:next_revision AS integer)),
                                    true
                                ),
                                updated_at = NOW()
                            WHERE conversation_id = CAST(:conversation_id AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                              AND COALESCE(conversation_metadata::jsonb ->> 'title_source', 'default') <> 'user'
                              AND COALESCE(
                                  CASE
                                      WHEN (COALESCE(conversation_metadata::jsonb, '{{}}'::jsonb) ->> 'title_revision') ~ '^[0-9]+$'
                                      THEN (COALESCE(conversation_metadata::jsonb, '{{}}'::jsonb) ->> 'title_revision')::integer
                                      ELSE 0
                                  END,
                                  0
                              ) = :expected_revision
                            """
                        ),
                        {
                            "conversation_id": conv_uuid,
                            "tenant_id": tenant_uuid,
                            "user_id": user_uuid,
                            "title": clean_title,
                            "title_source": title_source,
                            "expected_revision": expected_title_revision,
                            "next_revision": expected_title_revision + 1,
                        },
                    )
                return RepositoryResult(success=True, data=result.rowcount > 0)
        except Exception as exc:
            return _repository_failure("update_title_if_eligible", exc)

    @instrument_repository(
        operation="update_summary_if_current",
        repository="PostgresConversationRepository",
    )
    async def update_summary_if_current(
        self,
        conversation_id: str,
        tenant_id: str,
        *,
        user_id: str,
        summary_text: str,
        recall_envelope: Dict[str, Any],
        expected_message_count: int,
        expected_last_message_id: Optional[str],
        expected_persona_scope_id: Optional[str] = None,
    ) -> RepositoryResult[bool]:
        """Atomically persist conversation summary iff transcript count & tail message match."""
        if expected_persona_scope_id is not None:
            return RepositoryResult(success=False, error="private_persona_summary_denied")
        clean_summary = " ".join(str(summary_text or "").strip().split())
        if not clean_summary or len(clean_summary) > 240:
            return RepositoryResult(success=False, error="invalid_conversation_summary")
        if not isinstance(recall_envelope, dict):
            return RepositoryResult(success=False, error="invalid_conversation_summary")
        if type(expected_message_count) is not int or expected_message_count < 1:
            return RepositoryResult(success=False, error="invalid_conversation_summary_revision")
        try:
            conv_uuid = str(uuid.UUID(str(conversation_id)))
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
            last_msg_uuid = str(uuid.UUID(str(expected_last_message_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_summary_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        stored_envelope = {
            **recall_envelope,
            "stored_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }

        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    owner = await session.execute(
                        text(
                            f"""
                            SELECT conversation_id, conversation_metadata
                            FROM {self._conversation_table}
                            WHERE conversation_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tid AS uuid)
                              AND user_id = CAST(:uid AS uuid)
                            FOR UPDATE
                            """
                        ),
                        {"cid": conv_uuid, "tid": tenant_uuid, "uid": user_uuid},
                    )
                    owner_row = owner.fetchone()
                    if owner_row is None:
                        return RepositoryResult(success=True, data=False)
                    raw_meta = owner_row.conversation_metadata
                    if isinstance(raw_meta, str):
                        raw_meta = json.loads(raw_meta)
                    if isinstance(raw_meta, dict) and raw_meta.get("persona_scope_id") is not None:
                        return RepositoryResult(success=False, error="private_persona_summary_denied")

                    count_res = await session.execute(
                        text(
                            """
                            SELECT COUNT(*)::integer AS msg_count
                            FROM messages
                            WHERE conversation_id = CAST(:cid AS uuid)
                              AND role IN ('user', 'assistant')
                            """
                        ),
                        {"cid": conv_uuid},
                    )
                    count_row = count_res.fetchone()
                    actual_count = int(getattr(count_row, "msg_count", 0) or 0)
                    if actual_count != expected_message_count:
                        return RepositoryResult(success=True, data=False)

                    tail_res = await session.execute(
                        text(
                            """
                            SELECT message_id
                            FROM messages
                            WHERE conversation_id = CAST(:cid AS uuid)
                              AND role IN ('user', 'assistant')
                            ORDER BY created_at DESC NULLS LAST,
                                     CASE role WHEN 'assistant' THEN 0 WHEN 'user' THEN 1 ELSE 2 END ASC,
                                     message_id DESC
                            LIMIT 1
                            """
                        ),
                        {"cid": conv_uuid},
                    )
                    tail_row = tail_res.fetchone()
                    actual_tail = str(getattr(tail_row, "message_id", "") or "")
                    if actual_tail != last_msg_uuid:
                        return RepositoryResult(success=True, data=False)

                    updated = await session.execute(
                        text(
                            f"""
                            UPDATE {self._conversation_table}
                            SET summary = :summary,
                                conversation_metadata = jsonb_set(
                                    COALESCE(conversation_metadata::jsonb, '{{}}'::jsonb),
                                    '{{recall_summary_v1}}',
                                    CAST(:envelope AS jsonb),
                                    true
                                )
                            WHERE conversation_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tid AS uuid)
                              AND user_id = CAST(:uid AS uuid)
                              AND COALESCE(conversation_metadata::jsonb ->> 'persona_scope_id', '') = ''
                            """
                        ),
                        {
                            "cid": conv_uuid,
                            "tid": tenant_uuid,
                            "uid": user_uuid,
                            "summary": clean_summary,
                            "envelope": json.dumps(stored_envelope),
                        },
                    )
                return RepositoryResult(success=True, data=updated.rowcount > 0)
        except Exception as exc:
            return _repository_failure("update_summary_if_current", exc)

    @instrument_repository(
        operation="delete_conversation", repository="PostgresConversationRepository"
    )
    async def delete_conversation(
        self, conversation_id: str, tenant_id: str, *, user_id: str
    ) -> RepositoryResult[bool]:
        """Atomically delete one owned conversation AND its run event evidence.

        Lock ordering is run rows before conversation rows, matching atomic
        chat completion. The event journal cascades from the run ledger.
        Never leave an audit/replay payload behind after transcript erasure.
        """
        start = time.perf_counter()
        if not user_id:
            # This is an intentional authorization denial, not a database
            # exception. Preserve the contract without serializing an error.
            return RepositoryResult(
                success=False, error="conversation_deletion_owner_required",
            )
        try:
            async with await self._session() as session:
                async with session.begin():
                    scope = {
                        "id": conversation_id, "tenant_id": tenant_id,
                        "user_id": user_id,
                    }
                    # Enforce RLS for the same owning principal in this
                    # transaction, even if the pooled session was reused.
                    await session.execute(
                        text("SELECT set_config('app.current_tenant_id', :value, true)"),
                        {"value": tenant_id},
                    )
                    await session.execute(
                        text("SELECT set_config('app.current_user_id', :value, true)"),
                        {"value": user_id},
                    )
                    # A database not yet migrated to CK-07 has no run ledger.
                    # Check actual schema capability, never use a broad
                    # exception fallback that could hide a failed deletion.
                    ledger = await session.execute(
                        text("SELECT to_regclass('public.runtime_chat_runs')"),
                    )
                    if ledger.scalar_one_or_none() is not None:
                        await session.execute(
                            text(f"""
                                DELETE FROM public.runtime_chat_runs AS r
                                WHERE r.tenant_id = CAST(:tenant_id AS uuid)
                                  AND r.user_id = CAST(:user_id AS uuid)
                                  AND r.conversation_id = CAST(:id AS uuid)
                                  AND EXISTS (
                                    SELECT 1 FROM {self._conversation_table} AS c
                                    WHERE c.conversation_id = r.conversation_id
                                      AND c.tenant_id = r.tenant_id
                                      AND c.user_id = r.user_id
                                  )
                            """),
                            scope,
                        )
                    result = await session.execute(
                        text(f"""
                            DELETE FROM {self._conversation_table}
                            WHERE conversation_id = :id
                              AND tenant_id = :tenant_id
                              AND user_id = :user_id
                        """),
                        scope,
                    )
                    deleted = result.rowcount > 0
                latency = time.perf_counter() - start
                logger.debug(
                    "delete_conversation id=%s latency_ms=%.2f",
                    conversation_id, latency * 1000,
                )
                return RepositoryResult(success=True, data=deleted)
        except Exception as exc:
            return _repository_failure("delete_conversation", exc)

    @instrument_repository(
        operation="get_composer_draft", repository="PostgresConversationRepository"
    )
    async def get_composer_draft(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
    ) -> RepositoryResult[Dict[str, Any]]:
        return await self._get_composer_draft(
            conversation_id, tenant_id, user_id=user_id, include_attachments=False,
        )

    @instrument_repository(
        operation="get_composer_draft_with_attachments", repository="PostgresConversationRepository"
    )
    async def get_composer_draft_with_attachments(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
    ) -> RepositoryResult[Dict[str, Any]]:
        return await self._get_composer_draft(
            conversation_id, tenant_id, user_id=user_id, include_attachments=True,
        )

    async def _get_composer_draft(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
        include_attachments: bool,
    ) -> RepositoryResult[Dict[str, Any]]:
        """Read only an authorized unsent draft; never expose another user."""
        try:
            async with await self._session() as session:
                async with session.begin():
                    params = {
                        "conversation": conversation_id,
                        "tenant": tenant_id,
                        "owner": user_id,
                    }
                    await session.execute(
                        text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                        params,
                    )
                    await session.execute(
                        text("SELECT set_config('app.current_user_id', :owner, true)"),
                        params,
                    )
                    owned = await session.execute(
                        text("""
                            SELECT 1 FROM public.conversations
                            WHERE conversation_id = CAST(:conversation AS uuid)
                              AND tenant_id = CAST(:tenant AS uuid)
                              AND user_id = CAST(:owner AS uuid)
                        """),
                        params,
                    )
                    if owned.scalar_one_or_none() is None:
                        return RepositoryResult(success=False, error="conversation_not_found")
                    query = await session.execute(
                        text("""
                            SELECT draft_text, revision, attachment_references
                            FROM public.conversation_composer_drafts
                            WHERE conversation_id = CAST(:conversation AS uuid)
                              AND tenant_id = CAST(:tenant AS uuid)
                              AND user_id = CAST(:owner AS uuid)
                        """),
                        params,
                    )
                    row = query.mappings().one_or_none()
                    references = validate_draft_attachment_references(
                        row["attachment_references"] if row else []
                    )
                    if references and not include_attachments:
                        return RepositoryResult(success=False, error="composer_attachment_client_required")
                    return RepositoryResult(
                        success=True,
                        data={
                            "text": row["draft_text"] if row else "",
                            "revision": int(row["revision"]) if row else 0,
                            **({"attachment_references": references} if include_attachments else {}),
                        },
                    )
        except Exception as exc:
            # Only a bounded SQLSTATE-derived class crosses this repository
            # boundary. No SQL, draft text, endpoint, or exception string.
            failure_class = _composer_draft_failure_class(exc)
            logger.error("get_composer_draft failed", extra={
                "error_type": type(exc).__name__,
                "failure_class": failure_class,
            })
            return RepositoryResult(
                success=False,
                error="composer_draft_storage_unavailable",
                metadata={"failure_class": failure_class},
            )

    @instrument_repository(
        operation="put_composer_draft", repository="PostgresConversationRepository"
    )
    async def put_composer_draft(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
        content: str, expected_revision: int,
    ) -> RepositoryResult[Dict[str, Any]]:
        return await self._put_composer_draft(
            conversation_id, tenant_id, user_id=user_id, content=content,
            expected_revision=expected_revision, attachment_references=None,
        )

    @instrument_repository(
        operation="put_composer_draft_with_attachments", repository="PostgresConversationRepository"
    )
    async def put_composer_draft_with_attachments(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
        content: str, expected_revision: int,
        attachment_references: list[dict[str, str]],
    ) -> RepositoryResult[Dict[str, Any]]:
        try:
            references = validate_draft_attachment_references(attachment_references)
        except ValueError:
            return RepositoryResult(success=False, error="composer_attachment_invalid")
        return await self._put_composer_draft(
            conversation_id, tenant_id, user_id=user_id, content=content,
            expected_revision=expected_revision, attachment_references=references,
        )

    @staticmethod
    async def lock_matching_submission_draft(
        session: AsyncSession, *, tenant_id: str, user_id: str,
        conversation_id: str, revision: int, submitted_text: Optional[str],
        attachment_references: Optional[list[dict[str, str]]] = None,
    ) -> bool:
        """Lock the exact draft revision, text and ordered reference selection."""
        selected = validate_draft_attachment_references(
            [] if attachment_references is None else attachment_references
        )
        result = await session.execute(text("""
            SELECT draft_text FROM public.conversation_composer_drafts
            WHERE tenant_id = CAST(:tenant AS uuid)
              AND user_id = CAST(:owner AS uuid)
              AND conversation_id = CAST(:conversation AS uuid)
              AND revision = :revision
              AND attachment_references = CAST(:attachments AS jsonb)
            FOR UPDATE
        """), {
            "tenant": tenant_id, "owner": user_id,
            "conversation": conversation_id, "revision": revision,
            "attachments": json.dumps(selected),
        })
        saved = result.scalar_one_or_none()
        return (
            isinstance(saved, str) and isinstance(submitted_text, str)
            and bool(saved.strip()) and saved.strip() == submitted_text.strip()
        )

    async def _put_composer_draft(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
        content: str, expected_revision: int,
        attachment_references: Optional[list[dict[str, str]]],
    ) -> RepositoryResult[Dict[str, Any]]:
        """One SQL CAS boundary prevents stale windows overwriting newer drafts.

        A draft never creates a conversation, model execution, message, or
        memory record. The parent FK owns deletion and prevents orphan writes.
        """
        if (
            not isinstance(content, str)
            or len(content) > 65536
            or len(content.encode("utf-8")) > 262144
            or type(expected_revision) is not int
            or expected_revision < 0
            or expected_revision > 9223372036854775805
        ):
            return RepositoryResult(success=False, error="composer_draft_invalid")
        try:
            async with await self._session() as session:
                async with session.begin():
                    params = {
                        "conversation": conversation_id,
                        "tenant": tenant_id,
                        "owner": user_id,
                        "content": content,
                        "expected": expected_revision,
                        "attachments": json.dumps(attachment_references or []),
                        "attachment_aware": attachment_references is not None,
                    }
                    await session.execute(
                        text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                        params,
                    )
                    await session.execute(
                        text("SELECT set_config('app.current_user_id', :owner, true)"),
                        params,
                    )
                    owned = await session.execute(
                        text("""
                            SELECT 1 FROM public.conversations
                            WHERE conversation_id = CAST(:conversation AS uuid)
                              AND tenant_id = CAST(:tenant AS uuid)
                              AND user_id = CAST(:owner AS uuid)
                            FOR KEY SHARE
                        """),
                        params,
                    )
                    if owned.scalar_one_or_none() is None:
                        return RepositoryResult(success=False, error="conversation_not_found")
                    # Lock live canonical metadata rows in deterministic order.
                    # This validates references only; runtime must reauthorize bytes.
                    for reference in sorted(attachment_references or [], key=lambda item: item["source_id"]):
                        matched = await session.execute(
                            text("""
                                SELECT file_id FROM public.files
                                WHERE file_id = :source_id
                                  AND tenant_id = :tenant
                                  AND owner_user_id = CAST(:owner AS uuid)
                                  AND sha256 = :revision
                                  AND deleted_at IS NULL
                                FOR SHARE
                            """),
                            {**params, **reference},
                        )
                        if matched.scalar_one_or_none() is None:
                            return RepositoryResult(success=False, error="composer_attachment_unavailable")
                    statement = await session.execute(
                        text("""
                            INSERT INTO public.conversation_composer_drafts AS d
                              (conversation_id, tenant_id, user_id,
                               draft_text, revision, updated_at, attachment_references)
                            SELECT CAST(:conversation AS uuid),
                                   CAST(:tenant AS uuid), CAST(:owner AS uuid),
                                   :content, 1, clock_timestamp(), CAST(:attachments AS jsonb)
                            WHERE :expected = 0 OR EXISTS (
                                SELECT 1 FROM public.conversation_composer_drafts
                                WHERE conversation_id = CAST(:conversation AS uuid)
                                  AND tenant_id = CAST(:tenant AS uuid)
                                  AND user_id = CAST(:owner AS uuid)
                                  AND revision = :expected
                            )
                            ON CONFLICT (conversation_id) DO UPDATE
                            SET draft_text = EXCLUDED.draft_text,
                                attachment_references = EXCLUDED.attachment_references,
                                revision = d.revision + 1,
                                updated_at = clock_timestamp()
                            WHERE d.tenant_id = EXCLUDED.tenant_id
                              AND d.user_id = EXCLUDED.user_id
                              AND d.revision = :expected
                              AND (:attachment_aware OR d.attachment_references = '[]'::jsonb)
                            RETURNING revision, draft_text, attachment_references
                        """),
                        params,
                    )
                    result = statement.mappings().one_or_none()
                    if result is None:
                        return RepositoryResult(
                            success=False, error="composer_draft_revision_conflict",
                        )
                    return RepositoryResult(success=True, data={
                        "text": result["draft_text"],
                        "revision": int(result["revision"]),
                        **({"attachment_references": validate_draft_attachment_references(result["attachment_references"])}
                           if attachment_references is not None else {}),
                    })
        except Exception as exc:
            # Only a bounded SQLSTATE-derived class crosses this repository
            # boundary. No SQL, draft text, endpoint, or exception string.
            failure_class = _composer_draft_failure_class(exc)
            logger.error("put_composer_draft failed", extra={
                "error_type": type(exc).__name__,
                "failure_class": failure_class,
            })
            return RepositoryResult(
                success=False,
                error="composer_draft_storage_unavailable",
                metadata={"failure_class": failure_class},
            )

    @instrument_repository(
        operation="add_message", repository="PostgresConversationRepository"
    )
    async def add_message(self, message: Message) -> RepositoryResult[str]:
        """Append a tenant-owned message with retry-safe deterministic identity.

        The INSERT is tenant-scoped atomically through the parent conversation.
        When the deterministic message id already exists, the existing row is
        accepted only if tenant, conversation, role, and content match exactly.
        Conflicting reuse fails closed.
        """
        start = time.perf_counter()
        try:
            async with await self._session() as session:
                result = await session.execute(
                    text(
                        f"""
                        INSERT INTO {self._message_table}
                            (message_id, conversation_id, role, content,
                             message_metadata, created_at)
                        SELECT
                            :id, c.conversation_id, :role, :content,
                            :metadata, :created_at
                        FROM {self._conversation_table} c
                        WHERE c.conversation_id = :conversation_id
                          AND c.tenant_id = :tenant_id
                          AND COALESCE(c.conversation_metadata::jsonb ->> 'persona_scope_id', '')
                              = COALESCE(CAST(:persona_scope_id AS text), '')
                        FOR SHARE OF c
                        ON CONFLICT (message_id) DO NOTHING
                        """
                    ),
                    {
                        "id": message.id,
                        "conversation_id": message.conversation_id,
                        "tenant_id": message.tenant_id,
                        "role": message.role,
                        "content": message.content,
                        "metadata": json.dumps(message.metadata),
                        "persona_scope_id": message.metadata.get("persona_scope_id"),
                        "created_at": message.created_at,
                    },
                )
                if result.rowcount == 1:
                    await session.commit()
                    latency = time.perf_counter() - start
                    logger.debug(
                        "add_message id=%s latency_ms=%.2f",
                        message.id,
                        latency * 1000,
                    )
                    return RepositoryResult(
                        success=True,
                        data=message.id,
                        metadata={"idempotent_replay": False},
                    )

                existing_result = await session.execute(
                    text(
                        f"""
                        SELECT m.message_id, m.role, m.content
                        FROM {self._message_table} m
                        JOIN {self._conversation_table} c
                          ON m.conversation_id = c.conversation_id
                        WHERE m.message_id = :id
                          AND m.conversation_id = :conversation_id
                          AND c.tenant_id = :tenant_id
                        """
                    ),
                    {
                        "id": message.id,
                        "conversation_id": message.conversation_id,
                        "tenant_id": message.tenant_id,
                    },
                )
                existing = existing_result.fetchone()
                if (
                    existing is not None
                    and str(existing.role) == str(message.role)
                    and str(existing.content) == str(message.content)
                ):
                    await session.commit()
                    return RepositoryResult(
                        success=True,
                        data=message.id,
                        metadata={"idempotent_replay": True},
                    )

                await session.rollback()
                return RepositoryResult(
                    success=False,
                    error=(
                        "message_idempotency_conflict"
                        if existing is not None
                        else "conversation_not_found_or_tenant_mismatch"
                    ),
                )
        except Exception as exc:
            return _repository_failure("add_message", exc)

    @instrument_repository(
        operation="add_completed_turn", repository="PostgresConversationRepository"
    )
    @instrument_repository(
        operation="read_committed_turn", repository="PostgresConversationRepository",
    )
    async def read_committed_turn(
        self,
        *,
        conversation_id: str,
        tenant_id: str,
        user_id: str,
        request_id: str,
        correlation_id: str,
        session_id: Optional[str],
        user_message_id: str,
        assistant_message_id: str,
        user_text: str,
        assistant_text: str,
        persona_scope_id: Optional[str] = None,
        private_execution: Optional["ChatExecutionContext"] = None,
        run_lease: Optional["ChatRunLease"] = None,
        expected_assistant_digest: Optional[str] = None,
    ) -> RepositoryResult[bool]:
        """Read back the exact transaction outcome without changing finality.

        A parent FOR SHARE lock waits for a concurrent completed-turn writer's
        FOR UPDATE lock, so an interrupted post-commit session close cannot
        cause a premature negative observation. The same transaction enforces
        tenant/user RLS context before any message is inspected.
        """
        if not all((
            conversation_id, tenant_id, user_id, request_id, correlation_id,
            user_message_id, assistant_message_id, user_text, assistant_text,
        )) or user_message_id == assistant_message_id:
            return RepositoryResult(success=False, error="invalid_committed_turn_scope")
        if run_lease is not None and (
            run_lease.tenant_id != tenant_id
            or run_lease.user_id != user_id
            or run_lease.conversation_id != conversation_id
            or run_lease.request_id != request_id
            or run_lease.correlation_id != correlation_id
        ):
            return RepositoryResult(success=False, error="invalid_committed_turn_scope")

        # For a leased run, missing or conflicting transcript evidence alone
        # cannot distinguish cancellation from a damaged completed receipt.
        missing = RepositoryResult(
            success=run_lease is None, data=False if run_lease is None else None,
            error=None if run_lease is None else "chat_run_finality_unverified",
        )
        try:
            async with await self._session() as session:
                async with session.begin():
                    scope = {
                        "conversation": conversation_id,
                        "tenant": tenant_id,
                        "owner": user_id,
                        "user_message": user_message_id,
                        "assistant_message": assistant_message_id,
                    }
                    from ai_karen_engine.persistence.postgres.transactions import (
                        apply_authenticated_transaction_context,
                    )
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_id, user_id=user_id,
                    )
                    if private_execution is not None:
                        from ai_karen_engine.core.runtime.chat_runtime_contract import (
                            ChatExecutionContext,
                        )
                        if (
                            type(private_execution) is not ChatExecutionContext
                            or private_execution.tenant_id != tenant_id
                            or private_execution.user_id != user_id
                            or private_execution.conversation_id != conversation_id
                            or private_execution.request_id != request_id
                            or private_execution.correlation_id != correlation_id
                            or private_execution.session_id != session_id
                            or not private_execution.has_runtime_attachment_scope()
                        ):
                            raise PermissionError("attachment_session_denied")
                        await private_execution.revalidate_runtime_attachment_session(
                            db_session=session,
                        )
                    owner = await session.execute(
                        text("""
                            SELECT 1 FROM public.conversations
                            WHERE conversation_id = CAST(:conversation AS uuid)
                              AND tenant_id = CAST(:tenant AS uuid)
                              AND user_id = CAST(:owner AS uuid)
                            FOR SHARE
                        """),
                        scope,
                    )
                    if owner.scalar_one_or_none() is None:
                        return missing
                    found = await session.execute(
                        text("""
                            SELECT m.message_id::text AS message_id,
                                   m.conversation_id::text AS conversation_id,
                                   m.role, m.content, m.message_metadata
                            FROM public.messages AS m
                            WHERE m.conversation_id = CAST(:conversation AS uuid)
                              AND m.message_id IN (
                                  CAST(:user_message AS uuid),
                                  CAST(:assistant_message AS uuid)
                              )
                            FOR SHARE
                        """),
                        scope,
                    )
                    rows = {
                        str(row["message_id"]): row
                        for row in found.mappings().all()
                    }
                    if len(rows) != 2:
                        return missing
                    expected = (
                        (user_message_id, "user", user_text, "user"),
                        (assistant_message_id, "assistant", assistant_text, "assistant"),
                    )
                    assistant_digest: str | None = None
                    canonical_user: Message | None = None
                    for message_id, role, content, actor in expected:
                        row = rows.get(message_id)
                        if row is None or row["role"] != role or row["content"] != content:
                            return missing
                        meta = row["message_metadata"]
                        if isinstance(meta, str):
                            meta = json.loads(meta)
                        if not isinstance(meta, dict) or not (
                            str(row["conversation_id"]) == conversation_id
                            and meta.get("source") == "chat_runtime"
                            and meta.get("transcript_actor") == actor
                            and meta.get("request_id") == request_id
                            and meta.get("correlation_id") == correlation_id
                            and meta.get("session_id") == session_id
                            and meta.get("conversation_id") == conversation_id
                            and meta.get("authorized_user_id") == user_id
                            and meta.get("persona_scope_id") == persona_scope_id
                        ):
                            return missing
                        if role == "user":
                            canonical_user = Message(
                                id=message_id, conversation_id=conversation_id,
                                tenant_id=tenant_id, role=role, content=content,
                                metadata=meta,
                            )
                        elif COMPLETED_ATTACHMENT_RECEIPT_KEY in meta:
                            if (
                                canonical_user is None
                                or run_lease is None
                                or run_lease.submission_id is None
                                or private_execution is None
                            ):
                                return missing
                            references = [
                                {"source_id": item["source_id"], "revision": item["revision"]}
                                for item in private_execution.runtime_attachment_documents()
                            ]
                            if not verify_completed_attachment_receipt(
                                meta[COMPLETED_ATTACHMENT_RECEIPT_KEY], canonical_user,
                                run_lease.submission_id, references,
                            ):
                                return missing
                        if role == "assistant" and (
                            run_lease is not None or expected_assistant_digest is not None
                        ):
                            assistant_digest = canonical_message_digest(Message(
                                id=message_id, conversation_id=conversation_id,
                                tenant_id=tenant_id, role=role, content=content,
                                metadata=meta,
                            ))
                    if (
                        expected_assistant_digest is not None
                        and assistant_digest != expected_assistant_digest
                    ):
                        return RepositoryResult(
                            success=False, error="committed_turn_digest_mismatch",
                        )
                    if run_lease is not None:
                        from ai_karen_engine.persistence.repositories.chat_run_repository import (
                            SqlChatRunRepository,
                        )
                        if assistant_digest is None or not await SqlChatRunRepository().committed_turn(
                            run_lease, user_message_id=user_message_id,
                            assistant_message_id=assistant_message_id,
                            expected_assistant_digest=assistant_digest, db_session=session,
                        ):
                            return missing
                    return RepositoryResult(success=True, data=True)
        except Exception as exc:
            logger.warning(
                "committed_turn_reconciliation_unavailable",
                extra={"error_type": type(exc).__name__},
            )
            return RepositoryResult(
                success=False, error="committed_turn_reconciliation_unavailable",
            )

    async def add_completed_turn(
        self, user_message: Message, assistant_message: Message,
        *, run_lease: Optional[ChatRunLease] = None,
        private_execution: Optional[ChatExecutionContext] = None,
    ) -> RepositoryResult[int]:
        """Commit both messages under one locked, tenant-owned transaction."""
        if (
            user_message.role != "user" or assistant_message.role != "assistant"
            or user_message.conversation_id != assistant_message.conversation_id
            or user_message.tenant_id != assistant_message.tenant_id
            or user_message.id == assistant_message.id
            or not user_message.metadata.get("authorized_user_id")
            or user_message.metadata.get("authorized_user_id") != assistant_message.metadata.get("authorized_user_id")
            or user_message.metadata.get("persona_scope_id") != assistant_message.metadata.get("persona_scope_id")
        ):
            return RepositoryResult(success=False, error="invalid_completed_turn")
        commit_boundary_reached = False
        try:
            async with await self._session() as session:
                async with session.begin():
                    if private_execution is not None:
                        try:
                            from ai_karen_engine.core.runtime.chat_runtime_contract import (
                                ChatExecutionContext,
                            )
                            if (
                                type(private_execution) is not ChatExecutionContext
                                or private_execution.tenant_id != user_message.tenant_id
                                or private_execution.user_id != user_message.metadata["authorized_user_id"]
                                or private_execution.conversation_id != user_message.conversation_id
                                or private_execution.request_id != user_message.metadata.get("request_id")
                                or private_execution.correlation_id != user_message.metadata.get("correlation_id")
                                or private_execution.request_id != assistant_message.metadata.get("request_id")
                                or private_execution.correlation_id != assistant_message.metadata.get("correlation_id")
                                or not private_execution.has_runtime_attachment_scope()
                            ):
                                raise PermissionError("attachment_session_denied")
                            from ai_karen_engine.persistence.postgres.transactions import (
                                apply_authenticated_transaction_context,
                            )
                            await apply_authenticated_transaction_context(
                                session, tenant_id=private_execution.tenant_id,
                                user_id=private_execution.user_id,
                            )
                            await private_execution.revalidate_runtime_attachment_session(
                                db_session=session,
                            )
                        except Exception:
                            raise ValueError("attachment_session_denied") from None
                    submitted_references: list[dict[str, str]] = []
                    if COMPLETED_ATTACHMENT_RECEIPT_KEY in user_message.metadata:
                        raise ValueError("attachment_session_denied")
                    if (
                        COMPLETED_ATTACHMENT_RECEIPT_KEY in assistant_message.metadata
                        and (
                            run_lease is None
                            or draft_attachment_digest_from_submission_id(run_lease.submission_id) is None
                        )
                    ):
                        raise ValueError("attachment_session_denied")
                    if run_lease is not None:
                        # A v2 receipt can only complete with the original verified
                        # attachment scope, not a caller's replacement references.
                        attachment_digest = draft_attachment_digest_from_submission_id(
                            run_lease.submission_id
                        )
                        if attachment_digest is not None:
                            try:
                                if private_execution is None:
                                    raise PermissionError("attachment_session_denied")
                                submitted_references = validate_draft_attachment_references([
                                    {"source_id": item["source_id"], "revision": item["revision"]}
                                    for item in private_execution.runtime_attachment_documents()
                                ])
                                if (
                                    run_lease.submission_id is None
                                    or draft_attachment_selection_digest(submitted_references) != attachment_digest
                                    or not verify_completed_attachment_receipt(
                                        assistant_message.metadata.get(COMPLETED_ATTACHMENT_RECEIPT_KEY),
                                        user_message, run_lease.submission_id, submitted_references,
                                    )
                                ):
                                    raise PermissionError("attachment_session_denied")
                            except Exception:
                                raise ValueError("attachment_session_denied") from None
                        # Validate the lease before installing its scope.
                        if (
                            user_message.tenant_id != run_lease.tenant_id
                            or user_message.conversation_id != run_lease.conversation_id
                            or user_message.metadata.get("authorized_user_id") != run_lease.user_id
                            or user_message.metadata.get("request_id") != run_lease.request_id
                            or assistant_message.metadata.get("request_id") != run_lease.request_id
                            or user_message.metadata.get("correlation_id") != run_lease.correlation_id
                            or assistant_message.metadata.get("correlation_id") != run_lease.correlation_id
                        ):
                            raise ValueError("chat_run_transcript_scope_mismatch")
                        from ai_karen_engine.persistence.postgres.transactions import (
                            apply_authenticated_transaction_context,
                        )
                        await apply_authenticated_transaction_context(
                            session, tenant_id=run_lease.tenant_id, user_id=run_lease.user_id,
                        )
                        # Lock run FIRST, then conversation. The stop endpoint
                        # locks the same row. The winner defines linearizable
                        # terminal truth for both transcript messages.
                        authorized = await session.execute(
                            text("""
                                SELECT execution_id
                                FROM public.runtime_chat_runs
                                WHERE execution_id = CAST(:execution AS uuid)
                                  AND tenant_id = CAST(:tenant AS uuid)
                                  AND user_id = CAST(:owner AS uuid)
                                  AND conversation_id = CAST(:conversation AS uuid)
                                  AND request_id = :request_id
                                  AND correlation_id = :correlation_id
                                  AND submission_id IS NOT DISTINCT FROM :submission_id
                                  AND lease_token = CAST(:token AS uuid)
                                  AND lease_expires_at > NOW()
                                  AND status = 'running'
                                  AND cancel_requested_at IS NULL
                                FOR UPDATE
                            """),
                            {
                                "execution": run_lease.execution_id,
                                "tenant": run_lease.tenant_id,
                                "owner": run_lease.user_id,
                                "conversation": run_lease.conversation_id,
                                "request_id": run_lease.request_id,
                                "correlation_id": run_lease.correlation_id,
                                "submission_id": run_lease.submission_id,
                                "token": run_lease.lease_token,
                            },
                        )
                        if authorized.scalar_one_or_none() is None:
                            raise ValueError("chat_run_commit_not_authorized")
                    # Serialize concurrent replay attempts on the parent row.
                    owner = await session.execute(
                        text("""
                            SELECT conversation_id, conversation_metadata FROM conversations
                            WHERE conversation_id = :conversation_id
                              AND tenant_id = :tenant_id
                              AND user_id = :user_id
                            FOR UPDATE
                        """),
                        {"conversation_id": user_message.conversation_id,
                         "tenant_id": user_message.tenant_id,
                         "user_id": user_message.metadata["authorized_user_id"]},
                    )
                    owner_row = owner.fetchone()
                    if owner_row is None:
                        return RepositoryResult(
                            success=False,
                            error="conversation_not_found_or_tenant_mismatch",
                        )
                    stored_metadata = owner_row.conversation_metadata
                    if isinstance(stored_metadata, str):
                        stored_metadata = json.loads(stored_metadata)
                    if not isinstance(stored_metadata, dict):
                        raise ValueError("conversation_persona_scope_invalid")
                    # The parent row is locked before both transcript writes.
                    # An empty session-bootstrap shell may be claimed once.
                    # Never infer sharing from an older untagged message.
                    stored_scope_id = stored_metadata.get("persona_scope_id")
                    requested_scope_id = user_message.metadata.get("persona_scope_id")
                    if stored_scope_id is None and requested_scope_id:
                        previous = await session.execute(
                            text("""
                                SELECT message_id FROM messages
                                WHERE conversation_id = :conversation_id
                                LIMIT 1
                            """),
                            {"conversation_id": user_message.conversation_id},
                        )
                        if previous.fetchone() is not None:
                            raise ValueError("conversation_persona_scope_mismatch")
                        await session.execute(
                            text("""
                                UPDATE conversations
                                SET conversation_metadata = jsonb_set(
                                    COALESCE(conversation_metadata::jsonb, '{}'::jsonb),
                                    '{persona_scope_id}', to_jsonb(CAST(:scope AS text)), true
                                )
                                WHERE conversation_id = :conversation_id
                                  AND tenant_id = :tenant_id
                                  AND user_id = :user_id
                            """),
                            {
                                "scope": requested_scope_id,
                                "conversation_id": user_message.conversation_id,
                                "tenant_id": user_message.tenant_id,
                                "user_id": user_message.metadata["authorized_user_id"],
                            },
                        )
                    elif stored_scope_id != requested_scope_id:
                        raise ValueError("conversation_persona_scope_mismatch")
                    persisted = 0
                    for message in (user_message, assistant_message):
                        inserted = await session.execute(
                            text("""
                                INSERT INTO messages (
                                    message_id, conversation_id, role, content,
                                    message_metadata, created_at
                                ) VALUES (
                                    :id, :conversation_id, :role, :content,
                                    :metadata, :created_at
                                )
                                ON CONFLICT (message_id) DO NOTHING
                            """),
                            {"id": message.id,
                             "conversation_id": message.conversation_id,
                             "role": message.role,
                             "content": message.content,
                             "metadata": json.dumps(message.metadata),
                             "created_at": message.created_at},
                        )
                        if inserted.rowcount == 1:
                            persisted += 1
                            continue
                        existing = await session.execute(
                            text("""
                                SELECT conversation_id, role, content,
                                       message_metadata
                                FROM messages WHERE message_id = :id
                            """),
                            {"id": message.id},
                        )
                        row = existing.fetchone()
                        stored_meta = row.message_metadata if row is not None else None
                        if isinstance(stored_meta, str):
                            stored_meta = json.loads(stored_meta)
                        if (
                            row is None
                            or str(row.conversation_id) != message.conversation_id
                            or str(row.role) != message.role
                            or str(row.content) != message.content
                            or not isinstance(stored_meta, dict)
                            or stored_meta != message.metadata
                        ):
                            raise ValueError("message_idempotency_conflict")
                    if persisted == 1:
                        # A complete turn is never allowed to repair an orphan
                        # from the obsolete non-atomic write path implicitly.
                        raise ValueError("incomplete_turn_replay")
                    if run_lease is not None:
                        # Same PostgreSQL transaction as both message inserts.
                        # A concurrent stop must win BEFORE this commit or it
                        # returns 409 after the completed record is durable.
                        finished = await session.execute(
                            text("""
                                UPDATE public.runtime_chat_runs
                                SET status = 'completed',
                                    user_message_id = CAST(:user_message_id AS uuid),
                                    assistant_message_id = CAST(:assistant_message_id AS uuid),
                                    assistant_message_digest = :assistant_message_digest,
                                    terminal_at = NOW(),
                                    updated_at = NOW(),
                                    lease_token = NULL,
                                    lease_expires_at = NULL
                                WHERE execution_id = CAST(:execution AS uuid)
                                  AND tenant_id = CAST(:tenant AS uuid)
                                  AND user_id = CAST(:owner AS uuid)
                                  AND conversation_id = CAST(:conversation AS uuid)
                                  AND request_id = :request_id
                                  AND correlation_id = :correlation_id
                                  AND lease_token = CAST(:token AS uuid)
                                  AND lease_expires_at > clock_timestamp()
                                  AND status = 'running'
                                  AND cancel_requested_at IS NULL
                                RETURNING execution_id
                            """),
                            {
                                "user_message_id": user_message.id,
                                "assistant_message_id": assistant_message.id,
                                "assistant_message_digest": canonical_message_digest(assistant_message),
                                "execution": run_lease.execution_id,
                                "tenant": run_lease.tenant_id,
                                "owner": run_lease.user_id,
                                "conversation": run_lease.conversation_id,
                                "request_id": run_lease.request_id,
                                "correlation_id": run_lease.correlation_id,
                                "token": run_lease.lease_token,
                            },
                        )
                        if finished.scalar_one_or_none() is None:
                            raise ValueError("chat_run_commit_not_authorized")
                        # Retire only the submitted draft revision, in the same
                        # commit as the completed transcript and ledger receipt.
                        # A newer draft (including attachments) remains untouched.
                        draft_revision = draft_revision_from_submission_id(run_lease.submission_id)
                        if draft_revision is not None and await self.lock_matching_submission_draft(
                            session, tenant_id=run_lease.tenant_id,
                            user_id=run_lease.user_id,
                            conversation_id=run_lease.conversation_id,
                            revision=draft_revision, submitted_text=user_message.content,
                            **({"attachment_references": submitted_references} if submitted_references else {}),
                        ):
                            await session.execute(text("""
                                UPDATE public.conversation_composer_drafts
                                SET draft_text = '', attachment_references = '[]'::jsonb,
                                    revision = revision + 1, updated_at = clock_timestamp()
                                WHERE tenant_id = CAST(:tenant AS uuid)
                                  AND user_id = CAST(:owner AS uuid)
                                  AND conversation_id = CAST(:conversation AS uuid)
                                  AND revision = :revision
                                  AND attachment_references = CAST(:attachments AS jsonb)
                            """), {
                                "tenant": run_lease.tenant_id, "owner": run_lease.user_id,
                                "conversation": run_lease.conversation_id, "revision": draft_revision,
                                "attachments": json.dumps(submitted_references),
                            })
                    if persisted == 2:
                        auto_title = None
                        if stored_metadata.get("title_source") in (None, "default"):
                            auto_title = derive_deterministic_conversation_title(
                                user_message.content, assistant_message.content,
                            )
                        if auto_title:
                            next_rev = current_title_revision(stored_metadata) + 1
                            await session.execute(
                                text(f"""
                                    UPDATE {self._conversation_table}
                                    SET title = CASE
                                            WHEN (title IS NULL OR btrim(title) = ''
                                                  OR lower(btrim(title)) IN ('new conversation', 'new chat', 'untitled conversation', 'untitled chat'))
                                                 AND COALESCE(conversation_metadata::jsonb ->> 'title_source', 'default') IN ('', 'default')
                                            THEN :auto_title
                                            ELSE title
                                        END,
                                        conversation_metadata = CASE
                                            WHEN (title IS NULL OR btrim(title) = ''
                                                  OR lower(btrim(title)) IN ('new conversation', 'new chat', 'untitled conversation', 'untitled chat'))
                                                 AND COALESCE(conversation_metadata::jsonb ->> 'title_source', 'default') IN ('', 'default')
                                            THEN jsonb_set(
                                                jsonb_set(
                                                    COALESCE(conversation_metadata::jsonb, '{{}}'::jsonb),
                                                    '{{title_source}}',
                                                    '"generated"'::jsonb,
                                                    true
                                                ),
                                                '{{title_revision}}',
                                                to_jsonb(CAST(:next_rev AS integer)),
                                                true
                                            )
                                            ELSE conversation_metadata
                                        END,
                                        updated_at = NOW()
                                    WHERE conversation_id = :conversation_id
                                      AND tenant_id = :tenant_id
                                      AND user_id = :user_id
                                """),
                                {
                                    "auto_title": auto_title,
                                    "next_rev": next_rev,
                                    "conversation_id": user_message.conversation_id,
                                    "tenant_id": user_message.tenant_id,
                                    "user_id": user_message.metadata["authorized_user_id"],
                                },
                            )
                        else:
                            await session.execute(
                                text(f"""
                                    UPDATE {self._conversation_table}
                                    SET updated_at = NOW()
                                    WHERE conversation_id = :conversation_id
                                      AND tenant_id = :tenant_id
                                      AND user_id = :user_id
                                """),
                                {
                                    "conversation_id": user_message.conversation_id,
                                    "tenant_id": user_message.tenant_id,
                                    "user_id": user_message.metadata["authorized_user_id"],
                                },
                            )
                    # Only the transaction exit can commit this staged pair.
                    # An exception during commit or later cleanup is uncertain;
                    # an earlier exception cannot have committed this attempt.
                    commit_boundary_reached = True
                return RepositoryResult(
                    success=True, data=persisted,
                    metadata={"idempotent_replay": persisted == 0},
                )
        except ValueError as exc:
            if (
                not commit_boundary_reached
                and len(exc.args) == 1
                and isinstance(exc.args[0], str)
                and exc.args[0] in _ALLOWED_TURN_FAILURE_CODES
            ):
                return RepositoryResult(success=False, error=exc.args[0])
            result = _repository_failure(
                "add_completed_turn", exc, error_code="completed_turn_write_failed",
            )
            result.metadata["commit_outcome_uncertain"] = commit_boundary_reached
            return result
        except Exception as exc:
            result = _repository_failure(
                "add_completed_turn", exc, error_code="completed_turn_write_failed",
            )
            result.metadata["commit_outcome_uncertain"] = commit_boundary_reached
            return result

    @instrument_repository(
        operation="get_messages", repository="PostgresConversationRepository"
    )
    async def get_messages(
        self,
        conversation_id: str,
        tenant_id: str,
        limit: int = 100,
        offset: int = 0,
        *,
        newest_first: bool = False,
        db_session: Optional[AsyncSession] = None,
    ) -> RepositoryResult[List[Message]]:
        start = time.perf_counter()
        # Static, controlled SQL ordering only. Never interpolate request
        # fields into query text. Reverse ordering is the exact inverse of
        # the chronological order, including role and message-id ties.
        order = (
            "ORDER BY m.created_at DESC, "
            "CASE m.role WHEN 'user' THEN 0 WHEN 'assistant' THEN 1 ELSE 2 END DESC, "
            "m.message_id DESC"
            if newest_first else
            "ORDER BY m.created_at ASC, "
            "CASE m.role WHEN 'user' THEN 0 WHEN 'assistant' THEN 1 ELSE 2 END ASC, "
            "m.message_id ASC"
        )
        try:
            async with (
                nullcontext(db_session) if db_session is not None else await self._session()
            ) as session:
                result = await session.execute(
                    text(
                        f"""
                        SELECT m.message_id, m.conversation_id, m.role, m.content,
                               m.message_metadata, m.created_at,
                               c.tenant_id
                        FROM {self._message_table} m
                        JOIN {self._conversation_table} c
                          ON m.conversation_id = c.conversation_id
                        WHERE m.conversation_id = :conversation_id
                          AND c.tenant_id = :tenant_id
                        -- Single canonical tie-breaker and controlled direction.
                        {order}
                        LIMIT :limit OFFSET :offset
                        """
                    ),
                    {
                        "conversation_id": conversation_id,
                        "tenant_id": tenant_id,
                        "limit": limit,
                        "offset": offset,
                    },
                )
                rows = result.fetchall()
                messages = [self._row_to_message(row) for row in rows]
                latency = time.perf_counter() - start
                logger.debug(
                    "get_messages conversation_id=%s returned=%d latency_ms=%.2f",
                    conversation_id,
                    len(messages),
                    latency * 1000,
                )
                return RepositoryResult(success=True, data=messages)
        except Exception as exc:
            return _repository_failure("get_messages", exc)

    @instrument_repository(
        operation="update_message", repository="PostgresConversationRepository"
    )
    async def update_message(self, message: Message) -> RepositoryResult[bool]:
        """Update a message only through a tenant-owned parent conversation."""
        start = time.perf_counter()
        try:
            async with await self._session() as session:
                result = await session.execute(
                    text(
                        f"""
                        UPDATE {self._message_table} m
                        SET content = :content,
                            message_metadata = :metadata
                        FROM {self._conversation_table} c
                        WHERE m.message_id = :id
                          AND m.conversation_id = c.conversation_id
                          AND c.tenant_id = :tenant_id
                        """
                    ),
                    {
                        "id": message.id,
                        "tenant_id": message.tenant_id,
                        "content": message.content,
                        "metadata": json.dumps(message.metadata),
                    },
                )
                await session.commit()
                latency = time.perf_counter() - start
                logger.debug(
                    "update_message id=%s latency_ms=%.2f",
                    message.id,
                    latency * 1000,
                )
                return RepositoryResult(success=True, data=result.rowcount > 0)
        except Exception as exc:
            return _repository_failure("update_message", exc)

    @instrument_repository(
        operation="delete_message", repository="PostgresConversationRepository"
    )
    async def delete_message(
        self, message_id: str, tenant_id: str
    ) -> RepositoryResult[bool]:
        start = time.perf_counter()
        try:
            async with await self._session() as session:
                result = await session.execute(
                    text(
                        f"""
                        DELETE FROM {self._message_table}
                        WHERE message_id = :id
                          AND conversation_id IN (
                              SELECT conversation_id FROM {self._conversation_table}
                              WHERE tenant_id = :tenant_id
                          )
                        """
                    ),
                    {"id": message_id, "tenant_id": tenant_id},
                )
                await session.commit()
                latency = time.perf_counter() - start
                logger.debug(
                    "delete_message id=%s latency_ms=%.2f",
                    message_id,
                    latency * 1000,
                )
                return RepositoryResult(success=True, data=result.rowcount > 0)
        except Exception as exc:
            return _repository_failure("delete_message", exc)

    @staticmethod
    def _is_unique_violation(exc: Exception) -> bool:
        original = getattr(exc, "orig", None)
        state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
        if state == "23505":
            return True
        return "UniqueViolation" in type(exc).__name__ or (
            original is not None and "UniqueViolation" in type(original).__name__
        )

    @staticmethod
    async def _collections_schema_ready(session: AsyncSession) -> bool:
        res = await session.execute(
            text(
                """
                SELECT to_regclass('public.conversation_collections') IS NOT NULL
                   AND to_regclass('public.conversation_collection_members') IS NOT NULL
                """
            )
        )
        return bool(res.scalar_one_or_none())

    @instrument_repository(
        operation="list_collections", repository="PostgresConversationRepository"
    )
    async def list_collections(
        self,
        tenant_id: str,
        user_id: str,
        *,
        include_archived_members: bool = True,
    ) -> RepositoryResult[tuple[ConversationCollection, ...]]:
        try:
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await apply_authenticated_transaction_context(
                    session, tenant_id=tenant_uuid, user_id=user_uuid,
                )
                await session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
                if not await self._collections_schema_ready(session):
                    return RepositoryResult(
                        success=False, error="conversation_collections_storage_unavailable",
                    )

                col_res = await session.execute(
                    text(
                        """
                        SELECT collection_id::text AS collection_id,
                               tenant_id::text AS tenant_id,
                               user_id::text AS user_id,
                               name,
                               description,
                               created_at,
                               updated_at
                        FROM public.conversation_collections
                        WHERE tenant_id = CAST(:tenant_id AS uuid)
                          AND user_id = CAST(:user_id AS uuid)
                        ORDER BY updated_at DESC, collection_id DESC
                        """
                    ),
                    {"tenant_id": tenant_uuid, "user_id": user_uuid},
                )
                col_rows = col_res.fetchall()
                if not col_rows:
                    return RepositoryResult(success=True, data=())

                mem_res = await session.execute(
                    text(
                        f"""
                        SELECT ccm.collection_id::text AS collection_id,
                               c.conversation_id::text AS conversation_id
                        FROM public.conversation_collection_members ccm
                        JOIN {self._conversation_table} c
                          ON c.conversation_id = ccm.conversation_id
                         AND c.tenant_id = ccm.tenant_id
                         AND c.user_id = ccm.user_id
                        WHERE ccm.tenant_id = CAST(:tenant_id AS uuid)
                          AND ccm.user_id = CAST(:user_id AS uuid)
                          AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                          AND (:include_archived IS TRUE OR c.is_active IS TRUE)
                        ORDER BY ccm.added_at DESC, c.conversation_id DESC
                        """
                    ),
                    {
                        "tenant_id": tenant_uuid,
                        "user_id": user_uuid,
                        "include_archived": bool(include_archived_members),
                    },
                )
                members_by_col: Dict[str, List[str]] = {}
                for mrow in mem_res.fetchall():
                    members_by_col.setdefault(str(mrow.collection_id), []).append(
                        str(mrow.conversation_id)
                    )

                collections = tuple(
                    ConversationCollection(
                        collection_id=str(row.collection_id),
                        tenant_id=str(row.tenant_id),
                        user_id=str(row.user_id),
                        name=str(row.name),
                        description=row.description,
                        created_at=row.created_at,
                        updated_at=row.updated_at,
                        conversation_ids=tuple(members_by_col.get(str(row.collection_id), ())),
                        conversation_count=len(members_by_col.get(str(row.collection_id), ())),
                    )
                    for row in col_rows
                )
                return RepositoryResult(success=True, data=collections)
        except Exception as exc:
            return _repository_failure("list_collections", exc)

    @instrument_repository(
        operation="create_collection", repository="PostgresConversationRepository"
    )
    async def create_collection(
        self,
        *,
        tenant_id: str,
        user_id: str,
        name: str,
        description: Optional[str] = None,
        conversation_ids: Sequence[str] = (),
    ) -> RepositoryResult[ConversationCollection]:
        try:
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
            clean_name = normalize_collection_name(name)
            clean_desc = normalize_collection_description(description)
        except ValueError as err:
            code = str(err)
            if code in {"invalid_collection_name", "invalid_collection_description"}:
                return RepositoryResult(success=False, error=code)
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")
        except (TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")

        norm_conv_ids: List[str] = []
        seen_cids: set[str] = set()
        if len(conversation_ids) > 100:
            return RepositoryResult(success=False, error="invalid_collection_members")
        for raw_cid in conversation_ids:
            try:
                cid_norm = str(uuid.UUID(str(raw_cid)))
            except (ValueError, TypeError, AttributeError):
                return RepositoryResult(success=False, error="invalid_collection_members")
            if cid_norm not in seen_cids:
                seen_cids.add(cid_norm)
                norm_conv_ids.append(cid_norm)

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        collection_id = str(uuid.uuid4())
        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )

                    if norm_conv_ids:
                        check_res = await session.execute(
                            text(
                                f"""
                                SELECT conversation_id::text AS conversation_id,
                                       COALESCE(conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb AS is_ordinary
                                FROM {self._conversation_table}
                                WHERE conversation_id::text = ANY(:cids)
                                  AND tenant_id = CAST(:tenant_id AS uuid)
                                  AND user_id = CAST(:user_id AS uuid)
                                """
                            ),
                            {
                                "cids": norm_conv_ids,
                                "tenant_id": tenant_uuid,
                                "user_id": user_uuid,
                            },
                        )
                        found = {str(r.conversation_id): bool(r.is_ordinary) for r in check_res.fetchall()}
                        for cid_norm in norm_conv_ids:
                            if cid_norm not in found:
                                return RepositoryResult(success=False, error="conversation_not_found")
                            if not found[cid_norm]:
                                return RepositoryResult(
                                    success=False, error="private_persona_collection_denied",
                                )

                    ins_res = await session.execute(
                        text(
                            """
                            INSERT INTO public.conversation_collections (
                                collection_id, tenant_id, user_id, name, normalized_name, description
                            )
                            VALUES (
                                CAST(:cid AS uuid),
                                CAST(:tenant_id AS uuid),
                                CAST(:user_id AS uuid),
                                :name,
                                lower(:name),
                                :description
                            )
                            RETURNING collection_id::text AS collection_id,
                                      tenant_id::text AS tenant_id,
                                      user_id::text AS user_id,
                                      name,
                                      description,
                                      created_at,
                                      updated_at
                            """
                        ),
                        {
                            "cid": collection_id,
                            "tenant_id": tenant_uuid,
                            "user_id": user_uuid,
                            "name": clean_name,
                            "description": clean_desc,
                        },
                    )
                    row = ins_res.fetchone()

                    for cid_norm in norm_conv_ids:
                        await session.execute(
                            text(
                                """
                                INSERT INTO public.conversation_collection_members (
                                    collection_id, conversation_id, tenant_id, user_id
                                )
                                VALUES (
                                    CAST(:col_id AS uuid),
                                    CAST(:conv_id AS uuid),
                                    CAST(:tenant_id AS uuid),
                                    CAST(:user_id AS uuid)
                                )
                                ON CONFLICT (collection_id, conversation_id) DO NOTHING
                                """
                            ),
                            {
                                "col_id": collection_id,
                                "conv_id": cid_norm,
                                "tenant_id": tenant_uuid,
                                "user_id": user_uuid,
                            },
                        )

                    return RepositoryResult(
                        success=True,
                        data=ConversationCollection(
                            collection_id=str(row.collection_id),
                            tenant_id=str(row.tenant_id),
                            user_id=str(row.user_id),
                            name=str(row.name),
                            description=row.description,
                            created_at=row.created_at,
                            updated_at=row.updated_at,
                            conversation_ids=tuple(norm_conv_ids),
                            conversation_count=len(norm_conv_ids),
                        ),
                    )
        except Exception as exc:
            if self._is_unique_violation(exc):
                return RepositoryResult(success=False, error="collection_name_conflict")
            return _repository_failure("create_collection", exc)

    @instrument_repository(
        operation="rename_collection", repository="PostgresConversationRepository"
    )
    async def rename_collection(
        self,
        collection_id: str,
        *,
        tenant_id: str,
        user_id: str,
        name: str,
        description: Optional[str] = None,
        update_description: bool = False,
    ) -> RepositoryResult[Optional[ConversationCollection]]:
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
            clean_name = normalize_collection_name(name)
            clean_desc = (
                normalize_collection_description(description) if update_description else None
            )
        except ValueError as err:
            code = str(err)
            if code in {"invalid_collection_name", "invalid_collection_description"}:
                return RepositoryResult(success=False, error=code)
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")
        except (TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )
                    upd_res = await session.execute(
                        text(
                            """
                            UPDATE public.conversation_collections
                            SET name = :name,
                                normalized_name = lower(:name),
                                description = CASE
                                    WHEN :update_desc IS TRUE THEN :description
                                    ELSE description
                                END,
                                updated_at = NOW()
                            WHERE collection_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            RETURNING collection_id::text AS collection_id,
                                      tenant_id::text AS tenant_id,
                                      user_id::text AS user_id,
                                      name,
                                      description,
                                      created_at,
                                      updated_at
                            """
                        ),
                        {
                            "cid": col_uuid,
                            "tenant_id": tenant_uuid,
                            "user_id": user_uuid,
                            "name": clean_name,
                            "description": clean_desc,
                            "update_desc": bool(update_description),
                        },
                    )
                    row = upd_res.fetchone()
                    if row is None:
                        return RepositoryResult(success=True, data=None)
                    mem_res = await session.execute(
                        text(
                            f"""
                            SELECT c.conversation_id::text AS conversation_id
                            FROM public.conversation_collection_members ccm
                            JOIN {self._conversation_table} c
                              ON c.conversation_id = ccm.conversation_id
                             AND c.tenant_id = ccm.tenant_id
                             AND c.user_id = ccm.user_id
                            WHERE ccm.collection_id = CAST(:cid AS uuid)
                              AND ccm.tenant_id = CAST(:tenant_id AS uuid)
                              AND ccm.user_id = CAST(:user_id AS uuid)
                              AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                            ORDER BY ccm.added_at DESC, c.conversation_id DESC
                            """
                        ),
                        {"cid": col_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                    )
                    conv_ids = tuple(str(r.conversation_id) for r in mem_res.fetchall())
                    return RepositoryResult(
                        success=True,
                        data=ConversationCollection(
                            collection_id=str(row.collection_id),
                            tenant_id=str(row.tenant_id),
                            user_id=str(row.user_id),
                            name=str(row.name),
                            description=row.description,
                            created_at=row.created_at,
                            updated_at=row.updated_at,
                            conversation_ids=conv_ids,
                            conversation_count=len(conv_ids),
                        ),
                    )
        except Exception as exc:
            if self._is_unique_violation(exc):
                return RepositoryResult(success=False, error="collection_name_conflict")
            return _repository_failure("rename_collection", exc)

    @instrument_repository(
        operation="delete_collection", repository="PostgresConversationRepository"
    )
    async def delete_collection(
        self,
        collection_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[bool]:
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )
                    res = await session.execute(
                        text(
                            """
                            DELETE FROM public.conversation_collections
                            WHERE collection_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            """
                        ),
                        {"cid": col_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                    )
                    return RepositoryResult(success=True, data=res.rowcount > 0)
        except Exception as exc:
            return _repository_failure("delete_collection", exc)

    @instrument_repository(
        operation="add_collection_member", repository="PostgresConversationRepository"
    )
    async def add_collection_member(
        self,
        collection_id: str,
        conversation_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[bool]:
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
            conv_uuid = str(uuid.UUID(str(conversation_id)))
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )
                    col_owner = await session.execute(
                        text(
                            """
                            SELECT 1 FROM public.conversation_collections
                            WHERE collection_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            """
                        ),
                        {"cid": col_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                    )
                    if col_owner.scalar_one_or_none() is None:
                        return RepositoryResult(success=False, error="collection_not_found")

                    conv_res = await session.execute(
                        text(
                            f"""
                            SELECT COALESCE(conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb AS is_ordinary
                            FROM {self._conversation_table}
                            WHERE conversation_id = CAST(:conv_id AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            """
                        ),
                        {"conv_id": conv_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                    )
                    conv_row = conv_res.fetchone()
                    if conv_row is None:
                        return RepositoryResult(success=False, error="conversation_not_found")
                    if not bool(conv_row.is_ordinary):
                        return RepositoryResult(
                            success=False, error="private_persona_collection_denied",
                        )

                    await session.execute(
                        text(
                            """
                            INSERT INTO public.conversation_collection_members (
                                collection_id, conversation_id, tenant_id, user_id
                            )
                            VALUES (
                                CAST(:cid AS uuid),
                                CAST(:conv_id AS uuid),
                                CAST(:tenant_id AS uuid),
                                CAST(:user_id AS uuid)
                            )
                            ON CONFLICT (collection_id, conversation_id) DO NOTHING
                            """
                        ),
                        {
                            "cid": col_uuid,
                            "conv_id": conv_uuid,
                            "tenant_id": tenant_uuid,
                            "user_id": user_uuid,
                        },
                    )
                    await session.execute(
                        text(
                            """
                            UPDATE public.conversation_collections
                            SET updated_at = NOW()
                            WHERE collection_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            """
                        ),
                        {"cid": col_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                    )
                    return RepositoryResult(success=True, data=True)
        except Exception as exc:
            return _repository_failure("add_collection_member", exc)

    @instrument_repository(
        operation="remove_collection_member", repository="PostgresConversationRepository"
    )
    async def remove_collection_member(
        self,
        collection_id: str,
        conversation_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[bool]:
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
            conv_uuid = str(uuid.UUID(str(conversation_id)))
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                async with session.begin():
                    await apply_authenticated_transaction_context(
                        session, tenant_id=tenant_uuid, user_id=user_uuid,
                    )
                    if not await self._collections_schema_ready(session):
                        return RepositoryResult(
                            success=False, error="conversation_collections_storage_unavailable",
                        )
                    col_owner = await session.execute(
                        text(
                            """
                            SELECT 1 FROM public.conversation_collections
                            WHERE collection_id = CAST(:cid AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            """
                        ),
                        {"cid": col_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                    )
                    if col_owner.scalar_one_or_none() is None:
                        return RepositoryResult(success=False, error="collection_not_found")

                    del_res = await session.execute(
                        text(
                            """
                            DELETE FROM public.conversation_collection_members
                            WHERE collection_id = CAST(:cid AS uuid)
                              AND conversation_id = CAST(:conv_id AS uuid)
                              AND tenant_id = CAST(:tenant_id AS uuid)
                              AND user_id = CAST(:user_id AS uuid)
                            """
                        ),
                        {
                            "cid": col_uuid,
                            "conv_id": conv_uuid,
                            "tenant_id": tenant_uuid,
                            "user_id": user_uuid,
                        },
                    )
                    if del_res.rowcount > 0:
                        await session.execute(
                            text(
                                """
                                UPDATE public.conversation_collections
                                SET updated_at = NOW()
                                WHERE collection_id = CAST(:cid AS uuid)
                                  AND tenant_id = CAST(:tenant_id AS uuid)
                                  AND user_id = CAST(:user_id AS uuid)
                                """
                            ),
                            {"cid": col_uuid, "tenant_id": tenant_uuid, "user_id": user_uuid},
                        )
                    return RepositoryResult(success=True, data=del_res.rowcount > 0)
        except Exception as exc:
            return _repository_failure("remove_collection_member", exc)

    @instrument_repository(
        operation="list_organization_candidates",
        repository="PostgresConversationRepository",
    )
    async def list_organization_candidates(
        self,
        tenant_id: str,
        user_id: str,
        *,
        include_archived: bool = False,
        limit: int = 120,
    ) -> RepositoryResult[tuple[ConversationOrganizationCandidate, ...]]:
        try:
            tenant_uuid = str(uuid.UUID(str(tenant_id)))
            user_uuid = str(uuid.UUID(str(user_id)))
        except (ValueError, TypeError, AttributeError):
            return RepositoryResult(success=False, error="invalid_conversation_collection_scope")
        if type(limit) is not int or not 1 <= limit <= 150:
            return RepositoryResult(success=False, error="invalid_conversation_collection_limit")

        from ai_karen_engine.persistence.postgres.transactions import (
            apply_authenticated_transaction_context,
        )

        try:
            async with await self._session() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await apply_authenticated_transaction_context(
                    session, tenant_id=tenant_uuid, user_id=user_uuid,
                )
                await session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
                res = await session.execute(
                    text(
                        f"""
                        SELECT c.conversation_id::text AS conversation_id,
                               left(COALESCE(c.title, ''), 240) AS title,
                               c.summary AS summary,
                               COALESCE(c.tags, ARRAY[]::text[]) AS tags,
                               COALESCE(c.is_active, TRUE) AS is_active,
                               COALESCE(c.updated_at, c.created_at, TIMESTAMP '1970-01-01') AS updated_at,
                               COALESCE(m.sample_texts, ARRAY[]::text[]) AS sample_texts
                        FROM {self._conversation_table} c
                        LEFT JOIN LATERAL (
                            SELECT ARRAY(
                                SELECT left(msg.content, 240)
                                FROM {self._message_table} msg
                                WHERE msg.conversation_id = c.conversation_id
                                  AND msg.role = 'user'
                                  AND jsonb_typeof(COALESCE(msg.message_metadata, '{{}}'::jsonb)) = 'object'
                                  AND COALESCE(msg.message_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                                  AND length(btrim(COALESCE(msg.content, ''))) > 0
                                ORDER BY msg.created_at ASC NULLS LAST, msg.message_id ASC
                                LIMIT 2
                            ) AS sample_texts
                        ) m ON TRUE
                        WHERE c.tenant_id = CAST(:tenant_id AS uuid)
                          AND c.user_id = CAST(:user_id AS uuid)
                          AND (:include_archived IS TRUE OR c.is_active IS TRUE)
                          AND jsonb_typeof(COALESCE(c.conversation_metadata, '{{}}'::jsonb)) = 'object'
                          AND COALESCE(c.conversation_metadata->'persona_scope_id', 'null'::jsonb) = 'null'::jsonb
                        ORDER BY COALESCE(c.updated_at, c.created_at, TIMESTAMP '1970-01-01') DESC, c.conversation_id DESC
                        LIMIT :limit
                        """
                    ),
                    {
                        "tenant_id": tenant_uuid,
                        "user_id": user_uuid,
                        "include_archived": bool(include_archived),
                        "limit": limit,
                    },
                )
                rows = res.fetchall()
                candidates = tuple(
                    ConversationOrganizationCandidate(
                        conversation_id=str(row.conversation_id),
                        title=str(row.title or ""),
                        summary=row.summary,
                        tags=tuple(str(t) for t in (row.tags or ()) if str(t).strip()),
                        is_active=bool(row.is_active),
                        updated_at=row.updated_at,
                        sample_user_texts=tuple(
                            str(s) for s in (row.sample_texts or ()) if str(s).strip()
                        ),
                    )
                    for row in rows
                )
                return RepositoryResult(success=True, data=candidates)
        except Exception as exc:
            return _repository_failure("list_organization_candidates", exc)

    def _row_to_conversation(self, row: Any) -> Conversation:
        return Conversation(
            id=str(row.conversation_id),
            tenant_id=str(row.tenant_id) if row.tenant_id else "",
            user_id=str(row.user_id) if row.user_id else "",
            session_id=str(row.session_id) if row.session_id else None,
            title=row.title,
            is_active=row.is_active if row.is_active is not None else True,
            summary=row.summary,
            tags=row.tags or [],
            metadata=(
                json.loads(row.conversation_metadata)
                if isinstance(row.conversation_metadata, str)
                else row.conversation_metadata or {}
            ),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def _row_to_message(self, row: Any) -> Message:
        return Message(
            id=str(row.message_id),
            conversation_id=str(row.conversation_id),
            tenant_id=str(row.tenant_id) if row.tenant_id else "",
            role=str(row.role),
            content=str(row.content),
            metadata=(
                json.loads(row.message_metadata)
                if isinstance(row.message_metadata, str)
                else row.message_metadata or {}
            ),
            created_at=row.created_at,
            updated_at=row.created_at,
        )
