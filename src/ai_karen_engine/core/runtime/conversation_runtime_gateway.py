"""Runtime adapter for canonical durable conversation persistence.

This module does not own conversation storage. It adapts ChatRuntime execution
identity to the canonical ConversationRepository so runtime code never calls the
legacy Web UI service's memory-coupled message helpers.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunLease, SqlChatRunRepository

from ai_karen_engine.core.logging import get_logger
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_organization import (
    OrganizationCandidate,
    RelatedConversationItem,
    SuggestedConversationGroup,
    build_suggested_conversation_groups,
    find_related_conversations,
    normalize_collection_description,
    normalize_collection_name,
)
from ai_karen_engine.core.runtime.conversation_recall import (
    RECALL_SUMMARY_SCHEMA_VERSION,
    build_conversation_recall_summary,
)
from ai_karen_engine.core.runtime.conversation_title import (
    TITLE_USER_MAX_LENGTH,
    current_title_revision,
    derive_deterministic_conversation_title,
    is_default_conversation_title,
    next_title_revision,
)
from ai_karen_engine.persistence.postgres import get_postgres_engine
from ai_karen_engine.persistence.postgres.transactions import async_transaction_scope
from ai_karen_engine.services.database.repositories import (
    Conversation,
    ConversationQuery,
    ConversationRepository,
    Message,
    RepositoryFactory,
)
from ai_karen_engine.services.database.repositories.conversation_repository import (
    COMPLETED_ATTACHMENT_RECEIPT_KEY,
    ConversationCollection,
    ConversationHybridSearchPage,
    ConversationHybridSearchQuery,
    ConversationOrganizationCandidate,
    ConversationTextSearchPage,
    ConversationTextSearchQuery,
    build_completed_attachment_receipt,
    canonical_message_digest,
    validate_draft_attachment_references,
)
from ai_karen_engine.utils.chat_helpers import normalize_session_id

logger = get_logger(__name__)

# UI session creation/inspection does not confer permission to reuse the
# transcript as model context. Only runtime passes an explicit scope (or None).
_UNSPECIFIED_PERSONA_SCOPE = object()


# Fail closed when storage adapters or exceptions return arbitrary messages.
# Only fixed canonical codes may cross into transcript reasons or HTTP metadata.
_SAFE_TRANSCRIPT_FAILURE_CODES = frozenset({
    "conversation_not_found", "conversation_user_mismatch",
    "conversation_persona_scope_mismatch", "conversation_persona_scope_invalid",
    "conversation_not_found_or_tenant_mismatch",
    "conversation_history_persona_scope_mismatch",
    "conversation_storage_unavailable", "message_idempotency_conflict",
    "incomplete_turn_replay", "invalid_completed_turn",
    "attachment_session_denied",
    "chat_run_transcript_scope_mismatch", "chat_run_commit_not_authorized",
    "completed_turn_write_failed", "assistant_write_failed",
    "user_write_failed", "duplicate_conversation_id",
    "conversation_lookup_failed", "conversation_create_failed",
    "conversation_history_read_failed", "conversation_message_persistence_failed",
    "composer_draft_storage_unavailable", "composer_draft_revision_conflict",
    "composer_draft_invalid",
})
_SAFE_TRANSCRIPT_PERMISSION_CODES = frozenset({
    "conversation_user_mismatch", "conversation_persona_scope_mismatch",
    "conversation_persona_scope_immutable",
})


def _safe_repository_reason(reason: object, fallback: str) -> str:
    """Keep canonical error contracts, never serialize SQL or bound values."""
    if type(reason) is str and reason in _SAFE_TRANSCRIPT_FAILURE_CODES:
        return reason
    return fallback


def _safe_permission_reason(exc: PermissionError) -> str:
    if (len(exc.args) == 1 and type(exc.args[0]) is str
            and exc.args[0] in _SAFE_TRANSCRIPT_PERMISSION_CODES):
        return exc.args[0]
    return "conversation_access_denied"



def resolve_runtime_conversation_id(context: ChatExecutionContext) -> str:
    """Return the canonical durable conversation identity for one runtime request.

    Explicit conversation IDs are authoritative. When ingress supplies only a
    session identity, derive a UUIDv5 from tenant + normalized session so equal
    session strings in separate tenants cannot collide on the globally unique
    ``conversations.conversation_id`` primary key.
    """
    explicit = str(context.conversation_id or "").strip()
    if explicit:
        return explicit

    tenant_id = str(context.tenant_id or "").strip()
    session_id = str(context.session_id or "").strip()
    if not tenant_id:
        raise ValueError("conversation_identity_incomplete:tenant_id")
    if not session_id:
        raise ValueError("conversation_identity_incomplete:session_id")

    normalized_session_id = normalize_session_id(session_id)
    identity = ":".join(
        (
            "ai-karen",
            "conversation",
            tenant_id,
            normalized_session_id,
        )
    )
    return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))


@dataclass(frozen=True)
class ConversationSnapshot:
    """Tenant/user-authorized canonical conversation plus durable messages."""

    conversation: Conversation
    messages: tuple[Message, ...] = ()


@dataclass(frozen=True)
class TranscriptPersistenceResult:
    """Truthful result of one durable transcript operation."""

    status: str
    conversation_id: str
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None
    persisted_messages: int = 0
    reason: Optional[str] = None
    error_type: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.status in {"persisted", "already_persisted"}

    def to_metadata(self) -> Dict[str, Any]:
        return {
            "transcript_persistence_status": self.status,
            "transcript_persistence_reason": self.reason,
            "transcript_persisted_count": self.persisted_messages,
            "assistant_message_id": self.assistant_message_id,
            "user_message_id": self.user_message_id,
        }


@dataclass(frozen=True)
class TranscriptHistoryResult:
    """Truthful result of one tenant-scoped durable transcript read."""

    status: str
    conversation_id: str
    messages: tuple[Message, ...] = ()
    reason: Optional[str] = None
    error_type: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.status in {"loaded", "empty", "not_found"}

    def to_metadata(self) -> Dict[str, Any]:
        return {
            "conversation_history_status": self.status,
            "conversation_history_count": len(self.messages),
            "conversation_history_reason": self.reason,
        }


class ConversationRuntimeGateway:
    """Runtime-facing adapter over the canonical ConversationRepository."""

    def __init__(self, repository: Optional[ConversationRepository] = None) -> None:
        if repository is None:
            engine = get_postgres_engine()
            repository = RepositoryFactory(
                session_factory=engine.async_session_factory,
            ).create_conversation_repository()
        self._repository = repository

    @staticmethod
    def _check_persona_scope(conversation: Conversation, expected: str | None) -> None:
        """Conversation purpose is an immutable eligibility boundary."""
        metadata = conversation.metadata or {}
        actual = metadata.get("persona_scope_id") if isinstance(metadata, dict) else None
        if actual != expected:
            raise PermissionError("conversation_persona_scope_mismatch")

    async def ensure_conversation(
        self,
        context: ChatExecutionContext,
        *,
        first_user_message: str,
        persona_scope_id: str | None | object = _UNSPECIFIED_PERSONA_SCOPE,
    ) -> str:
        """Ensure the authenticated user owns the tenant-scoped conversation."""
        self._require_scope_identity(context)
        conversation_id = resolve_runtime_conversation_id(context)
        enforce_scope = persona_scope_id is not _UNSPECIFIED_PERSONA_SCOPE
        requested_scope = (
            persona_scope_id if isinstance(persona_scope_id, str) else None
        )

        existing = await self._repository.get_conversation(
            conversation_id,
            context.tenant_id,
        )
        if not existing.success:
            raise RuntimeError(_safe_repository_reason(existing.error, "conversation_lookup_failed"))

        if existing.data is not None:
            if str(existing.data.user_id) != str(context.user_id):
                raise PermissionError("conversation_user_mismatch")
            if (
                enforce_scope
                and requested_scope
                and (existing.data.metadata or {}).get("persona_scope_id") is None
            ):
                # Empty session-bootstrap shells are not yet purpose-bound.
                # The PostgreSQL completed-turn transaction performs the
                # authoritative compare-and-bind under the parent row lock.
                previous = await self._repository.get_messages(
                    conversation_id, context.tenant_id, limit=1, offset=0,
                )
                if not previous.success:
                    raise RuntimeError(
                        _safe_repository_reason(previous.error, "conversation_history_read_failed")
                    )
                if previous.data:
                    raise PermissionError("conversation_persona_scope_mismatch")
            elif enforce_scope:
                self._check_persona_scope(existing.data, requested_scope)
            return conversation_id

        initial_title = "New Conversation"
        title_source = "default"
        title_revision = 0
        if not is_default_conversation_title(first_user_message):
            derived_title = derive_deterministic_conversation_title(first_user_message)
            if derived_title:
                initial_title = derived_title
                title_source = "generated"
                title_revision = 1

        created = await self._repository.create_conversation(
            Conversation(
                id=conversation_id,
                tenant_id=context.tenant_id,
                user_id=context.user_id,
                session_id=context.session_id,
                title=initial_title,
                metadata={
                    "source": "chat_runtime",
                    "created_request_id": context.request_id,
                    "created_correlation_id": context.correlation_id,
                    "title_source": title_source,
                    "title_revision": title_revision,
                    **({"persona_scope_id": requested_scope} if enforce_scope and requested_scope else {}),
                },
            )
        )
        if not created.success:
            raced = await self._repository.get_conversation(
                conversation_id,
                context.tenant_id,
            )
            if (
                raced.success
                and raced.data is not None
                and str(raced.data.user_id) == str(context.user_id)
            ):
                if enforce_scope:
                    self._check_persona_scope(raced.data, requested_scope)
                return conversation_id
            raise RuntimeError(_safe_repository_reason(created.error, "conversation_create_failed"))

        return conversation_id

    async def ensure_session_snapshot(
        self,
        context: ChatExecutionContext,
        *,
        title: str = "New Conversation",
        message_limit: int = 100,
    ) -> ConversationSnapshot:
        """Ensure and load one tenant/user-owned durable conversation.

        This is a transcript-only operation. It deliberately bypasses semantic
        memory formation and exists so thin API/session surfaces can share the
        same canonical repository authority as ChatRuntime.
        """
        self._require_session_identity(context)
        conversation_id = await self.ensure_conversation(
            context,
            first_user_message=title,
        )

        conversation_result = await self._repository.get_conversation(
            conversation_id,
            context.tenant_id,
        )
        if not conversation_result.success or conversation_result.data is None:
            raise RuntimeError(
                _safe_repository_reason(conversation_result.error, "conversation_lookup_failed")
            )
        if str(conversation_result.data.user_id) != str(context.user_id):
            raise PermissionError("conversation_user_mismatch")

        messages_result = await self._repository.get_messages(
            conversation_id,
            context.tenant_id,
            limit=max(0, int(message_limit)),
            offset=0,
        )
        if not messages_result.success:
            raise RuntimeError(
                _safe_repository_reason(messages_result.error, "conversation_history_read_failed")
            )

        return ConversationSnapshot(
            conversation=conversation_result.data,
            messages=tuple(messages_result.data or []),
        )

    async def get_owned_snapshot(
        self,
        context: ChatExecutionContext,
        *,
        message_limit: int = 100,
        message_offset: int = 0,
        db_session: Optional[AsyncSession] = None,
    ) -> ConversationSnapshot:
        """Read one owner-validated canonical message page, never an SDK store."""
        if message_offset < 0:
            raise ValueError("invalid_message_offset")
        session_kwargs = {"db_session": db_session} if db_session is not None else {}
        conversation = await self.require_owned_conversation(context, **session_kwargs)
        messages_result = await self._repository.get_messages(
            str(conversation.id),
            context.tenant_id,
            limit=max(0, int(message_limit)),
            offset=int(message_offset),
            **session_kwargs,
        )
        if not messages_result.success:
            raise RuntimeError(
                _safe_repository_reason(messages_result.error, "conversation_history_read_failed")
            )
        return ConversationSnapshot(
            conversation=conversation,
            messages=tuple(messages_result.data or []),
        )

    async def get_owned_recent_snapshot(
        self,
        context: ChatExecutionContext,
        *,
        message_limit: int = 501,
        db_session: Optional[AsyncSession] = None,
    ) -> ConversationSnapshot:
        """Return the newest bounded canonical messages in chronological order.

        This is a different view over the SAME tenant-owned repository, not a
        separate transcript store or an SDK conversation. Its caller MUST
        report if an older-message sentinel was omitted from the UI window.
        Unsupported repository adapters fail closed, not to an earlier page.
        """
        if not 1 <= message_limit <= 501:
            raise ValueError("invalid_recent_message_limit")
        session_kwargs = {"db_session": db_session} if db_session is not None else {}
        conversation = await self.require_owned_conversation(context, **session_kwargs)
        result = await self._repository.get_messages(
            str(conversation.id),
            context.tenant_id,
            limit=message_limit,
            offset=0,
            newest_first=True,
            **session_kwargs,
        )
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_history_read_failed"))
        rows = result.data
        if not isinstance(rows, list) or len(rows) > message_limit:
            raise RuntimeError("invalid_recent_conversation_page")
        return ConversationSnapshot(
            conversation=conversation,
            messages=tuple(reversed(rows)),
        )

    async def get_owned_snapshot_by_session(
        self,
        context: ChatExecutionContext,
        *,
        message_limit: int = 100,
    ) -> ConversationSnapshot:
        self._require_session_identity(context)
        session_id = str(context.session_id or "").strip()
        if not session_id:
            raise ValueError("conversation_identity_incomplete:session_id")
        result = await self._repository.get_conversation_by_session(
            session_id,
            context.tenant_id,
            context.user_id,
        )
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_lookup_failed"))
        if result.data is None:
            raise RuntimeError("conversation_not_found")
        scoped = replace(context, conversation_id=str(result.data.id))
        return await self.get_owned_snapshot(scoped, message_limit=message_limit)

    async def list_owned_snapshots(
        self,
        context: ChatExecutionContext,
        *,
        active_only: bool,
        limit: int,
        offset: int,
        message_limit: int = 100,
        before_updated_at: Optional[datetime] = None,
        before_conversation_id: Optional[str] = None,
        collection_id: Optional[str] = None,
    ) -> tuple[ConversationSnapshot, ...]:
        self._require_scope_identity(context)
        if (before_updated_at is None) != (before_conversation_id is None):
            raise ValueError("incomplete_conversation_cursor")
        normalized_before_at: Optional[datetime] = None
        normalized_before_id: Optional[str] = None
        if before_updated_at is not None:
            if not isinstance(before_updated_at, datetime):
                raise ValueError("invalid_conversation_cursor")
            normalized_before_at = (
                before_updated_at.astimezone(timezone.utc).replace(tzinfo=None)
                if before_updated_at.tzinfo is not None
                else before_updated_at
            )
            normalized_before_id = str(uuid.UUID(str(before_conversation_id)))
        normalized_collection_id: Optional[str] = None
        if collection_id is not None:
            try:
                normalized_collection_id = str(uuid.UUID(str(collection_id)))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("invalid_collection_id") from None
        query_kwargs: Dict[str, Any] = {
            "tenant_id": context.tenant_id,
            "user_id": context.user_id,
            "is_active": True if active_only else None,
            "limit": max(1, int(limit)),
            "offset": 0 if normalized_before_at is not None else max(0, int(offset)),
            "before_updated_at": normalized_before_at,
            "before_conversation_id": normalized_before_id,
        }
        if normalized_collection_id is not None:
            query_kwargs["collection_id"] = normalized_collection_id
        result = await self._repository.list_conversations(
            ConversationQuery(**query_kwargs)
        )
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_list_failed"))

        snapshots = []
        for conversation in result.data or []:
            messages_result = await self._repository.get_messages(
                str(conversation.id),
                context.tenant_id,
                limit=max(0, int(message_limit)),
                offset=0,
            )
            if not messages_result.success:
                raise RuntimeError(
                    _safe_repository_reason(messages_result.error, "conversation_history_read_failed")
                )
            snapshots.append(
                ConversationSnapshot(
                    conversation=conversation,
                    messages=tuple(messages_result.data or []),
                )
            )
        return tuple(snapshots)

    async def search_owned_text(
        self, context: ChatExecutionContext, *, text: str, limit: int = 20,
        before_updated_at: Optional[datetime] = None,
        before_conversation_id: Optional[str] = None,
    ) -> ConversationTextSearchPage:
        """Discover ordinary saved history using only authenticated principal scope."""
        self._require_scope_identity(context)
        query = ConversationTextSearchQuery(
            tenant_id=context.tenant_id, user_id=context.user_id, text=text,
            limit=limit, before_updated_at=before_updated_at,
            before_conversation_id=before_conversation_id,
        )
        try:
            query.validate()
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid_conversation_search_query") from None
        try:
            result = await self._repository.search_owned_text(query)
        except Exception:
            raise RuntimeError("conversation_search_unavailable") from None
        if not result.success or not isinstance(result.data, ConversationTextSearchPage):
            raise RuntimeError("conversation_search_unavailable")
        return result.data

    @staticmethod
    def _normalize_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        if not isinstance(dt, datetime):
            raise ValueError("invalid_conversation_search_dates")
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo is not None else dt

    async def search_owned_hybrid(
        self,
        context: ChatExecutionContext,
        *,
        text: str,
        limit: int = 20,
        updated_after: Optional[datetime] = None,
        updated_before: Optional[datetime] = None,
        include_archived: bool = False,
        include_semantic: bool = True,
        sort: str = "relevance",
        before_score: Optional[float] = None,
        before_updated_at: Optional[datetime] = None,
        before_conversation_id: Optional[str] = None,
        embedder: Optional[Callable[[str], Awaitable[Optional[Sequence[float]]]]] = None,
    ) -> ConversationHybridSearchPage:
        """Hybrid lexical + PostgreSQL FTS + qualified semantic discovery for owned history."""
        self._require_scope_identity(context)
        norm_after = self._normalize_naive_utc(updated_after)
        norm_before = self._normalize_naive_utc(updated_before)
        norm_cursor_at = self._normalize_naive_utc(before_updated_at)

        # Validate non-embedding query invariants before doing any embedding work.
        pre_query = ConversationHybridSearchQuery(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            text=text,
            limit=limit,
            updated_after=norm_after,
            updated_before=norm_before,
            include_archived=include_archived,
            include_semantic=include_semantic,
            sort=sort,
            before_score=before_score,
            before_updated_at=norm_cursor_at,
            before_conversation_id=before_conversation_id,
            query_embedding=None,
        )
        try:
            pre_query.validate()
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid_conversation_search_query") from None

        query_embedding: Optional[tuple[float, ...]] = None
        semantic_status_override: Optional[str] = None
        if include_semantic:
            try:
                has_vec_res = await self._repository.has_owned_conversation_embeddings(
                    context.tenant_id, context.user_id,
                )
                has_vecs = bool(has_vec_res.success and has_vec_res.data)
            except Exception:
                has_vecs = False
            if has_vecs:
                try:
                    if embedder is not None:
                        raw_vec = await asyncio.wait_for(embedder(text), timeout=1.2)
                    else:
                        from ai_karen_engine.core.intelligence.intelligence_runtime import (
                            get_intelligence_runtime,
                        )
                        runtime = get_intelligence_runtime()
                        encoded = await asyncio.wait_for(runtime.embed([text]), timeout=1.2)
                        raw_vec = encoded[0] if encoded else None
                    if (
                        isinstance(raw_vec, (list, tuple))
                        and len(raw_vec) == 768
                        and all(
                            not isinstance(v, bool)
                            and isinstance(v, (int, float))
                            and math.isfinite(float(v))
                            for v in raw_vec
                        )
                    ):
                        query_embedding = tuple(float(v) for v in raw_vec)
                    else:
                        semantic_status_override = "unavailable"
                except Exception:
                    semantic_status_override = "unavailable"
            else:
                semantic_status_override = "no_indexed_vectors"
        else:
            semantic_status_override = "disabled"

        final_query = replace(pre_query, query_embedding=query_embedding)
        try:
            result = await self._repository.search_owned_hybrid(final_query)
        except Exception:
            raise RuntimeError("conversation_search_unavailable") from None
        if not result.success or not isinstance(result.data, ConversationHybridSearchPage):
            raise RuntimeError("conversation_search_unavailable")
        if semantic_status_override == "unavailable" and query_embedding is None:
            return replace(result.data, semantic_status="unavailable")
        return result.data

    async def count_owned_conversations(
        self,
        context: ChatExecutionContext,
        *,
        active_only: bool,
        collection_id: Optional[str] = None,
    ) -> int:
        self._require_scope_identity(context)
        query_kwargs: Dict[str, Any] = {
            "tenant_id": context.tenant_id,
            "user_id": context.user_id,
            "is_active": True if active_only else None,
        }
        if collection_id is not None:
            try:
                query_kwargs["collection_id"] = str(uuid.UUID(str(collection_id)))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("invalid_collection_id") from None
        result = await self._repository.count_conversations(
            ConversationQuery(**query_kwargs)
        )
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_count_failed"))
        return int(result.data or 0)

    async def update_conversation_metadata(
        self,
        context: ChatExecutionContext,
        *,
        metadata_updates: Optional[Dict[str, Any]] = None,
        tags_to_add: Optional[list[str]] = None,
    ) -> Conversation:
        if "persona_scope_id" in (metadata_updates or {}):
            raise PermissionError("conversation_persona_scope_immutable")
        existing = await self.require_owned_conversation(context)
        metadata = dict(existing.metadata or {})
        metadata.update(dict(metadata_updates or {}))
        tags = list(existing.tags or [])
        for tag in tags_to_add or []:
            normalized = str(tag).strip()
            if normalized and normalized not in tags:
                tags.append(normalized)

        updated = replace(
            existing,
            metadata=metadata,
            tags=tags,
            updated_at=datetime.utcnow(),
        )
        result = await self._repository.update_conversation(updated)
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_update_failed"))
        if result.data is not True:
            raise RuntimeError("conversation_not_found")
        return updated

    async def touch_session_conversation(
        self,
        context: ChatExecutionContext,
    ) -> Conversation:
        snapshot = await self.get_owned_snapshot_by_session(context, message_limit=0)
        updated = replace(snapshot.conversation, updated_at=datetime.utcnow())
        result = await self._repository.update_conversation(updated)
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_update_failed"))
        if result.data is not True:
            raise RuntimeError("conversation_not_found")
        return updated

    async def require_owned_conversation(
        self,
        context: ChatExecutionContext,
        *, db_session: Optional[AsyncSession] = None,
    ) -> Conversation:
        """Return one canonical conversation only when tenant/user ownership matches."""
        self._require_conversation_identity(context)
        conversation_id = resolve_runtime_conversation_id(context)
        session_kwargs = {"db_session": db_session} if db_session is not None else {}
        existing = await self._repository.get_conversation(
            conversation_id,
            context.tenant_id,
            **session_kwargs,
        )
        if not existing.success:
            raise RuntimeError(_safe_repository_reason(existing.error, "conversation_lookup_failed"))
        if existing.data is None:
            raise RuntimeError("conversation_not_found")
        if str(existing.data.user_id) != str(context.user_id):
            raise PermissionError("conversation_user_mismatch")
        return existing.data

    async def update_conversation(
        self,
        context: ChatExecutionContext,
        *,
        title: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> Conversation:
        """Update one tenant/user-owned canonical conversation."""
        existing = await self.require_owned_conversation(context)

        next_title = existing.title
        next_metadata = dict(existing.metadata or {})
        if title is not None:
            next_title = " ".join(str(title).strip().split())
            if not next_title:
                raise ValueError("conversation_title_empty")
            if len(next_title) > TITLE_USER_MAX_LENGTH:
                raise ValueError("conversation_title_too_long")
            next_metadata["title_source"] = "user"
            next_metadata["title_revision"] = next_title_revision(next_metadata)

        updated = replace(
            existing,
            title=next_title,
            is_active=existing.is_active if is_active is None else bool(is_active),
            metadata=next_metadata,
            updated_at=datetime.utcnow(),
        )
        result = await self._repository.update_conversation(updated)
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_update_failed"))
        if result.data is not True:
            raise RuntimeError("conversation_not_found")
        return updated

    async def apply_generated_title(
        self,
        context: ChatExecutionContext,
        *,
        title: str,
        expected_title_revision: int,
    ) -> bool:
        """Apply a generated title only if expected revision matches and user has not renamed."""
        clean_title = " ".join(str(title or "").strip().split())
        if not clean_title or len(clean_title) > TITLE_USER_MAX_LENGTH:
            raise ValueError("invalid_conversation_title")
        if type(expected_title_revision) is not int or expected_title_revision < 0:
            raise ValueError("invalid_conversation_title_revision")

        existing = await self.require_owned_conversation(context)
        existing_metadata = dict(existing.metadata or {})
        if existing_metadata.get("title_source") == "user":
            return False

        result = await self._repository.update_title_if_eligible(
            str(existing.id),
            str(context.tenant_id),
            user_id=str(context.user_id),
            title=clean_title,
            expected_title_revision=expected_title_revision,
            title_source="generated",
        )
        if result.success:
            return bool(result.data)
        if result.error == "conversation_storage_unavailable":
            if current_title_revision(existing_metadata) != expected_title_revision:
                return False
            existing_metadata["title_source"] = "generated"
            existing_metadata["title_revision"] = expected_title_revision + 1
            fallback = await self._repository.update_conversation(
                replace(
                    existing,
                    title=clean_title,
                    metadata=existing_metadata,
                    updated_at=datetime.utcnow(),
                )
            )
            if not fallback.success:
                raise RuntimeError(
                    _safe_repository_reason(fallback.error, "conversation_update_failed")
                )
            return bool(fallback.data)
        raise RuntimeError(_safe_repository_reason(result.error, "conversation_update_failed"))

    async def get_owned_recall_brief(
        self,
        context: ChatExecutionContext,
        *,
        message_limit: int = 200,
    ) -> Dict[str, Any]:
        """Build a strictly read-only resumption brief for an eligible owned conversation."""
        bounded_limit = max(1, min(int(message_limit), 500))
        supports_newest_first = False
        try:
            import inspect

            params = inspect.signature(self._repository.get_messages).parameters
            supports_newest_first = "newest_first" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            supports_newest_first = False

        snapshot = (
            await self.get_owned_recent_snapshot(context, message_limit=bounded_limit)
            if supports_newest_first
            else await self.get_owned_snapshot(context, message_limit=bounded_limit)
        )
        if (snapshot.conversation.metadata or {}).get("persona_scope_id") is not None:
            raise PermissionError("conversation_persona_scope_mismatch")

        draft_info: Optional[Dict[str, Any]] = None
        try:
            att_res = await self._repository.get_composer_draft_with_attachments(
                str(snapshot.conversation.id),
                context.tenant_id,
                user_id=context.user_id,
            )
            if att_res.success and isinstance(att_res.data, dict):
                draft_info = att_res.data
            else:
                text_res = await self._repository.get_composer_draft(
                    str(snapshot.conversation.id),
                    context.tenant_id,
                    user_id=context.user_id,
                )
                if text_res.success and isinstance(text_res.data, dict):
                    draft_info = text_res.data
        except Exception:
            draft_info = None

        brief = build_conversation_recall_summary(
            snapshot.conversation,
            snapshot.messages,
            draft_info=draft_info,
            expected_persona_scope_id=None,
        )
        related_payload: list[Dict[str, Any]] = []
        try:
            related_items = await self.get_related_conversations(
                context,
                limit=5,
                target_conversation=snapshot.conversation,
                target_messages=snapshot.messages,
            )
            related_payload = [
                {
                    "conversation_id": item.conversation_id,
                    "title": item.title,
                    "updated_at": item.updated_at.isoformat(),
                    "is_active": item.is_active,
                    "authority": item.authority,
                    "persisted": item.persisted,
                    "relationship_kind": item.relationship_kind,
                    "score": item.score,
                    "reasons": list(item.reasons),
                    "shared_terms": list(item.shared_terms),
                    "collection_names": list(item.collection_names),
                }
                for item in related_items
            ]
        except Exception:
            related_payload = []
        brief["related_conversations"] = related_payload
        return brief

    @staticmethod
    def _raise_collection_error(error: Optional[str]) -> None:
        if error == "private_persona_collection_denied":
            raise PermissionError("conversation_persona_scope_mismatch")
        if error in {"collection_not_found", "conversation_not_found", "collection_name_conflict"}:
            raise RuntimeError(error)
        if error in {
            "invalid_collection_name",
            "invalid_collection_description",
            "invalid_collection_members",
            "invalid_collection_id",
            "invalid_conversation_collection_id",
            "invalid_conversation_collection_scope",
            "invalid_conversation_collection_limit",
        }:
            raise ValueError(error)
        raise RuntimeError("conversation_collections_storage_unavailable")

    @staticmethod
    def _to_org_candidate(raw: ConversationOrganizationCandidate) -> OrganizationCandidate:
        return OrganizationCandidate(
            conversation_id=str(raw.conversation_id),
            title=str(raw.title or ""),
            summary=raw.summary,
            tags=tuple(raw.tags or ()),
            is_active=bool(raw.is_active),
            updated_at=raw.updated_at,
            sample_user_texts=tuple(raw.sample_user_texts or ()),
        )

    async def list_owned_collections(
        self,
        context: ChatExecutionContext,
        *,
        include_archived_members: bool = True,
    ) -> tuple[ConversationCollection, ...]:
        self._require_scope_identity(context)
        result = await self._repository.list_collections(
            context.tenant_id,
            context.user_id,
            include_archived_members=include_archived_members,
        )
        if not result.success:
            self._raise_collection_error(result.error)
        return tuple(result.data or ())

    async def create_owned_collection(
        self,
        context: ChatExecutionContext,
        *,
        name: str,
        description: Optional[str] = None,
        conversation_ids: Sequence[str] = (),
    ) -> ConversationCollection:
        self._require_scope_identity(context)
        clean_name = normalize_collection_name(name)
        clean_desc = normalize_collection_description(description)
        normalized_cids: list[str] = []
        for raw_cid in conversation_ids:
            try:
                normalized_cids.append(str(uuid.UUID(str(raw_cid))))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("invalid_collection_members") from None
        result = await self._repository.create_collection(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            name=clean_name,
            description=clean_desc,
            conversation_ids=normalized_cids,
        )
        if not result.success or result.data is None:
            self._raise_collection_error(result.error)
        return result.data

    async def rename_owned_collection(
        self,
        context: ChatExecutionContext,
        *,
        collection_id: str,
        name: str,
        description: Optional[str] = None,
        update_description: bool = False,
    ) -> ConversationCollection:
        self._require_scope_identity(context)
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid_collection_id") from None
        clean_name = normalize_collection_name(name)
        clean_desc = (
            normalize_collection_description(description) if update_description else None
        )
        result = await self._repository.rename_collection(
            col_uuid,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            name=clean_name,
            description=clean_desc,
            update_description=update_description,
        )
        if not result.success:
            self._raise_collection_error(result.error)
        if result.data is None:
            raise RuntimeError("collection_not_found")
        return result.data

    async def delete_owned_collection(
        self,
        context: ChatExecutionContext,
        *,
        collection_id: str,
    ) -> bool:
        self._require_scope_identity(context)
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid_collection_id") from None
        result = await self._repository.delete_collection(
            col_uuid,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
        )
        if not result.success:
            self._raise_collection_error(result.error)
        if result.data is not True:
            raise RuntimeError("collection_not_found")
        return True

    async def add_conversation_to_collection(
        self,
        context: ChatExecutionContext,
        *,
        collection_id: str,
        conversation_id: str,
    ) -> bool:
        self._require_scope_identity(context)
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
            conv_uuid = str(uuid.UUID(str(conversation_id)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid_collection_id") from None
        result = await self._repository.add_collection_member(
            col_uuid,
            conv_uuid,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
        )
        if not result.success:
            self._raise_collection_error(result.error)
        return bool(result.data)

    async def remove_conversation_from_collection(
        self,
        context: ChatExecutionContext,
        *,
        collection_id: str,
        conversation_id: str,
    ) -> bool:
        self._require_scope_identity(context)
        try:
            col_uuid = str(uuid.UUID(str(collection_id)))
            conv_uuid = str(uuid.UUID(str(conversation_id)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("invalid_collection_id") from None
        result = await self._repository.remove_collection_member(
            col_uuid,
            conv_uuid,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
        )
        if not result.success:
            self._raise_collection_error(result.error)
        return bool(result.data)

    async def list_suggested_groups(
        self,
        context: ChatExecutionContext,
        *,
        include_archived: bool = False,
        max_groups: int = 8,
    ) -> tuple[SuggestedConversationGroup, ...]:
        self._require_scope_identity(context)
        res = await self._repository.list_organization_candidates(
            context.tenant_id,
            context.user_id,
            include_archived=include_archived,
            limit=120,
        )
        if not res.success:
            self._raise_collection_error(res.error)
        candidates = tuple(self._to_org_candidate(row) for row in (res.data or ()))
        return build_suggested_conversation_groups(candidates, max_groups=max_groups)

    async def get_related_conversations(
        self,
        context: ChatExecutionContext,
        *,
        include_archived: bool = False,
        limit: int = 5,
        target_conversation: Optional[Conversation] = None,
        target_messages: Optional[Sequence[Message]] = None,
    ) -> tuple[RelatedConversationItem, ...]:
        target_conv = target_conversation or await self.require_owned_conversation(context)
        if (target_conv.metadata or {}).get("persona_scope_id") is not None:
            raise PermissionError("conversation_persona_scope_mismatch")

        res = await self._repository.list_organization_candidates(
            context.tenant_id,
            context.user_id,
            include_archived=include_archived,
            limit=120,
        )
        if not res.success:
            self._raise_collection_error(res.error)

        org_candidates = [self._to_org_candidate(row) for row in (res.data or ())]
        target_id = str(target_conv.id)
        target_candidate = next(
            (cand for cand in org_candidates if cand.conversation_id == target_id),
            None,
        )
        if target_candidate is None:
            sample_texts: tuple[str, ...] = ()
            if target_messages:
                sample_texts = tuple(
                    str(m.content)[:240]
                    for m in target_messages
                    if str(getattr(m, "role", "")).lower() == "user"
                    and str(getattr(m, "content", "")).strip()
                )[:2]
            else:
                msg_res = await self._repository.get_messages(
                    target_id, context.tenant_id, limit=10, offset=0,
                )
                if msg_res.success and msg_res.data:
                    sample_texts = tuple(
                        str(m.content)[:240]
                        for m in msg_res.data
                        if str(getattr(m, "role", "")).lower() == "user"
                        and str(getattr(m, "content", "")).strip()
                    )[:2]
            target_candidate = OrganizationCandidate(
                conversation_id=target_id,
                title=str(target_conv.title or ""),
                summary=target_conv.summary,
                tags=tuple(target_conv.tags or ()),
                is_active=bool(target_conv.is_active),
                updated_at=target_conv.updated_at,
                sample_user_texts=sample_texts,
            )

        saved_by_conv: Dict[str, list[str]] = {}
        try:
            col_res = await self._repository.list_collections(
                context.tenant_id,
                context.user_id,
                include_archived_members=include_archived,
            )
            if col_res.success and col_res.data:
                for col in col_res.data:
                    for member_id in col.conversation_ids:
                        saved_by_conv.setdefault(str(member_id), []).append(col.name)
        except Exception:
            saved_by_conv = {}

        return find_related_conversations(
            target_candidate,
            org_candidates,
            saved_collections_by_conversation=saved_by_conv,
            limit=limit,
        )

    async def refresh_conversation_summary(
        self,
        context: ChatExecutionContext,
        *,
        message_limit: int = 200,
        allow_fallback_update: bool = True,
    ) -> tuple[Dict[str, Any], bool]:
        """Compute and atomically persist a revision-bound summary without mutating updated_at."""
        brief = await self.get_owned_recall_brief(context, message_limit=message_limit)
        preview = brief.get("preview")
        rev = brief.get("summary_revision") or {}
        if brief.get("status") != "ready" or not preview:
            return brief, False

        result = await self._repository.update_summary_if_current(
            str(brief["conversation_id"]),
            str(context.tenant_id),
            user_id=str(context.user_id),
            summary_text=str(preview),
            recall_envelope=dict(brief.get("envelope") or {}),
            expected_message_count=int(rev.get("message_count") or 0),
            expected_last_message_id=rev.get("last_message_id"),
            expected_persona_scope_id=None,
        )
        if result.success:
            updated = bool(result.data)
            brief["summary_revision"]["is_current"] = updated
            if updated:
                brief["summary_revision"]["stored_at"] = (
                    datetime.utcnow().isoformat() + "Z"
                )
            return brief, updated
        if result.error == "private_persona_summary_denied":
            raise PermissionError("conversation_persona_scope_mismatch")
        if result.error == "conversation_storage_unavailable":
            if not allow_fallback_update:
                return brief, False
            current_snap = await self.get_owned_snapshot(context, message_limit=500)
            canonical = [
                m for m in current_snap.messages
                if str(getattr(m, "role", "")).lower() in {"user", "assistant"}
            ]
            actual_last = str(canonical[-1].id) if canonical else None
            if (
                len(canonical) != rev.get("message_count")
                or actual_last != rev.get("last_message_id")
            ):
                return brief, False
            stored_at = datetime.utcnow().isoformat() + "Z"
            next_meta = dict(current_snap.conversation.metadata or {})
            next_meta[RECALL_SUMMARY_SCHEMA_VERSION] = {
                **dict(brief.get("envelope") or {}),
                "stored_at": stored_at,
            }
            fallback = await self._repository.update_conversation(
                replace(
                    current_snap.conversation,
                    summary=str(preview),
                    metadata=next_meta,
                )
            )
            if not fallback.success:
                raise RuntimeError(
                    _safe_repository_reason(fallback.error, "conversation_update_failed")
                )
            updated = bool(fallback.data)
            brief["summary_revision"]["is_current"] = updated
            if updated:
                brief["summary_revision"]["stored_at"] = stored_at
            return brief, updated
        raise RuntimeError(_safe_repository_reason(result.error, "conversation_update_failed"))

    @staticmethod
    def _composer_draft_log_fields(context: ChatExecutionContext) -> Dict[str, Any]:
        """Trace draft authority without emitting private draft text."""
        return {
            "request_id": context.request_id,
            "correlation_id": context.correlation_id,
            "tenant_id": context.tenant_id,
            "user_id": context.user_id,
            "conversation_id": context.conversation_id,
        }

    @classmethod
    def _log_composer_draft_storage_failure(
        cls,
        context: ChatExecutionContext,
        *,
        operation: str,
        metadata: Dict[str, Any] | None,
    ) -> None:
        """Correlate HTTP 503 with safe repository reason, never user input."""
        allowed_classes = frozenset({
            "draft_schema_missing",
            "draft_permission_denied",
            "draft_schema_incompatible",
            "database_connection_unavailable",
            "draft_integrity_failure",
            "database_failure_unclassified",
        })
        candidate = metadata.get("failure_class") if isinstance(metadata, dict) else None
        failure_class = (
            candidate if isinstance(candidate, str) and candidate in allowed_classes
            else "database_failure_unclassified"
        )
        logger.warning("conversation_draft_storage_failed", extra={
            **cls._composer_draft_log_fields(context),
            "operation": operation,
            "failure_class": failure_class,
            "status": "unavailable",
        })

    async def read_composer_draft(
        self, context: ChatExecutionContext, *, include_attachments: bool = False,
    ) -> Dict[str, Any]:
        """Only an owned conversation can expose its unsubmitted draft."""
        existing = await self.require_owned_conversation(context)
        reader = (
            self._repository.get_composer_draft_with_attachments
            if include_attachments else self._repository.get_composer_draft
        )
        result = await reader(
            str(existing.id), context.tenant_id, user_id=context.user_id,
        )
        if not result.success:
            if result.error == "conversation_not_found":
                raise RuntimeError("conversation_not_found")
            if result.error == "composer_attachment_client_required":
                raise ValueError("composer_attachment_client_required")
            self._log_composer_draft_storage_failure(
                context, operation="read", metadata=result.metadata,
            )
            raise RuntimeError(_safe_repository_reason(result.error, "composer_draft_read_failed"))
        if not isinstance(result.data, dict):
            raise RuntimeError("composer_draft_invalid_storage_response")
        logger.info("conversation_draft_read_completed", extra={
            **self._composer_draft_log_fields(context),
            "status": "success",
            "revision": result.data.get("revision"),
        })
        return result.data

    async def write_composer_draft(
        self, context: ChatExecutionContext, *,
        text: str, expected_revision: int,
        attachment_references: list[dict[str, str]] | None = None,
    ) -> Dict[str, Any]:
        """Compare-and-swap one draft. A conflicting tab must reread."""
        if (
            not isinstance(text, str) or len(text) > 65536
            or len(text.encode("utf-8")) > 262144
            or type(expected_revision) is not int or expected_revision < 0
            or expected_revision > 9223372036854775805
        ):
            raise ValueError("composer_draft_invalid")
        existing = await self.require_owned_conversation(context)
        if attachment_references is None:
            result = await self._repository.put_composer_draft(
                str(existing.id), context.tenant_id, user_id=context.user_id,
                content=text, expected_revision=expected_revision,
            )
        else:
            refs = validate_draft_attachment_references(attachment_references)
            result = await self._repository.put_composer_draft_with_attachments(
                str(existing.id), context.tenant_id, user_id=context.user_id,
                content=text, expected_revision=expected_revision,
                attachment_references=refs,
            )
        if not result.success:
            if result.error == "composer_draft_revision_conflict":
                logger.info("conversation_draft_write_conflict", extra={
                    **self._composer_draft_log_fields(context),
                    "status": "conflict",
                    "expected_revision": expected_revision,
                })
                raise ValueError("composer_draft_revision_conflict")
            if result.error == "conversation_not_found":
                raise RuntimeError("conversation_not_found")
            if result.error in {
                "composer_draft_invalid", "composer_attachment_invalid",
                "composer_attachment_unavailable",
            }:
                raise ValueError(result.error)
            self._log_composer_draft_storage_failure(
                context, operation="write", metadata=result.metadata,
            )
            raise RuntimeError(_safe_repository_reason(result.error, "composer_draft_write_failed"))
        if not isinstance(result.data, dict):
            raise RuntimeError("composer_draft_invalid_storage_response")
        logger.info("conversation_draft_write_completed", extra={
            **self._composer_draft_log_fields(context),
            "status": "success",
            "revision": result.data.get("revision"),
        })
        return result.data

    async def delete_conversation(self, context: ChatExecutionContext) -> bool:
        """Delete one tenant/user-owned canonical conversation."""
        existing = await self.require_owned_conversation(context)
        conversation_id = str(existing.id)

        result = await self._repository.delete_conversation(
            conversation_id,
            context.tenant_id,
            user_id=context.user_id,
        )
        if not result.success:
            raise RuntimeError(_safe_repository_reason(result.error, "conversation_delete_failed"))
        if result.data is not True:
            raise RuntimeError("conversation_not_found")
        return True

    async def append_message(
        self,
        context: ChatExecutionContext,
        *,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Message:
        """Append one authorized durable transcript message.

        Unlike completed-turn persistence, this operation supports explicit
        conversation-management requests that intentionally persist a single
        user-authored message. It never invokes semantic-memory formation.
        """
        self._require_message_identity(context)
        existing = await self.require_owned_conversation(context)
        conversation_id = str(existing.id)
        message_content = str(content or "").strip()
        if not message_content:
            raise ValueError("conversation_message_empty")

        message_id = self._message_id(
            context=context,
            conversation_id=conversation_id,
            role=str(role),
        )
        message = Message(
            id=message_id,
            conversation_id=conversation_id,
            tenant_id=context.tenant_id,
            role=str(role),
            content=message_content,
            metadata={
                "request_id": context.request_id,
                "correlation_id": context.correlation_id,
                "session_id": context.session_id,
                "conversation_id": conversation_id,
                "source": "conversation_api",
                **{key: value for key, value in (metadata or {}).items()
                   if key not in {"persona_scope_id", COMPLETED_ATTACHMENT_RECEIPT_KEY,
                                  "verified_citation_receipt_v1"}},
                **({"persona_scope_id": existing.metadata["persona_scope_id"]}
                   if (existing.metadata or {}).get("persona_scope_id") else {}),
            },
        )
        write_result = await self._repository.add_message(message)
        if not write_result.success:
            raise RuntimeError(
                _safe_repository_reason(write_result.error, "conversation_message_persistence_failed")
            )
        return message

    async def load_history(
        self,
        context: ChatExecutionContext,
        *,
        limit: int,
        persona_scope_id: str | None = None,
    ) -> TranscriptHistoryResult:
        """Load authorized durable transcript rows for prompt continuity.

        Reads never create conversations and never invoke semantic-memory logic.
        Rows produced by the same request identity are excluded so a reconnect or
        exact retry cannot feed its already-persisted turn back into itself.
        """
        conversation_id = resolve_runtime_conversation_id(context)
        try:
            self._require_scope_identity(context)
            existing = await self._repository.get_conversation(
                conversation_id,
                context.tenant_id,
            )
            if not existing.success:
                return TranscriptHistoryResult(
                    status="failed",
                    conversation_id=conversation_id,
                    reason=_safe_repository_reason(existing.error, "conversation_lookup_failed"),
                )
            if existing.data is None:
                return TranscriptHistoryResult(
                    status="not_found",
                    conversation_id=conversation_id,
                )
            if str(existing.data.user_id) != str(context.user_id):
                return TranscriptHistoryResult(
                    status="rejected",
                    conversation_id=conversation_id,
                    reason="conversation_user_mismatch",
                    error_type="PermissionError",
                )
            # Inspect actual history before claiming an unbound empty
            # session shell. A bound private thread is never reusable by a
            # different persona or by the default persona.
            stored_scope_id = (existing.data.metadata or {}).get("persona_scope_id")
            if stored_scope_id is not None and stored_scope_id != persona_scope_id:
                raise PermissionError("conversation_persona_scope_mismatch")
            if stored_scope_id is None and persona_scope_id is None:
                pass  # Existing default, unbound or legacy thread.
            requested_limit = max(0, int(limit))
            if requested_limit == 0:
                return TranscriptHistoryResult(
                    status="empty",
                    conversation_id=conversation_id,
                )

            get_messages_kwargs: Dict[str, Any] = {
                "limit": requested_limit,
                "offset": 0,
            }
            try:
                import inspect

                params = inspect.signature(self._repository.get_messages).parameters
                supports_newest_first = "newest_first" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                supports_newest_first = False
            if supports_newest_first:
                get_messages_kwargs["newest_first"] = True

            result = await self._repository.get_messages(
                conversation_id,
                context.tenant_id,
                **get_messages_kwargs,
            )
            if not result.success:
                return TranscriptHistoryResult(
                    status="failed",
                    conversation_id=conversation_id,
                    reason=_safe_repository_reason(result.error, "conversation_history_read_failed"),
                )

            # Don't exclude a prior same-request row until AFTER checking
            # the scope. A private persona may claim only a truly empty shell.
            raw_messages = list(result.data or [])
            if supports_newest_first:
                raw_messages.reverse()
            all_messages = tuple(raw_messages)
            if stored_scope_id is None and persona_scope_id and all_messages:
                raise PermissionError("conversation_persona_scope_mismatch")
            messages = tuple(
                message for message in all_messages
                if str((message.metadata or {}).get("request_id") or "")
                != str(context.request_id or "")
            )
            # A legacy/unattributed row in a private thread is NOT shared.
            if any(
                (message.metadata or {}).get("persona_scope_id") != persona_scope_id
                for message in messages
            ):
                return TranscriptHistoryResult(
                    status="rejected",
                    conversation_id=conversation_id,
                    reason="conversation_history_persona_scope_mismatch",
                    error_type="PermissionError",
                )
            return TranscriptHistoryResult(
                status="loaded" if messages else "empty",
                conversation_id=conversation_id,
                messages=messages,
            )
        except PermissionError as exc:
            return TranscriptHistoryResult(
                status="rejected",
                conversation_id=conversation_id,
                reason=_safe_permission_reason(exc),
                error_type=type(exc).__name__,
            )
        except Exception as exc:
            logger.error(
                "Canonical transcript history read failed",
                extra={
                    "conversation_id": conversation_id,
                    "tenant_id": context.tenant_id,
                    "user_id": context.user_id,
                    "correlation_id": context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return TranscriptHistoryResult(
                status="failed",
                conversation_id=conversation_id,
                reason="conversation_history_read_failed",
                error_type=type(exc).__name__,
            )

    async def reconcile_interrupted_turn(
        self,
        context: ChatExecutionContext,
        *,
        user_text: str,
        assistant_text: str,
        persona_scope_id: str | None = None,
        run_lease: Optional["ChatRunLease"] = None,
        expected_assistant_digest: Optional[str] = None,
    ) -> TranscriptPersistenceResult:
        """Verify committed transcript truth after interruption or receipt loss.

        No replay, new conversation, storage mutation, or inference is allowed.
        A negative receipt is only returned following a successful, scoped
        canonical database read; a storage failure remains unverified.
        """
        conversation_id = resolve_runtime_conversation_id(context)
        try:
            self._require_request_identity(context)
            context.require_authenticated_user()
            if run_lease is not None and (
                run_lease.tenant_id != context.tenant_id
                or run_lease.user_id != context.user_id
                or run_lease.conversation_id != conversation_id
                or run_lease.request_id != context.request_id
                or run_lease.correlation_id != context.correlation_id
            ):
                raise PermissionError("chat_run_reconciliation_scope_mismatch")
            text_user = str(user_text or "").strip()
            text_assistant = str(assistant_text or "").strip()
            if not text_user or not text_assistant:
                raise ValueError("reconciliation_text_incomplete")
            user_id = self._message_id(
                context=context, conversation_id=conversation_id, role="user",
            )
            assistant_id = self._message_id(
                context=context, conversation_id=conversation_id, role="assistant",
            )
            observed = await self._repository.read_committed_turn(
                conversation_id=conversation_id,
                tenant_id=context.tenant_id,
                user_id=context.user_id,
                request_id=context.request_id,
                correlation_id=context.correlation_id,
                session_id=context.session_id,
                user_message_id=user_id,
                assistant_message_id=assistant_id,
                user_text=text_user,
                assistant_text=text_assistant,
                persona_scope_id=persona_scope_id,
                **({"private_execution": context}
                   if context.has_runtime_attachment_scope() else {}),
                **({"run_lease": run_lease} if run_lease is not None else {}),
                **({"expected_assistant_digest": expected_assistant_digest}
                   if expected_assistant_digest is not None else {}),
            )
            if not observed.success:
                return TranscriptPersistenceResult(
                    status="unverified", conversation_id=conversation_id,
                    reason=("chat_run_finality_unverified"
                            if observed.error == "chat_run_finality_unverified"
                            else "committed_turn_read_unavailable"),
                )
            if not observed.data:
                return TranscriptPersistenceResult(
                    status="not_found", conversation_id=conversation_id,
                )
            return TranscriptPersistenceResult(
                status="already_persisted",
                conversation_id=conversation_id,
                user_message_id=user_id,
                assistant_message_id=assistant_id,
                persisted_messages=0,
            )
        except asyncio.CancelledError:
            raise
        except (PermissionError, ValueError) as exc:
            logger.warning(
                "chat.interrupted_turn_reconciliation_rejected",
                extra={
                    "correlation_id": context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return TranscriptPersistenceResult(
                status="unverified", conversation_id=conversation_id,
                reason="scope_or_identity_unverified",
            )
        except Exception as exc:
            logger.warning(
                "chat.interrupted_turn_reconciliation_failed",
                extra={
                    "correlation_id": context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return TranscriptPersistenceResult(
                status="unverified", conversation_id=conversation_id,
                reason="storage_unavailable",
            )

    async def persist_completed_turn(
        self,
        context: ChatExecutionContext,
        *,
        user_text: str,
        assistant_text: str,
        response_metadata: Optional[Dict[str, Any]] = None,
        run_lease: Optional["ChatRunLease"] = None,
        persona_scope_id: str | None = None,
    ) -> TranscriptPersistenceResult:
        """Persist one completed user/assistant turn through canonical storage.

        This method must only be called after response generation has completed.
        It deliberately performs no semantic-memory formation.
        """
        self._require_request_identity(context)
        conversation_id = resolve_runtime_conversation_id(context)
        user_text = str(user_text or "").strip()
        assistant_text = str(assistant_text or "").strip()

        if not user_text or not assistant_text:
            return TranscriptPersistenceResult(
                status="skipped",
                conversation_id=conversation_id,
                reason="incomplete_turn",
            )

        try:
            conversation_id = await self.ensure_conversation(
                context,
                first_user_message=user_text,
                persona_scope_id=persona_scope_id,
            )
            user_message_id = self._message_id(
                context=context,
                conversation_id=conversation_id,
                role="user",
            )
            assistant_message_id = self._message_id(
                context=context,
                conversation_id=conversation_id,
                role="assistant",
            )

            common_metadata = {
                "request_id": context.request_id,
                "correlation_id": context.correlation_id,
                "session_id": context.session_id,
                "conversation_id": conversation_id,
                "source": "chat_runtime",
                "authorized_user_id": context.user_id,
                **({"persona_scope_id": persona_scope_id} if persona_scope_id else {}),
            }

            user_message = Message(
                id=user_message_id,
                conversation_id=conversation_id,
                tenant_id=context.tenant_id,
                role="user",
                content=user_text,
                metadata={**common_metadata, "transcript_actor": "user"},
            )
            assistant_message = Message(
                id=assistant_message_id,
                conversation_id=conversation_id,
                tenant_id=context.tenant_id,
                role="assistant",
                content=assistant_text,
                metadata={
                    **{k: v for k, v in (response_metadata or {}).items()
                       if k not in {"persona_scope_id", COMPLETED_ATTACHMENT_RECEIPT_KEY}},
                    **common_metadata,
                    "transcript_actor": "assistant",
                },
            )
            if run_lease is not None:
                from ai_karen_engine.persistence.repositories.chat_run_repository import (
                    draft_attachment_digest_from_submission_id,
                )
                submission_id = run_lease.submission_id
                if (
                    submission_id is not None
                    and draft_attachment_digest_from_submission_id(submission_id) is not None
                ):
                    try:
                        if not context.has_runtime_attachment_scope():
                            raise PermissionError("attachment_session_denied")
                        refs = [
                            {"source_id": item["source_id"], "revision": item["revision"]}
                            for item in context.runtime_attachment_documents()
                        ]
                        assistant_message.metadata[COMPLETED_ATTACHMENT_RECEIPT_KEY] = (
                            build_completed_attachment_receipt(
                                user_message, submission_id, refs,
                            )
                        )
                    except (PermissionError, ValueError, TypeError, KeyError):
                        return TranscriptPersistenceResult(
                            status="rejected", conversation_id=conversation_id,
                            reason="attachment_session_denied",
                        )
            if context.has_runtime_attachment_scope():
                try:
                    write_result = await self._repository.add_completed_turn(
                        user_message, assistant_message, run_lease=run_lease,
                        private_execution=context,
                    )
                except TypeError:
                    return TranscriptPersistenceResult(
                        status="rejected", conversation_id=conversation_id,
                        reason="attachment_session_denied",
                    )
            elif run_lease is not None:
                write_result = await self._repository.add_completed_turn(
                    user_message, assistant_message, run_lease=run_lease,
                )
            else:
                write_result = await self._repository.add_completed_turn(
                    user_message, assistant_message,
                )
            if not write_result.success:
                if (
                    write_result.error == "completed_turn_write_failed"
                    and write_result.metadata.get("commit_outcome_uncertain") is True
                ):
                    receipt = await self.reconcile_interrupted_turn(
                        context, user_text=user_text, assistant_text=assistant_text,
                        persona_scope_id=persona_scope_id, run_lease=run_lease,
                        expected_assistant_digest=canonical_message_digest(assistant_message),
                    )
                    if receipt.success:
                        return receipt
                    # A negative or unavailable observation is not proof that
                    # an uncertain commit rolled back (e.g. concurrent erasure).
                    return TranscriptPersistenceResult(
                        status="unverified", conversation_id=conversation_id,
                        reason="transcript_commit_outcome_unverified",
                    )
                return TranscriptPersistenceResult(
                    status="rejected" if write_result.error == "attachment_session_denied" else "failed",
                    conversation_id=conversation_id,
                    user_message_id=user_message_id,
                    assistant_message_id=assistant_message_id,
                    persisted_messages=0,
                    reason=_safe_repository_reason(write_result.error, "completed_turn_write_failed"),
                )
            persisted_count = int(write_result.data or 0)
            if persisted_count > 0 and persona_scope_id is None:
                try:
                    await self.refresh_conversation_summary(
                        replace(context, conversation_id=conversation_id),
                        allow_fallback_update=False,
                    )
                except Exception as exc:
                    logger.warning(
                        "conversation_summary_refresh_skipped",
                        extra={
                            "conversation_id": conversation_id,
                            "tenant_id": context.tenant_id,
                            "user_id": context.user_id,
                            "error_type": type(exc).__name__,
                        },
                    )
            return TranscriptPersistenceResult(
                status="already_persisted" if persisted_count == 0 else "persisted",
                conversation_id=conversation_id,
                user_message_id=user_message_id,
                assistant_message_id=assistant_message_id,
                persisted_messages=persisted_count,
            )
        except PermissionError as exc:
            logger.warning(
                "Transcript persistence rejected by conversation ownership",
                extra={
                    "conversation_id": conversation_id,
                    "tenant_id": context.tenant_id,
                    "user_id": context.user_id,
                    "correlation_id": context.correlation_id,
                },
            )
            return TranscriptPersistenceResult(
                status="rejected",
                conversation_id=conversation_id,
                reason=_safe_permission_reason(exc),
                error_type=type(exc).__name__,
            )
        except RuntimeError as exc:
            safe_reason = (
                exc.args[0]
                if (
                    len(exc.args) == 1
                    and type(exc.args[0]) is str
                    and exc.args[0] in {
                        "duplicate_conversation_id",
                        "conversation_lookup_failed",
                        "conversation_create_failed",
                    }
                )
                else "transcript_persistence_failed"
            )
            logger.warning(
                "Canonical transcript persistence rejected by repository state",
                extra={
                    "conversation_id": conversation_id,
                    "tenant_id": context.tenant_id,
                    "user_id": context.user_id,
                    "correlation_id": context.correlation_id,
                    "error_type": type(exc).__name__,
                    "reason": safe_reason,
                },
            )
            return TranscriptPersistenceResult(
                status="failed",
                conversation_id=conversation_id,
                reason=safe_reason,
                error_type=type(exc).__name__,
            )
        except Exception as exc:
            logger.error(
                "Canonical transcript persistence failed",
                extra={
                    "conversation_id": conversation_id,
                    "tenant_id": context.tenant_id,
                    "user_id": context.user_id,
                    "correlation_id": context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return TranscriptPersistenceResult(
                status="failed",
                conversation_id=conversation_id,
                reason="transcript_persistence_failed",
                error_type=type(exc).__name__,
            )

    @staticmethod
    def _message_id(
        *,
        context: ChatExecutionContext,
        conversation_id: str,
        role: str,
    ) -> str:
        """Return stable per-request message identity for retry idempotency."""
        identity = ":".join(
            (
                "ai-karen",
                "transcript",
                context.tenant_id,
                conversation_id,
                context.request_id,
                role,
            )
        )
        return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))

    @staticmethod
    def _require_scope_identity(context: ChatExecutionContext) -> None:
        missing = [
            name
            for name, value in (
                ("tenant_id", context.tenant_id),
                ("user_id", context.user_id),
            )
            if not str(value or "").strip()
        ]
        if missing:
            raise ValueError(
                "conversation_scope_identity_incomplete:" + ",".join(missing)
            )

    @classmethod
    def _require_session_identity(cls, context: ChatExecutionContext) -> None:
        cls._require_scope_identity(context)
        if not str(context.session_id or "").strip():
            raise ValueError("conversation_session_identity_incomplete:session_id")

    @classmethod
    def _require_conversation_identity(cls, context: ChatExecutionContext) -> None:
        cls._require_scope_identity(context)
        if not str(context.conversation_id or "").strip():
            raise ValueError(
                "conversation_identity_incomplete:conversation_id"
            )

    @classmethod
    def _require_request_identity(cls, context: ChatExecutionContext) -> None:
        cls._require_scope_identity(context)
        if not str(context.request_id or "").strip():
            raise ValueError("conversation_request_identity_incomplete:request_id")

    @classmethod
    def _require_message_identity(cls, context: ChatExecutionContext) -> None:
        cls._require_conversation_identity(context)
        if not str(context.request_id or "").strip():
            raise ValueError(
                "transcript_message_identity_incomplete:request_id"
            )


@dataclass(frozen=True)
class OwnedHistoryEvidence:
    snapshot: ConversationSnapshot
    recovery_run: Optional[dict[str, Any]]
    attestations: dict[str, tuple[str, str]]
    observed_activity: dict[str, tuple[str, str, str, list[dict[str, Any]]]]
    window_has_older: bool


async def read_owned_history_evidence(
    context: ChatExecutionContext,
    *,
    gateway: ConversationRuntimeGateway,
    ledger_factory: Callable[[], SqlChatRunRepository],
    text_mode: bool,
    include_activity: bool,
) -> OwnedHistoryEvidence:
    """Read one coherent owned history/ledger snapshot, never an execution grant."""
    context.require_authenticated_user()
    scope = {
        "tenant_id": context.tenant_id,
        "user_id": context.user_id,
        "conversation_id": context.require_conversation_id(),
    }
    async with async_transaction_scope(
        context.tenant_id, user_id=context.user_id, read_only_snapshot=True,
    ) as session:
        if text_mode:
            recent = await gateway.get_owned_recent_snapshot(
                context, message_limit=501, db_session=session,
            )
            window_has_older = len(recent.messages) > 500
            snapshot = ConversationSnapshot(
                conversation=recent.conversation, messages=recent.messages[-500:],
            )
        else:
            snapshot = await gateway.get_owned_snapshot(
                context, message_limit=501, db_session=session,
            )
            window_has_older = False
        # Instantiate only after the canonical owner check succeeds.
        ledger = ledger_factory()
        recovery_run = await ledger.read_recovery_run(**scope, db_session=session)
        attestations = await ledger.completed_replay_attestations(**scope, db_session=session)
        observed_activity = (
            await ledger.completed_agent_activity(**scope, db_session=session)
            if include_activity else {}
        )
    if window_has_older:
        eligible = {str(m.id) for m in snapshot.messages if str(m.role) == "assistant"}
        observed_activity = {
            identifier: activity for identifier, activity in observed_activity.items()
            if identifier in eligible
        }
    return OwnedHistoryEvidence(
        snapshot=snapshot, recovery_run=recovery_run, attestations=attestations,
        observed_activity=observed_activity, window_has_older=window_has_older,
    )


async def read_owned_historical_attachment_reference(
    context: ChatExecutionContext, *, assistant_message_id: str, ordinal: int,
) -> dict[str, str]:
    """Resolve provenance using the existing coherent owned history authority."""
    from ai_karen_engine.config.runtime import get_runtime_settings
    from ai_karen_engine.core.runtime.owned_history_projection import resolve_owned_historical_attachment
    from ai_karen_engine.persistence.repositories.chat_run_repository import SqlChatRunRepository

    await context.revalidate_runtime_attachment_session()
    evidence = await read_owned_history_evidence(
        context, gateway=get_conversation_runtime_gateway(),
        ledger_factory=SqlChatRunRepository, text_mode=False,
        include_activity=getattr(get_runtime_settings().features, "enable_ag_ui_event_journal", False),
    )
    return resolve_owned_historical_attachment(
        evidence, assistant_message_id=assistant_message_id, ordinal=ordinal,
    )


_gateway: Optional[ConversationRuntimeGateway] = None


def get_conversation_runtime_gateway() -> ConversationRuntimeGateway:
    """Return the process-wide runtime adapter for canonical conversations."""
    global _gateway
    if _gateway is None:
        _gateway = ConversationRuntimeGateway()
    return _gateway


def reset_conversation_runtime_gateway() -> None:
    """Reset the gateway singleton for deterministic tests."""
    global _gateway
    _gateway = None


__all__ = [
    "ConversationRuntimeGateway",
    "ConversationSnapshot",
    "TranscriptHistoryResult",
    "TranscriptPersistenceResult",
    "get_conversation_runtime_gateway",
    "reset_conversation_runtime_gateway",
    "resolve_runtime_conversation_id",
]
