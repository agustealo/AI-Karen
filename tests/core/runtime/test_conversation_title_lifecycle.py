"""Unit & API contract tests for KSR-TITLE lifecycle, repeated-title isolation, and keyset pagination."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.chat.conversation import (
    UpdateConversationRequest,
    list_conversations,
    update_conversation as update_conversation_route,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
)
from ai_karen_engine.core.runtime.conversation_title import (
    derive_deterministic_conversation_title,
    is_default_conversation_title,
)
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Conversation,
    ConversationQuery,
    ConversationRepository,
    Message,
    RepositoryResult,
)


class _InMemoryTitleRepo(ConversationRepository):
    def __init__(self) -> None:
        self.conversations: dict[tuple[str, str], Conversation] = {}
        self.messages: list[Message] = []
        self.fail_update_title: bool = False

    async def health_check(self) -> RepositoryResult[bool]:
        return RepositoryResult(success=True, data=True)

    async def create_conversation(self, conversation: Conversation) -> RepositoryResult[str]:
        self.conversations[(conversation.tenant_id, conversation.id)] = conversation
        return RepositoryResult(success=True, data=conversation.id)

    async def get_conversation(self, conversation_id: str, tenant_id: str, *, db_session=None):
        return RepositoryResult(success=True, data=self.conversations.get((tenant_id, conversation_id)))

    async def get_conversation_by_session(self, session_id: str, tenant_id: str, user_id: str):
        matches = [
            c for (t, _), c in self.conversations.items()
            if t == tenant_id and c.user_id == user_id and c.session_id == session_id
        ]
        matches.sort(key=lambda c: (c.updated_at, c.id), reverse=True)
        return RepositoryResult(success=True, data=matches[0] if matches else None)

    async def list_conversations(self, query: ConversationQuery):
        rows = [
            c for (t, _), c in self.conversations.items()
            if t == query.tenant_id
            and (query.user_id is None or c.user_id == query.user_id)
            and (query.is_active is None or c.is_active == query.is_active)
        ]
        rows.sort(key=lambda c: (c.updated_at or c.created_at, c.id), reverse=True)
        if query.before_updated_at is not None and query.before_conversation_id is not None:
            cursor = (query.before_updated_at, query.before_conversation_id)
            rows = [c for c in rows if (c.updated_at or c.created_at, c.id) < cursor]
            return RepositoryResult(success=True, data=rows[: query.limit])
        return RepositoryResult(success=True, data=rows[query.offset : query.offset + query.limit])

    async def count_conversations(self, query: ConversationQuery):
        rows = [
            c for (t, _), c in self.conversations.items()
            if t == query.tenant_id
            and (query.user_id is None or c.user_id == query.user_id)
            and (query.is_active is None or c.is_active == query.is_active)
        ]
        return RepositoryResult(success=True, data=len(rows))

    async def update_conversation(self, conversation: Conversation) -> RepositoryResult[bool]:
        key = (conversation.tenant_id, conversation.id)
        if key not in self.conversations:
            return RepositoryResult(success=True, data=False)
        self.conversations[key] = conversation
        return RepositoryResult(success=True, data=True)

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
        if self.fail_update_title:
            return RepositoryResult(success=False, error="database_unavailable")
        existing = self.conversations.get((tenant_id, conversation_id))
        if existing is None or existing.user_id != user_id:
            return RepositoryResult(success=True, data=False)
        meta = dict(existing.metadata or {})
        if meta.get("title_source") == "user":
            return RepositoryResult(success=True, data=False)
        current_rev = meta.get("title_revision", 0)
        if current_rev != expected_title_revision:
            return RepositoryResult(success=True, data=False)
        meta["title_source"] = title_source
        meta["title_revision"] = expected_title_revision + 1
        self.conversations[(tenant_id, conversation_id)] = replace(
            existing, title=title, metadata=meta,
        )
        return RepositoryResult(success=True, data=True)

    async def delete_conversation(self, conversation_id: str, tenant_id: str, *, user_id: str):
        removed = self.conversations.pop((tenant_id, conversation_id), None)
        return RepositoryResult(success=True, data=removed is not None)

    async def add_message(self, message: Message):
        self.messages.append(message)
        return RepositoryResult(success=True, data=message.id)

    async def get_messages(self, conversation_id: str, tenant_id: str, limit: int = 100, offset: int = 0, *, newest_first: bool = False, db_session=None):
        msgs = [m for m in self.messages if m.conversation_id == conversation_id and m.tenant_id == tenant_id]
        if newest_first:
            msgs = list(reversed(msgs))
        return RepositoryResult(success=True, data=msgs[offset : offset + limit])

    async def update_message(self, message: Message):
        return RepositoryResult(success=True, data=True)

    async def delete_message(self, message_id: str, tenant_id: str):
        return RepositoryResult(success=True, data=True)


def _ctx(tenant_id: str, user_id: str, session_id: str, conversation_id: str | None = None) -> ChatExecutionContext:
    return ChatExecutionContext(
        tenant_id=tenant_id,
        user_id=user_id,
        session_id=session_id,
        conversation_id=conversation_id,
        request_id=f"req-{uuid4()}",
        correlation_id=f"corr-{uuid4()}",
    )


@pytest.mark.parametrize(
    ("raw_input", "expected"),
    [
        (
            "Use our stopwatch feature inside our time query plugin. Make it available inside chat or pinned to the side.",
            "Stopwatch feature inside our time query plugin",
        ),
        (
            "Python programming language official documentation and history",
            "Python programming language official documentation and history",
        ),
        (
            "Oye, qué pasa? Can you help me plan my afternoon?",
            "Oye, qué pasa? Plan my afternoon",
        ),
        (
            "you gonna tell me how mi fi chat mi own language?",
            "How mi fi chat mi own language",
        ),
        ("Wa a gwaan?", "Wa a gwaan?"),
        ("Sak pase?", "Sak pase?"),
        ("Search the web for PostgreSQL 17 release notes", "PostgreSQL 17 release notes"),
        ("", None),
        ("   \n\t ", None),
        ("???...", None),
        ("New Conversation", None),
        ("New Chat", None),
    ],
)
def test_deterministic_conversation_title_examples_and_empty_guards(
    raw_input: str, expected: str | None,
) -> None:
    assert derive_deterministic_conversation_title(raw_input) == expected
    if expected is not None:
        assert len(expected) <= 64


def test_is_default_conversation_title() -> None:
    assert is_default_conversation_title(None) is True
    assert is_default_conversation_title("  ") is True
    assert is_default_conversation_title("New Conversation") is True
    assert is_default_conversation_title("new chat") is True
    assert is_default_conversation_title("Stopwatch feature inside our time query plugin") is False


@pytest.mark.asyncio
async def test_gateway_title_ownership_revision_protection_and_failure_surfacing() -> None:
    repo = _InMemoryTitleRepo()
    gateway = ConversationRuntimeGateway(repository=repo)
    tenant = str(uuid4())
    owner = str(uuid4())

    # Empty shell creation stays 'New Conversation' with title_source='default', title_revision=0
    shell = await gateway.ensure_session_snapshot(_ctx(tenant, owner, "sess-1"), title="New Conversation")
    assert shell.conversation.title == "New Conversation"
    assert shell.conversation.metadata["title_source"] == "default"
    assert shell.conversation.metadata["title_revision"] == 0

    conv_ctx = _ctx(tenant, owner, "sess-1", conversation_id=str(shell.conversation.id))

    # Generated title succeeds at expected_title_revision=0
    applied = await gateway.apply_generated_title(
        conv_ctx, title="Jamaican Patois Conversation", expected_title_revision=0,
    )
    assert applied is True
    snap = await gateway.get_owned_snapshot(conv_ctx)
    assert snap.conversation.title == "Jamaican Patois Conversation"
    assert snap.conversation.metadata["title_source"] == "generated"
    assert snap.conversation.metadata["title_revision"] == 1

    # Stale expected_title_revision=0 is rejected without mutating
    assert await gateway.apply_generated_title(
        conv_ctx, title="Stale Overwrite", expected_title_revision=0,
    ) is False
    assert (await gateway.get_owned_snapshot(conv_ctx)).conversation.title == "Jamaican Patois Conversation"

    # Manual user rename sets title_source='user' and blocks later automatic title generation
    await gateway.update_conversation(conv_ctx, title="My Custom Patois Guide")
    snap_user = await gateway.get_owned_snapshot(conv_ctx)
    assert snap_user.conversation.title == "My Custom Patois Guide"
    assert snap_user.conversation.metadata["title_source"] == "user"
    assert snap_user.conversation.metadata["title_revision"] == 2
    assert await gateway.apply_generated_title(
        conv_ctx, title="Late Model Override", expected_title_revision=2,
    ) is False
    assert (await gateway.get_owned_snapshot(conv_ctx)).conversation.title == "My Custom Patois Guide"

    # Storage failure on a non-user-owned conversation raises RuntimeError instead of succeeding silently
    shell2 = await gateway.ensure_session_snapshot(_ctx(tenant, owner, "sess-2"), title="New Conversation")
    repo.fail_update_title = True
    with pytest.raises(RuntimeError):
        await gateway.apply_generated_title(
            _ctx(tenant, owner, "sess-2", conversation_id=str(shell2.conversation.id)),
            title="Valid Title",
            expected_title_revision=0,
        )


@pytest.mark.asyncio
async def test_repeated_identical_prompts_keep_distinct_canonical_ids() -> None:
    repo = _InMemoryTitleRepo()
    gateway = ConversationRuntimeGateway(repository=repo)
    tenant, owner = str(uuid4()), str(uuid4())
    prompt = "Use our stopwatch feature inside our time query plugin."

    id_a = await gateway.ensure_conversation(_ctx(tenant, owner, "kcon-sw-1"), first_user_message=prompt)
    id_b = await gateway.ensure_conversation(_ctx(tenant, owner, "kcon-sw-2"), first_user_message=prompt)
    assert id_a != id_b
    assert len(repo.conversations) == 2


@pytest.mark.asyncio
async def test_list_conversations_keyset_pagination_and_validation() -> None:
    repo = _InMemoryTitleRepo()
    gateway = ConversationRuntimeGateway(repository=repo)
    tenant, owner = str(uuid4()), str(uuid4())
    base_ts = datetime(2026, 12, 1, 12, 0, 0)

    # Create 5 conversations with deterministic timestamps including a timestamp tie
    conv_ids = []
    for idx, delta_sec in enumerate([50, 40, 30, 30, 10]):
        cid = str(uuid4())
        conv_ids.append(cid)
        ts = base_ts.replace(second=delta_sec)
        await repo.create_conversation(
            Conversation(
                id=cid, tenant_id=tenant, user_id=owner, session_id=f"s-{idx}",
                title=f"Thread {idx}", created_at=ts, updated_at=ts,
            )
        )

    user_ctx = {"user_id": owner, "roles": ["user"]}
    page1 = await list_conversations(
        active_only=True, limit=2, offset=0,
        before_updated_at=None, before_conversation_id=None,
        conversation_gateway=gateway, tenant_id=tenant, user_ctx=user_ctx,
    )
    assert len(page1.conversations) == 2
    assert page1.total_count == 5
    assert page1.has_more is True

    last1 = page1.conversations[-1]
    page2 = await list_conversations(
        active_only=True, limit=2, offset=0,
        before_updated_at=datetime.fromisoformat(last1.updated_at).replace(tzinfo=timezone.utc),
        before_conversation_id=last1.id,
        conversation_gateway=gateway, tenant_id=tenant, user_ctx=user_ctx,
    )
    assert len(page2.conversations) == 2
    assert page2.has_more is True

    last2 = page2.conversations[-1]
    page3 = await list_conversations(
        active_only=True, limit=2, offset=0,
        before_updated_at=datetime.fromisoformat(last2.updated_at),
        before_conversation_id=last2.id,
        conversation_gateway=gateway, tenant_id=tenant, user_ctx=user_ctx,
    )
    assert len(page3.conversations) == 1
    assert page3.has_more is False

    returned_ids = [
        item.id for page in (page1, page2, page3) for item in page.conversations
    ]
    assert len(returned_ids) == 5
    assert set(returned_ids) == set(conv_ids)

    # Incomplete / invalid cursor fails closed with HTTP 400
    with pytest.raises(HTTPException) as exc1:
        await list_conversations(
            before_updated_at=base_ts, before_conversation_id=None,
            conversation_gateway=gateway, tenant_id=tenant, user_ctx=user_ctx,
        )
    assert exc1.value.status_code == 400

    with pytest.raises(HTTPException) as exc2:
        await list_conversations(
            before_updated_at=base_ts, before_conversation_id="not-a-uuid",
            conversation_gateway=gateway, tenant_id=tenant, user_ctx=user_ctx,
        )
    assert exc2.value.status_code == 400

    # Empty manual rename returns HTTP 400
    with pytest.raises(HTTPException) as exc3:
        await update_conversation_route(
            conversation_id=conv_ids[0],
            request=UpdateConversationRequest(title="   "),
            conversation_gateway=gateway, tenant_id=tenant, user_ctx=user_ctx,
        )
    assert exc3.value.status_code == 400
