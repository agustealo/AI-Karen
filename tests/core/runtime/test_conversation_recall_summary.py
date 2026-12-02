"""Unit & API tests for KSR-SUMMARY and KSR-RESUME (grounded, revision-bound, read-only recall)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.chat.conversation import (
    _canonical_snapshot_to_response,
    get_conversation_recall,
    refresh_conversation_recall,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_recall import (
    RECALL_EXECUTION_NOTICE,
    RECALL_SUMMARY_SCHEMA_VERSION,
    build_conversation_recall_summary,
    compute_transcript_digest,
    is_stored_recall_summary_current,
)
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
    ConversationSnapshot,
)
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Conversation,
    ConversationQuery,
    ConversationRepository,
    Message,
    RepositoryResult,
)


class _RecallRepo(ConversationRepository):
    def __init__(self) -> None:
        self.conversations: dict[tuple[str, str], Conversation] = {}
        self.messages: list[Message] = []
        self.drafts: dict[tuple[str, str, str], dict] = {}
        self.write_calls: list[str] = []
        self.stale_summary_race: bool = False

    async def health_check(self) -> RepositoryResult[bool]:
        return RepositoryResult(success=True, data=True)

    async def create_conversation(self, conversation: Conversation) -> RepositoryResult[str]:
        self.write_calls.append("create_conversation")
        self.conversations[(conversation.tenant_id, conversation.id)] = conversation
        return RepositoryResult(success=True, data=conversation.id)

    async def get_conversation(self, conversation_id: str, tenant_id: str, *, db_session=None):
        return RepositoryResult(success=True, data=self.conversations.get((tenant_id, conversation_id)))

    async def get_conversation_by_session(self, session_id: str, tenant_id: str, user_id: str):
        return RepositoryResult(success=True, data=None)

    async def list_conversations(self, query: ConversationQuery):
        return RepositoryResult(success=True, data=[])

    async def count_conversations(self, query: ConversationQuery):
        return RepositoryResult(success=True, data=len(self.conversations))

    async def update_conversation(self, conversation: Conversation) -> RepositoryResult[bool]:
        self.write_calls.append("update_conversation")
        self.conversations[(conversation.tenant_id, conversation.id)] = conversation
        return RepositoryResult(success=True, data=True)

    async def update_summary_if_current(
        self,
        conversation_id: str,
        tenant_id: str,
        *,
        user_id: str,
        summary_text: str,
        recall_envelope: dict,
        expected_message_count: int,
        expected_last_message_id: str | None,
        expected_persona_scope_id: str | None = None,
    ) -> RepositoryResult[bool]:
        self.write_calls.append("update_summary_if_current")
        conv = self.conversations.get((tenant_id, conversation_id))
        if conv is None or conv.user_id != user_id:
            return RepositoryResult(success=True, data=False)
        if (conv.metadata or {}).get("persona_scope_id") is not None or expected_persona_scope_id is not None:
            return RepositoryResult(success=False, error="private_persona_summary_denied")
        canonical = [
            m for m in self.messages
            if m.conversation_id == conversation_id and m.tenant_id == tenant_id
            and m.role in {"user", "assistant"}
        ]
        if (
            self.stale_summary_race
            or len(canonical) != expected_message_count
            or (str(canonical[-1].id) if canonical else None) != expected_last_message_id
        ):
            return RepositoryResult(success=True, data=False)
        next_meta = dict(conv.metadata or {})
        next_meta[RECALL_SUMMARY_SCHEMA_VERSION] = {
            **recall_envelope,
            "stored_at": "2026-12-01T19:00:00Z",
        }
        self.conversations[(tenant_id, conversation_id)] = replace(
            conv, summary=summary_text, metadata=next_meta,
        )
        return RepositoryResult(success=True, data=True)

    async def delete_conversation(self, conversation_id: str, tenant_id: str, *, user_id: str):
        self.write_calls.append("delete_conversation")
        self.conversations.pop((tenant_id, conversation_id), None)
        return RepositoryResult(success=True, data=True)

    async def add_message(self, message: Message):
        self.write_calls.append("add_message")
        self.messages.append(message)
        return RepositoryResult(success=True, data=message.id)

    async def get_messages(
        self, conversation_id: str, tenant_id: str, limit: int = 100, offset: int = 0,
        *, newest_first: bool = False, db_session=None,
    ):
        msgs = [
            m for m in self.messages
            if m.conversation_id == conversation_id and m.tenant_id == tenant_id
        ]
        if newest_first:
            msgs = list(reversed(msgs))
        return RepositoryResult(success=True, data=msgs[offset : offset + limit])

    async def get_composer_draft_with_attachments(self, conversation_id: str, tenant_id: str, *, user_id: str):
        data = self.drafts.get((tenant_id, user_id, conversation_id), {"text": "", "revision": 0, "attachment_references": []})
        return RepositoryResult(success=True, data=data)

    async def update_message(self, message: Message):
        return RepositoryResult(success=True, data=True)

    async def delete_message(self, message_id: str, tenant_id: str):
        return RepositoryResult(success=True, data=True)


def _ctx(tenant_id: str, user_id: str, conv_id: str) -> ChatExecutionContext:
    return ChatExecutionContext(
        tenant_id=tenant_id,
        user_id=user_id,
        conversation_id=conv_id,
        session_id=f"sess-{conv_id}",
        request_id=f"req-{uuid4()}",
        correlation_id=f"corr-{uuid4()}",
    )


def test_grounded_recall_distinguishes_verified_outcomes_recommendations_decisions_and_blockers() -> None:
    tenant, owner, cid = str(uuid4()), str(uuid4()), str(uuid4())
    now = datetime(2026, 12, 1, 18, 0, 0)
    conv = Conversation(
        id=cid, tenant_id=tenant, user_id=owner, title="Daily News Briefing",
        tags=["news"], created_at=now, updated_at=now,
    )
    m1 = Message(id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="user",
                 content="What are your capabilities?")
    m2 = Message(
        id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="assistant",
        content="Karen observed 11 registered core capability contracts.",
        metadata={
            "runtime_engine": "direct_capability",
            "response_source": "runtime_registry_observation",
            "structured_content": {
                "status": "observed",
                "required_capability": "runtime.inspect",
                "action_proposal": {
                    "status": "offered",
                    "suggested_purpose": "prepare a morning briefing of relevant news",
                    "authorization_granted": False,
                },
            },
        },
    )
    m3 = Message(
        id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="user",
        content="Yes, prepare a morning briefing of relevant news",
        metadata={"clarification_resolved": True},
    )
    m4 = Message(
        id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="assistant",
        content="To schedule this task, specify time, timezone, and registered agent ID.",
        metadata={
            "runtime_engine": "direct_capability",
            "response_source": "capability_unavailable",
            "degraded_mode": True,
            "degradation_reason": "automation_requirements_missing",
            "structured_content": {
                "status": "needs_input",
                "required_capability": "automation.create",
                "missing_fields": ["local_time", "timezone_id", "registered_agent"],
            },
            "pending_clarification": {
                "slot": "automation.details",
                "status": "awaiting_user",
                "missing_fields": ["local_time", "timezone_id", "registered_agent"],
            },
        },
    )
    # Hallucinated prose from provider_runtime claiming a schedule MUST NEVER become verified!
    m5 = Message(
        id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="assistant",
        content="A recurring task has been scheduled: Agent ID: ''",
        metadata={"runtime_engine": "ollama", "response_source": "provider_runtime"},
    )
    msgs = [m1, m2, m3, m4, m5]
    brief = build_conversation_recall_summary(
        conv, msgs,
        draft_info={"text": "Every morning at 7:00 AM America/Detroit", "attachment_references": []},
    )
    assert brief["status"] == "ready"
    assert brief["read_only"] is True
    assert brief["execution_notice"] == RECALL_EXECUTION_NOTICE
    assert brief["last_verified_objective"]["source_message_id"] == m1.id
    assert len(brief["verified_outcomes"]) == 1
    assert brief["verified_outcomes"][0]["source_message_id"] == m2.id
    assert brief["verified_outcomes"][0]["kind"] == "runtime_observation"
    # Hallucinated m5 must NOT appear in verified_outcomes
    assert all(item["source_message_id"] != m5.id for item in brief["verified_outcomes"])
    assert len(brief["assistant_recommendations"]) == 1
    assert brief["assistant_recommendations"][0]["executed"] is False
    assert len(brief["user_decisions"]) == 1
    assert brief["user_decisions"][0]["source_message_id"] == m3.id
    assert any(item["kind"] == "pending_clarification" and item["missing_fields"] == ["local_time", "timezone_id", "registered_agent"] for item in brief["outstanding_work"])
    assert any(item["kind"] == "unsent_draft" for item in brief["outstanding_work"])
    assert any(item["source_message_id"] == m4.id for item in brief["blockers"])
    assert set(brief["source_message_ids"]).issuperset({m1.id, m2.id, m3.id, m4.id})


def test_stale_summary_rejected_when_transcript_advances() -> None:
    cid, tenant, owner = str(uuid4()), str(uuid4()), str(uuid4())
    m1 = Message(id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="user", content="Kenya news")
    m2 = Message(id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="assistant", content="Headline 1")
    digest_v1 = compute_transcript_digest([m1, m2])
    conv = Conversation(
        id=cid, tenant_id=tenant, user_id=owner, title="Kenya News",
        metadata={
            RECALL_SUMMARY_SCHEMA_VERSION: {
                "schema_version": RECALL_SUMMARY_SCHEMA_VERSION,
                "message_count": 2,
                "last_message_id": m2.id,
                "transcript_digest": digest_v1,
                "persona_scope_id": None,
            }
        },
    )
    assert is_stored_recall_summary_current(
        conv.metadata, message_count=2, last_message_id=m2.id,
        transcript_digest=digest_v1, persona_scope_id=None,
    ) is True

    m3 = Message(id=str(uuid4()), conversation_id=cid, tenant_id=tenant, role="user", content="Detroit news")
    digest_v2 = compute_transcript_digest([m1, m2, m3])
    assert is_stored_recall_summary_current(
        conv.metadata, message_count=3, last_message_id=m3.id,
        transcript_digest=digest_v2, persona_scope_id=None,
    ) is False


@pytest.mark.asyncio
async def test_recall_endpoints_enforce_empty_readonly_cas_private_persona_and_cross_tenant_isolation() -> None:
    repo = _RecallRepo()
    gateway = ConversationRuntimeGateway(repository=repo)
    tenant_a, tenant_b = str(uuid4()), str(uuid4())
    owner_a, other_user = str(uuid4()), str(uuid4())

    # 1. Empty conversation -> empty status, zero fabrication, read-only zero writes
    empty_id = str(uuid4())
    repo.conversations[(tenant_a, empty_id)] = Conversation(
        id=empty_id, tenant_id=tenant_a, user_id=owner_a, title="New Conversation",
    )
    empty_resp = await get_conversation_recall(
        conversation_id=empty_id, conversation_gateway=gateway,
        tenant_id=tenant_a, user_ctx={"user_id": owner_a},
    )
    assert empty_resp.status_code == 200
    assert b'"status":"empty"' in empty_resp.body
    assert b'"preview":null' in empty_resp.body
    assert repo.write_calls == []

    # 2. Populated conversation -> GET /recall makes 0 writes; POST /recall/refresh commits CAS summary without changing updated_at
    active_id = str(uuid4())
    orig_updated = datetime(2026, 11, 30, 9, 0, 0)
    repo.conversations[(tenant_a, active_id)] = Conversation(
        id=active_id, tenant_id=tenant_a, user_id=owner_a, title="Scheduler Demo",
        created_at=orig_updated, updated_at=orig_updated,
    )
    u1 = Message(id=str(uuid4()), conversation_id=active_id, tenant_id=tenant_a, role="user", content="Schedule news briefing at 07:00 America/Detroit")
    a1 = Message(
        id=str(uuid4()), conversation_id=active_id, tenant_id=tenant_a, role="assistant",
        content="Daily task schedule saved.",
        metadata={
            "runtime_engine": "direct_capability",
            "response_source": "postgresql_automation_schedule",
            "structured_content": {
                "status": "scheduled",
                "automation_created": True,
                "automation_receipt": {
                    "task_id": "task-1", "cron_id": "cron-1",
                    "timezone_id": "America/Detroit", "agent": "default_native_agent",
                },
            },
        },
    )
    repo.messages.extend([u1, a1])

    read_resp = await get_conversation_recall(
        conversation_id=active_id, conversation_gateway=gateway,
        tenant_id=tenant_a, user_ctx={"user_id": owner_a},
    )
    assert read_resp.status_code == 200
    assert read_resp.headers.get("cache-control") == "private, no-store"
    assert repo.write_calls == []  # Resumption is strictly read-only!

    refresh_resp = await refresh_conversation_recall(
        conversation_id=active_id, conversation_gateway=gateway,
        tenant_id=tenant_a, user_ctx={"user_id": owner_a},
    )
    assert refresh_resp.status_code == 200
    saved_conv = repo.conversations[(tenant_a, active_id)]
    assert saved_conv.summary and "1 verified result" in saved_conv.summary
    assert saved_conv.updated_at == orig_updated

    # Stale CAS race returns 409
    repo.stale_summary_race = True
    with pytest.raises(HTTPException) as race_exc:
        await refresh_conversation_recall(
            conversation_id=active_id, conversation_gateway=gateway,
            tenant_id=tenant_a, user_ctx={"user_id": owner_a},
        )
    assert race_exc.value.status_code == 409
    repo.stale_summary_race = False

    # 3. Cross-tenant & cross-user denial -> 404
    for t_id, u_id in [(tenant_b, owner_a), (tenant_a, other_user)]:
        with pytest.raises(HTTPException) as denied_exc:
            await get_conversation_recall(
                conversation_id=active_id, conversation_gateway=gateway,
                tenant_id=t_id, user_ctx={"user_id": u_id},
            )
        assert denied_exc.value.status_code == 404

    # 4. Private-persona conversation -> 404 on recall & refresh, summary redacted on DTO
    priv_id = str(uuid4())
    priv_conv = Conversation(
        id=priv_id, tenant_id=tenant_a, user_id=owner_a, title="Private Persona",
        summary="Should never leak",
        metadata={"persona_scope_id": "persona-secret", RECALL_SUMMARY_SCHEMA_VERSION: {"preview": "leak"}},
    )
    repo.conversations[(tenant_a, priv_id)] = priv_conv
    for coro in (
        get_conversation_recall(conversation_id=priv_id, conversation_gateway=gateway, tenant_id=tenant_a, user_ctx={"user_id": owner_a}),
        refresh_conversation_recall(conversation_id=priv_id, conversation_gateway=gateway, tenant_id=tenant_a, user_ctx={"user_id": owner_a}),
    ):
        with pytest.raises(HTTPException) as priv_exc:
            await coro
        assert priv_exc.value.status_code == 404

    dto = _canonical_snapshot_to_response(ConversationSnapshot(conversation=priv_conv, messages=()))
    assert dto.summary is None
    assert RECALL_SUMMARY_SCHEMA_VERSION not in dto.metadata
