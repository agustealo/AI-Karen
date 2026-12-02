"""Conversation repository contract for KAREN's durable conversation layer."""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from abc import abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from ai_karen_engine.persistence.repositories.chat_run_repository import ChatRunLease
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

from .base import Repository, RepositoryResult


@dataclass
class Conversation:
    """Canonical conversation representation."""

    id: str
    tenant_id: str
    user_id: str
    session_id: Optional[str] = None
    title: Optional[str] = None
    is_active: bool = True
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    summary: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Message:
    """Canonical message representation."""

    id: str
    conversation_id: str
    tenant_id: str
    role: str
    content: str
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    parent_message_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def canonical_message_digest(message: Message) -> str:
    """Digest exactly the saved canonical assistant message, not its UI projection.

    The payload is stable across JSONB round trips and binds the id, conversation
    owner scope, role, text and ALL metadata, including evidence provenance.
    """
    payload = {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "tenant_id": message.tenant_id,
        "role": message.role,
        "content": message.content,
        "metadata": message.metadata,
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_draft_attachment_references(value: object) -> list[dict[str, str]]:
    """Validate a bounded, ordered set of canonical metadata references."""
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError("composer_attachment_invalid")
    seen: set[str] = set()
    references: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"source_id", "revision"}:
            raise ValueError("composer_attachment_invalid")
        source_id, revision = item["source_id"], item["revision"]
        if (
            not isinstance(source_id, str)
            or not isinstance(revision, str)
            or not re.fullmatch(r"[a-f0-9]{64}", revision)
        ):
            raise ValueError("composer_attachment_invalid")
        try:
            canonical_id = str(uuid.UUID(source_id))
        except ValueError:
            raise ValueError("composer_attachment_invalid") from None
        if source_id != canonical_id or source_id in seen:
            raise ValueError("composer_attachment_invalid")
        seen.add(source_id)
        references.append({"source_id": source_id, "revision": revision})
    return references


def draft_attachment_selection_digest(value: object) -> str:
    """Digest the exact ordered, validated selection, never document bytes."""
    references = validate_draft_attachment_references(value)
    if not references:
        raise ValueError("composer_attachment_invalid")
    encoded = json.dumps(
        references, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


COMPLETED_ATTACHMENT_RECEIPT_KEY = "verified_attachment_receipt_v1"


def build_completed_attachment_receipt(
    user_message: Message, submission_id: str, references: object,
) -> dict[str, Any]:
    """Bind an exact user message and ordered selection; grants no file access."""
    from ai_karen_engine.persistence.repositories.chat_run_repository import (
        draft_attachment_digest_from_submission_id,
    )

    selected = validate_draft_attachment_references(references)
    digest = draft_attachment_digest_from_submission_id(submission_id)
    if (
        user_message.role != "user"
        or not selected
        or digest is None
        or draft_attachment_selection_digest(selected) != digest
    ):
        raise ValueError("attachment_session_denied")
    return {
        "schema_version": 1,
        "submission_id": submission_id,
        "user_message_id": user_message.id,
        "user_message_digest": canonical_message_digest(user_message),
        "references": selected,
    }


def verify_completed_attachment_receipt(
    receipt: object, user_message: Message, submission_id: str, references: object,
) -> bool:
    """Compare against independently authorized evidence, not receipt assertions."""
    if not isinstance(receipt, dict) or type(receipt.get("schema_version")) is not int:
        return False
    try:
        return receipt == build_completed_attachment_receipt(
            user_message, submission_id, references,
        )
    except (ValueError, TypeError, OverflowError):
        return False


@dataclass(frozen=True)
class ConversationTextSearchQuery:
    """Internal lexical discovery contract for ordinary owned history."""

    tenant_id: str
    user_id: str
    text: str
    limit: int = 20
    before_updated_at: Optional[datetime] = None
    before_conversation_id: Optional[str] = None

    def validate(self) -> None:
        uuid.UUID(self.tenant_id)
        uuid.UUID(self.user_id)
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 160:
            raise ValueError("invalid_conversation_search_text")
        if "\x00" in self.text:
            raise ValueError("invalid_conversation_search_text")
        if type(self.limit) is not int or not 1 <= self.limit <= 50:
            raise ValueError("invalid_conversation_search_limit")
        if (self.before_updated_at is None) != (self.before_conversation_id is None):
            raise ValueError("incomplete_conversation_search_cursor")
        if self.before_updated_at is not None:
            if not isinstance(self.before_updated_at, datetime) or self.before_updated_at.tzinfo is not None:
                raise ValueError("invalid_conversation_search_cursor")
            uuid.UUID(self.before_conversation_id)


@dataclass(frozen=True)
class ConversationTextSearchHit:
    conversation_id: str
    title: str
    updated_at: datetime
    match_kind: str
    excerpt: str
    message_id: Optional[str]


@dataclass(frozen=True)
class ConversationTextSearchPage:
    hits: tuple[ConversationTextSearchHit, ...]
    has_more: bool


@dataclass(frozen=True)
class ConversationHybridSearchQuery:
    """Bounded hybrid lexical + full-text + optional vector discovery contract."""

    tenant_id: str
    user_id: str
    text: str
    limit: int = 20
    updated_after: Optional[datetime] = None
    updated_before: Optional[datetime] = None
    include_archived: bool = False
    include_semantic: bool = True
    sort: str = "relevance"
    before_score: Optional[float] = None
    before_updated_at: Optional[datetime] = None
    before_conversation_id: Optional[str] = None
    query_embedding: Optional[tuple[float, ...]] = None

    def validate(self) -> None:
        uuid.UUID(self.tenant_id)
        uuid.UUID(self.user_id)
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 160:
            raise ValueError("invalid_conversation_search_text")
        if "\x00" in self.text:
            raise ValueError("invalid_conversation_search_text")
        if type(self.limit) is not int or not 1 <= self.limit <= 50:
            raise ValueError("invalid_conversation_search_limit")
        if type(self.include_archived) is not bool or type(self.include_semantic) is not bool:
            raise ValueError("invalid_conversation_search_flags")
        if self.sort not in {"relevance", "recent"}:
            raise ValueError("invalid_conversation_search_sort")
        if self.updated_after is not None and (
            not isinstance(self.updated_after, datetime) or self.updated_after.tzinfo is not None
        ):
            raise ValueError("invalid_conversation_search_dates")
        if self.updated_before is not None and (
            not isinstance(self.updated_before, datetime) or self.updated_before.tzinfo is not None
        ):
            raise ValueError("invalid_conversation_search_dates")
        if (
            self.updated_after is not None
            and self.updated_before is not None
            and self.updated_after > self.updated_before
        ):
            raise ValueError("invalid_conversation_search_dates")
        if (self.before_updated_at is None) != (self.before_conversation_id is None):
            raise ValueError("incomplete_conversation_search_cursor")
        if self.before_updated_at is not None:
            if not isinstance(self.before_updated_at, datetime) or self.before_updated_at.tzinfo is not None:
                raise ValueError("invalid_conversation_search_cursor")
            uuid.UUID(self.before_conversation_id)
            if self.sort == "relevance":
                if (
                    isinstance(self.before_score, bool)
                    or not isinstance(self.before_score, (int, float))
                    or not math.isfinite(float(self.before_score))
                ):
                    raise ValueError("invalid_conversation_search_cursor")
        elif self.before_score is not None:
            raise ValueError("incomplete_conversation_search_cursor")
        if self.query_embedding is not None:
            if (
                not isinstance(self.query_embedding, (tuple, list))
                or len(self.query_embedding) != 768
                or any(
                    isinstance(v, bool)
                    or not isinstance(v, (int, float))
                    or not math.isfinite(float(v))
                    for v in self.query_embedding
                )
            ):
                raise ValueError("invalid_conversation_search_embedding")


@dataclass(frozen=True)
class ConversationHybridSearchHit:
    conversation_id: str
    title: str
    updated_at: datetime
    is_active: bool
    match_kind: str
    match_signals: tuple[str, ...]
    relevance_score: float
    excerpt: str
    message_id: Optional[str]


@dataclass(frozen=True)
class ConversationHybridSearchPage:
    hits: tuple[ConversationHybridSearchHit, ...]
    has_more: bool
    retrieval_mode: str
    semantic_status: str


@dataclass(frozen=True)
class ConversationCollection:
    """User-owned saved conversation collection."""

    collection_id: str
    tenant_id: str
    user_id: str
    name: str
    description: Optional[str]
    created_at: datetime
    updated_at: datetime
    conversation_ids: tuple[str, ...] = ()
    conversation_count: int = 0


@dataclass(frozen=True)
class ConversationOrganizationCandidate:
    """Lightweight read-only projection of an owned non-private conversation."""

    conversation_id: str
    title: str
    summary: Optional[str]
    tags: tuple[str, ...]
    is_active: bool
    updated_at: datetime
    sample_user_texts: tuple[str, ...] = ()


@dataclass
class ConversationQuery:
    """Query parameters for conversations."""

    tenant_id: str
    user_id: Optional[str] = None
    is_active: Optional[bool] = None
    tags: List[str] = field(default_factory=list)
    created_after: Optional[datetime] = None
    limit: int = 50
    offset: int = 0
    before_updated_at: Optional[datetime] = None
    before_conversation_id: Optional[str] = None
    collection_id: Optional[str] = None


class ConversationRepository(Repository):
    """Canonical contract for durable conversation persistence.

    All conversation, message, and revision state flows through this
    repository.  Duplicate stores (chat_conversations, conversations)
    are converged behind this interface.
    """

    @abstractmethod
    async def create_conversation(self, conversation: Conversation) -> RepositoryResult[str]:
        """Create a conversation. Returns the assigned id."""

    @abstractmethod
    async def get_conversation(
        self, conversation_id: str, tenant_id: str,
        *, db_session: Optional[AsyncSession] = None,
    ) -> RepositoryResult[Optional[Conversation]]:
        """Retrieve a conversation by id."""

    @abstractmethod
    async def list_conversations(self, query: ConversationQuery) -> RepositoryResult[Sequence[Conversation]]:
        """List conversations matching query filters."""

    async def search_owned_text(self, query: ConversationTextSearchQuery) -> RepositoryResult:
        """Fail closed for adapters without an implemented owned-search path."""
        return RepositoryResult(success=False, error="conversation_storage_unavailable")

    async def has_owned_conversation_embeddings(
        self, tenant_id: str, user_id: str,
    ) -> RepositoryResult[bool]:
        """Return whether the principal has indexed conversation embeddings."""
        del tenant_id, user_id
        return RepositoryResult(success=True, data=False)

    async def search_owned_hybrid(
        self, query: ConversationHybridSearchQuery,
    ) -> RepositoryResult[ConversationHybridSearchPage]:
        """Fail closed for adapters without an implemented owned hybrid-search path."""
        del query
        return RepositoryResult(success=False, error="conversation_storage_unavailable")

    @abstractmethod
    async def get_conversation_by_session(
        self,
        session_id: str,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[Optional[Conversation]]:
        """Retrieve one tenant/user-owned conversation by runtime session id."""

    @abstractmethod
    async def count_conversations(
        self,
        query: ConversationQuery,
    ) -> RepositoryResult[int]:
        """Count conversations matching the same tenant/user filters as list."""

    @abstractmethod
    async def update_conversation(self, conversation: Conversation) -> RepositoryResult[bool]:
        """Update conversation metadata, title, tags, etc."""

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
        """Atomically update title only if revision matches and title is not user-owned."""
        return RepositoryResult(success=False, error="conversation_storage_unavailable")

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
        """Atomically persist summary + revision metadata only if transcript head matches."""
        return RepositoryResult(success=False, error="conversation_storage_unavailable")

    @abstractmethod
    async def delete_conversation(
        self, conversation_id: str, tenant_id: str, *, user_id: str
    ) -> RepositoryResult[bool]:
        """Delete a conversation and its messages."""

    async def get_composer_draft(
        self, conversation_id: str, tenant_id: str, *, user_id: str
    ) -> RepositoryResult[Dict[str, Any]]:
        """Read one owned unsent draft. Missing implementations fail closed."""
        return RepositoryResult(success=False, error="composer_draft_not_supported")

    async def put_composer_draft(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
        content: str, expected_revision: int,
    ) -> RepositoryResult[Dict[str, Any]]:
        """Atomically CAS one owned draft; never append it to the transcript."""
        return RepositoryResult(success=False, error="composer_draft_not_supported")

    async def get_composer_draft_with_attachments(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
    ) -> RepositoryResult[Dict[str, Any]]:
        """Read owned draft references, without conferring content access."""
        return RepositoryResult(success=False, error="composer_attachment_not_supported")

    async def put_composer_draft_with_attachments(
        self, conversation_id: str, tenant_id: str, *, user_id: str,
        content: str, expected_revision: int,
        attachment_references: list[dict[str, str]],
    ) -> RepositoryResult[Dict[str, Any]]:
        """Atomically replace text and references; unsupported stores deny."""
        return RepositoryResult(success=False, error="composer_attachment_not_supported")

    @abstractmethod
    async def add_message(self, message: Message) -> RepositoryResult[str]:
        """Append a message to a conversation."""

    async def add_completed_turn(
        self, user_message: Message, assistant_message: Message,
        *, run_lease: Optional["ChatRunLease"] = None,
        private_execution: Optional["ChatExecutionContext"] = None,
    ) -> RepositoryResult[int]:
        """Atomically persist a pair; unsupported repositories fail closed."""
        return RepositoryResult(
            success=False, error="atomic_completed_turn_not_supported"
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
        """Verify an exact committed pair after an interrupted write.

        This is a scoped read-only reconciliation contract, not a second writer.
        For a leased run the same transaction must also verify the exact
        run-ledger message IDs and canonical assistant digest.
        Unsupported stores must not fabricate a negative or positive receipt.
        """
        return RepositoryResult(success=False, error="committed_turn_read_not_supported")

    @abstractmethod
    async def get_messages(
        self, conversation_id: str, tenant_id: str, limit: int = 100, offset: int = 0,
        *, newest_first: bool = False, db_session: Optional[AsyncSession] = None,
    ) -> RepositoryResult[List[Message]]:
        """Read canonical messages in a bounded deterministic order.

        Normal reads remain chronological. Only an explicit, owner-governed
        recent-window read may request reverse chronological order. Consumers
        must reverse that result for the visible canonical conversation.
        """

    @abstractmethod
    async def update_message(self, message: Message) -> RepositoryResult[bool]:
        """Update an existing message."""

    @abstractmethod
    async def delete_message(self, message_id: str, tenant_id: str) -> RepositoryResult[bool]:
        """Delete a message."""

    async def list_collections(
        self,
        tenant_id: str,
        user_id: str,
        *,
        include_archived_members: bool = True,
    ) -> RepositoryResult[tuple[ConversationCollection, ...]]:
        """List saved user-owned collections; fail closed when unsupported."""
        del tenant_id, user_id, include_archived_members
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")

    async def create_collection(
        self,
        *,
        tenant_id: str,
        user_id: str,
        name: str,
        description: Optional[str] = None,
        conversation_ids: Sequence[str] = (),
    ) -> RepositoryResult[ConversationCollection]:
        """Create one user-owned collection; fail closed when unsupported."""
        del tenant_id, user_id, name, description, conversation_ids
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")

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
        """Rename one user-owned collection; fail closed when unsupported."""
        del collection_id, tenant_id, user_id, name, description, update_description
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")

    async def delete_collection(
        self,
        collection_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[bool]:
        """Delete one user-owned collection (preserving conversations); fail closed when unsupported."""
        del collection_id, tenant_id, user_id
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")

    async def add_collection_member(
        self,
        collection_id: str,
        conversation_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[bool]:
        """Add an owned non-private conversation to an owned collection."""
        del collection_id, conversation_id, tenant_id, user_id
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")

    async def remove_collection_member(
        self,
        collection_id: str,
        conversation_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> RepositoryResult[bool]:
        """Remove a conversation from an owned collection without deleting the conversation."""
        del collection_id, conversation_id, tenant_id, user_id
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")

    async def list_organization_candidates(
        self,
        tenant_id: str,
        user_id: str,
        *,
        include_archived: bool = False,
        limit: int = 120,
    ) -> RepositoryResult[tuple[ConversationOrganizationCandidate, ...]]:
        """List owned non-private candidates for read-only suggestion and relation analysis."""
        del tenant_id, user_id, include_archived, limit
        return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
