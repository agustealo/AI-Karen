"""Regression tests for KUX-05 automatic conversation title generation."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    Conversation,
    ConversationRuntimeGateway,
    derive_conversation_title,
)


@dataclass
class _RepoResult:
    success: bool
    data: object = None
    error: str | None = None


class _FakeConversationRepo:
    def __init__(self, existing: Conversation | None) -> None:
        self.conversation = existing
        self.updated: list[Conversation] = []
        self.created: list[Conversation] = []

    async def get_conversation(self, conversation_id: str, tenant_id: str) -> _RepoResult:
        if self.conversation and self.conversation.id == conversation_id:
            return _RepoResult(success=True, data=self.conversation)
        return _RepoResult(success=True, data=None)

    async def update_conversation(self, conversation: Conversation) -> _RepoResult:
        self.conversation = conversation
        self.updated.append(conversation)
        return _RepoResult(success=True, data=True)

    async def create_conversation(self, conversation: Conversation) -> _RepoResult:
        self.conversation = conversation
        self.created.append(conversation)
        return _RepoResult(success=True, data=conversation)

    async def get_messages(self, *_args, **_kwargs) -> _RepoResult:
        return _RepoResult(success=True, data=[])


def _ctx(conversation_id: str = "11111111-1111-4111-8111-111111111111") -> ChatExecutionContext:
    return ChatExecutionContext(
        tenant_id="22222222-2222-4222-8222-222222222222",
        user_id="33333333-3333-4333-8333-333333333333",
        session_id=conversation_id,
        conversation_id=conversation_id,
        request_id="req-1",
        correlation_id="corr-1",
    )


def test_derive_conversation_title_strips_filler_and_bounds_length() -> None:
    assert derive_conversation_title("Can you please audit our memory implementation?") == (
        "Audit our memory implementation"
    )
    assert derive_conversation_title("I want to schedule a daily briefing about Jamaica") == (
        "Schedule a daily briefing about Jamaica"
    )
    long_prompt = "Explain " + " ".join(["architecture"] * 20)
    derived = derive_conversation_title(long_prompt, max_length=64)
    assert derived is not None
    assert len(derived) <= 64
    assert not derived.endswith(" ")


@pytest.mark.asyncio
async def test_ensure_conversation_auto_titles_default_shell_but_preserves_manual_title() -> None:
    conv_id = "11111111-1111-4111-8111-111111111111"
    default_conv = Conversation(
        id=conv_id,
        tenant_id="22222222-2222-4222-8222-222222222222",
        user_id="33333333-3333-4333-8333-333333333333",
        session_id=conv_id,
        title="New Conversation",
        metadata={"source": "session_bootstrap"},
    )
    repo = _FakeConversationRepo(default_conv)
    gateway = ConversationRuntimeGateway(repo)

    await gateway.ensure_conversation(
        _ctx(conv_id),
        first_user_message="Please help me troubleshoot my provider connection.",
    )
    assert len(repo.updated) == 1
    assert repo.updated[0].title == "Troubleshoot my provider connection"

    # Manual rename sets manual_title and must not be overwritten later.
    await gateway.update_conversation(_ctx(conv_id), title="My Custom Title")
    assert repo.conversation is not None
    assert repo.conversation.metadata.get("manual_title") is True

    # Even if title is renamed to something else, ensure_conversation preserves it.
    await gateway.ensure_conversation(
        _ctx(conv_id),
        first_user_message="Another completely different question",
    )
    assert repo.conversation.title == "My Custom Title"
