"""Tests for KSR-ORGANIZATION collections, non-authoritative suggestions, and related recall."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ai_karen_engine.api_routes.chat.conversation import router
from ai_karen_engine.auth import auth_middleware
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_organization import (
    OrganizationCandidate,
    build_suggested_conversation_groups,
    find_related_conversations,
    normalize_collection_description,
    normalize_collection_name,
)
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
    get_conversation_runtime_gateway,
)
from ai_karen_engine.core.security.auth_config import auth_config
from ai_karen_engine.server.exception_handlers import setup_exception_handlers
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Conversation,
    ConversationCollection,
    ConversationOrganizationCandidate,
    ConversationRepository,
    Message,
    RepositoryResult,
)


def _utc(minutes_ago: int = 0) -> datetime:
    return (datetime(2026, 12, 1, 18, 0, 0) - timedelta(minutes=minutes_ago))


def _ctx(tenant: str, user: str, cid: str | None = None) -> ChatExecutionContext:
    return ChatExecutionContext(
        tenant_id=tenant,
        user_id=user,
        conversation_id=cid,
        request_id="r-org",
        correlation_id="c-org",
    )


class _InMemoryOrgRepo(ConversationRepository):
    def __init__(self) -> None:
        self.conversations: dict[str, Conversation] = {}
        self.messages: dict[str, list[Message]] = {}
        self.collections: dict[str, ConversationCollection] = {}
        self.fail_collections = False
        self.list_queries = []

    async def health_check(self):
        return RepositoryResult(success=True, data=True)

    async def create_conversation(self, conversation: Conversation):
        self.conversations[conversation.id] = conversation
        return RepositoryResult(success=True, data=conversation.id)

    async def get_conversation(self, conversation_id: str, tenant_id: str, *, db_session=None):
        conv = self.conversations.get(conversation_id)
        if conv and conv.tenant_id == tenant_id:
            return RepositoryResult(success=True, data=conv)
        return RepositoryResult(success=True, data=None)

    async def get_conversation_by_session(self, session_id: str, tenant_id: str, user_id: str):
        return RepositoryResult(success=True, data=None)

    async def list_conversations(self, query):
        self.list_queries.append(query)
        rows = [
            c
            for c in self.conversations.values()
            if c.tenant_id == query.tenant_id and (not query.user_id or c.user_id == query.user_id)
        ]
        if query.is_active is not None:
            rows = [c for c in rows if c.is_active is query.is_active]
        if query.collection_id is not None:
            col = self.collections.get(query.collection_id)
            if not col or col.tenant_id != query.tenant_id or col.user_id != query.user_id:
                rows = []
            else:
                member_set = set(col.conversation_ids)
                rows = [
                    c
                    for c in rows
                    if c.id in member_set and (c.metadata or {}).get("persona_scope_id") is None
                ]
        return RepositoryResult(success=True, data=rows)

    async def count_conversations(self, query):
        res = await self.list_conversations(query)
        return RepositoryResult(success=True, data=len(res.data or []))

    async def update_conversation(self, conversation: Conversation):
        self.conversations[conversation.id] = conversation
        return RepositoryResult(success=True, data=True)

    async def delete_conversation(self, conversation_id: str, tenant_id: str, *, user_id: str):
        conv = self.conversations.get(conversation_id)
        if not conv or conv.tenant_id != tenant_id or conv.user_id != user_id:
            return RepositoryResult(success=True, data=False)
        self.conversations.pop(conversation_id, None)
        self.messages.pop(conversation_id, None)
        for col_id, col in list(self.collections.items()):
            if conversation_id in col.conversation_ids:
                next_ids = tuple(cid for cid in col.conversation_ids if cid != conversation_id)
                self.collections[col_id] = ConversationCollection(
                    collection_id=col.collection_id,
                    tenant_id=col.tenant_id,
                    user_id=col.user_id,
                    name=col.name,
                    description=col.description,
                    created_at=col.created_at,
                    updated_at=col.updated_at,
                    conversation_ids=next_ids,
                    conversation_count=len(next_ids),
                )
        return RepositoryResult(success=True, data=True)

    async def add_message(self, message: Message):
        self.messages.setdefault(message.conversation_id, []).append(message)
        return RepositoryResult(success=True, data=message.id)

    async def get_messages(self, conversation_id: str, tenant_id: str, limit: int = 100, offset: int = 0, *, newest_first: bool = False, db_session=None):
        msgs = list(self.messages.get(conversation_id, []))
        if newest_first:
            msgs = list(reversed(msgs))
        return RepositoryResult(success=True, data=msgs[offset : offset + limit])

    async def update_message(self, message: Message):
        return RepositoryResult(success=True, data=True)

    async def delete_message(self, message_id: str, tenant_id: str):
        return RepositoryResult(success=True, data=True)

    async def list_collections(self, tenant_id: str, user_id: str, *, include_archived_members: bool = True):
        if self.fail_collections:
            return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
        cols = []
        for col in self.collections.values():
            if col.tenant_id != tenant_id or col.user_id != user_id:
                continue
            valid_ids = tuple(
                cid
                for cid in col.conversation_ids
                if (c := self.conversations.get(cid)) is not None
                and c.tenant_id == tenant_id
                and c.user_id == user_id
                and (c.metadata or {}).get("persona_scope_id") is None
                and (include_archived_members or c.is_active)
            )
            cols.append(
                ConversationCollection(
                    collection_id=col.collection_id,
                    tenant_id=col.tenant_id,
                    user_id=col.user_id,
                    name=col.name,
                    description=col.description,
                    created_at=col.created_at,
                    updated_at=col.updated_at,
                    conversation_ids=valid_ids,
                    conversation_count=len(valid_ids),
                )
            )
        return RepositoryResult(success=True, data=tuple(cols))

    async def create_collection(self, *, tenant_id: str, user_id: str, name: str, description=None, conversation_ids=()):
        if self.fail_collections:
            return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
        clean_name = normalize_collection_name(name)
        for existing in self.collections.values():
            if existing.tenant_id == tenant_id and existing.user_id == user_id and existing.name.casefold() == clean_name.casefold():
                return RepositoryResult(success=False, error="collection_name_conflict")
        for cid in conversation_ids:
            conv = self.conversations.get(cid)
            if conv is None or conv.tenant_id != tenant_id or conv.user_id != user_id:
                return RepositoryResult(success=False, error="conversation_not_found")
            if (conv.metadata or {}).get("persona_scope_id") is not None:
                return RepositoryResult(success=False, error="private_persona_collection_denied")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        col = ConversationCollection(
            collection_id=str(uuid4()),
            tenant_id=tenant_id,
            user_id=user_id,
            name=clean_name,
            description=normalize_collection_description(description),
            created_at=now,
            updated_at=now,
            conversation_ids=tuple(dict.fromkeys(conversation_ids)),
            conversation_count=len(tuple(dict.fromkeys(conversation_ids))),
        )
        self.collections[col.collection_id] = col
        return RepositoryResult(success=True, data=col)

    async def rename_collection(self, collection_id: str, *, tenant_id: str, user_id: str, name: str, description=None, update_description: bool = False):
        if self.fail_collections:
            return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
        col = self.collections.get(collection_id)
        if not col or col.tenant_id != tenant_id or col.user_id != user_id:
            return RepositoryResult(success=True, data=None)
        clean_name = normalize_collection_name(name)
        for other in self.collections.values():
            if other.collection_id != collection_id and other.tenant_id == tenant_id and other.user_id == user_id and other.name.casefold() == clean_name.casefold():
                return RepositoryResult(success=False, error="collection_name_conflict")
        updated = ConversationCollection(
            collection_id=col.collection_id,
            tenant_id=col.tenant_id,
            user_id=col.user_id,
            name=clean_name,
            description=normalize_collection_description(description) if update_description else col.description,
            created_at=col.created_at,
            updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            conversation_ids=col.conversation_ids,
            conversation_count=len(col.conversation_ids),
        )
        self.collections[collection_id] = updated
        return RepositoryResult(success=True, data=updated)

    async def delete_collection(self, collection_id: str, *, tenant_id: str, user_id: str):
        if self.fail_collections:
            return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
        col = self.collections.get(collection_id)
        if not col or col.tenant_id != tenant_id or col.user_id != user_id:
            return RepositoryResult(success=True, data=False)
        del self.collections[collection_id]
        return RepositoryResult(success=True, data=True)

    async def add_collection_member(self, collection_id: str, conversation_id: str, *, tenant_id: str, user_id: str):
        if self.fail_collections:
            return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
        col = self.collections.get(collection_id)
        if not col or col.tenant_id != tenant_id or col.user_id != user_id:
            return RepositoryResult(success=False, error="collection_not_found")
        conv = self.conversations.get(conversation_id)
        if not conv or conv.tenant_id != tenant_id or conv.user_id != user_id:
            return RepositoryResult(success=False, error="conversation_not_found")
        if (conv.metadata or {}).get("persona_scope_id") is not None:
            return RepositoryResult(success=False, error="private_persona_collection_denied")
        if conversation_id not in col.conversation_ids:
            next_ids = (conversation_id,) + col.conversation_ids
            self.collections[collection_id] = ConversationCollection(
                collection_id=col.collection_id,
                tenant_id=col.tenant_id,
                user_id=col.user_id,
                name=col.name,
                description=col.description,
                created_at=col.created_at,
                updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
                conversation_ids=next_ids,
                conversation_count=len(next_ids),
            )
        return RepositoryResult(success=True, data=True)

    async def remove_collection_member(self, collection_id: str, conversation_id: str, *, tenant_id: str, user_id: str):
        if self.fail_collections:
            return RepositoryResult(success=False, error="conversation_collections_storage_unavailable")
        col = self.collections.get(collection_id)
        if not col or col.tenant_id != tenant_id or col.user_id != user_id:
            return RepositoryResult(success=False, error="collection_not_found")
        if conversation_id not in col.conversation_ids:
            return RepositoryResult(success=True, data=False)
        next_ids = tuple(cid for cid in col.conversation_ids if cid != conversation_id)
        self.collections[collection_id] = ConversationCollection(
            collection_id=col.collection_id,
            tenant_id=col.tenant_id,
            user_id=col.user_id,
            name=col.name,
            description=col.description,
            created_at=col.created_at,
            updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            conversation_ids=next_ids,
            conversation_count=len(next_ids),
        )
        return RepositoryResult(success=True, data=True)

    async def list_organization_candidates(self, tenant_id: str, user_id: str, *, include_archived: bool = False, limit: int = 120):
        rows = []
        for conv in self.conversations.values():
            if conv.tenant_id != tenant_id or conv.user_id != user_id:
                continue
            if (conv.metadata or {}).get("persona_scope_id") is not None:
                continue
            if not include_archived and not conv.is_active:
                continue
            samples = tuple(
                m.content
                for m in self.messages.get(conv.id, [])
                if m.role == "user" and m.content.strip()
            )[:2]
            rows.append(
                ConversationOrganizationCandidate(
                    conversation_id=conv.id,
                    title=conv.title or "",
                    summary=conv.summary,
                    tags=tuple(conv.tags or ()),
                    is_active=bool(conv.is_active),
                    updated_at=conv.updated_at,
                    sample_user_texts=samples,
                )
            )
        rows.sort(key=lambda r: (r.updated_at, r.conversation_id), reverse=True)
        return RepositoryResult(success=True, data=tuple(rows[:limit]))


def test_incident_clustering_evaluates_stopwatch_python_multilingual_planning_without_merging() -> None:
    c_sw1 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000001",
        title="Use our stopwatch feature inside our time query plugin",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(1),
    )
    c_sw2 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000002",
        title="Stopwatch integration testing",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(2),
    )
    c_py1 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000003",
        title="Python programming language official documentation and history",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(3),
    )
    c_py2 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000004",
        title="Python programming language official documentation and history",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(4),
    )
    c_ml1 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000005",
        title="Wa a gwaan?",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(5),
    )
    c_ml2 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000006",
        title="Sak pase?",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(6),
    )
    c_ml_plan = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000007",
        title="Oye, qué pasa? Can you help me plan my afternoon?",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(7),
    )
    c_plan = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000008",
        title="Morning briefing schedule",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(8),
        sample_user_texts=("Help me plan my morning routine",),
    )
    c_blank1 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000009",
        title="New Conversation",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(9),
    )
    c_blank2 = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000010",
        title="New Conversation",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(10),
    )

    groups = build_suggested_conversation_groups(
        [c_sw1, c_sw2, c_py1, c_py2, c_ml1, c_ml2, c_ml_plan, c_plan, c_blank1, c_blank2]
    )
    by_key = {g.suggestion_key: g for g in groups}

    assert set(by_key.keys()) >= {
        "topic:stopwatch-time-plugin",
        "topic:python-documentation",
        "language:multilingual-dialogue",
        "planning:personal-planning",
    }
    for group in groups:
        assert group.authority == "suggested"
        assert group.persisted is False

    # Duplicate titles remain distinct unmerged conversations
    py_ids = [m.conversation_id for m in by_key["topic:python-documentation"].members]
    assert py_ids == [c_py1.conversation_id, c_py2.conversation_id]

    # Single bilingual planning thread participates in both groups without altering identity
    ml_ids = {m.conversation_id for m in by_key["language:multilingual-dialogue"].members}
    plan_ids = {m.conversation_id for m in by_key["planning:personal-planning"].members}
    assert ml_ids == {c_ml1.conversation_id, c_ml2.conversation_id, c_ml_plan.conversation_id}
    assert plan_ids == {c_ml_plan.conversation_id, c_plan.conversation_id}

    # Blank boilerplate shells never form a group
    all_member_ids = {m.conversation_id for g in groups for m in g.members}
    assert c_blank1.conversation_id not in all_member_ids
    assert c_blank2.conversation_id not in all_member_ids


def test_find_related_conversations_separates_saved_collections_from_suggestions() -> None:
    target = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000001",
        title="Stopwatch integration",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(1),
    )
    saved_mate = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000002",
        title="Release checklist notes",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(3),
    )
    suggested_mate = OrganizationCandidate(
        conversation_id="00000000-0000-4000-8000-000000000003",
        title="Time query plugin stopwatch setup",
        summary=None,
        tags=(),
        is_active=True,
        updated_at=_utc(2),
    )

    related = find_related_conversations(
        target,
        [target, saved_mate, suggested_mate],
        saved_collections_by_conversation={
            target.conversation_id: ("Work Launch",),
            saved_mate.conversation_id: ("Work Launch",),
        },
        limit=5,
    )
    assert len(related) == 2
    assert related[0].conversation_id == saved_mate.conversation_id
    assert related[0].authority == "saved_collection"
    assert related[0].persisted is True
    assert related[0].collection_names == ("Work Launch",)
    assert related[1].conversation_id == suggested_mate.conversation_id
    assert related[1].authority == "suggested"
    assert related[1].persisted is False


@pytest.mark.asyncio
async def test_collections_and_organization_http_routes_security_and_isolation(monkeypatch) -> None:
    tenant_a, user_a = str(uuid4()), str(uuid4())
    tenant_b, user_b = str(uuid4()), str(uuid4())
    principal = {"tenant_id": tenant_a, "user_id": user_a}

    async def authenticated_user(_request):
        return dict(principal)

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
    monkeypatch.setattr(auth_middleware, "get_current_user", authenticated_user)

    repo = _InMemoryOrgRepo()
    c1, c2, c_priv, c_other = [str(uuid4()) for _ in range(4)]
    await repo.create_conversation(Conversation(id=c1, tenant_id=tenant_a, user_id=user_a, title="Stopwatch time plugin"))
    await repo.create_conversation(Conversation(id=c2, tenant_id=tenant_a, user_id=user_a, title="Stopwatch mobile plugin"))
    await repo.create_conversation(
        Conversation(id=c_priv, tenant_id=tenant_a, user_id=user_a, title="Secret persona diary", metadata={"persona_scope_id": "persona-1"})
    )
    await repo.create_conversation(Conversation(id=c_other, tenant_id=tenant_b, user_id=user_b, title="Other tenant stopwatch"))
    await repo.add_message(Message(id=str(uuid4()), conversation_id=c1, tenant_id=tenant_a, role="user", content="Integrate our stopwatch feature."))
    await repo.add_message(Message(id=str(uuid4()), conversation_id=c2, tenant_id=tenant_a, role="user", content="Debug stopwatch timer plugin."))

    gateway = ConversationRuntimeGateway(repository=repo)
    app = FastAPI()
    setup_exception_handlers(app)
    app.include_router(router, prefix="/api/conversations")
    app.dependency_overrides[get_conversation_runtime_gateway] = lambda: gateway

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        # 1. Suggested groups (non-authoritative, private/foreign excluded)
        sug_res = await client.get("/api/conversations/organization/suggestions")
        assert sug_res.status_code == 200
        assert sug_res.headers["cache-control"] == "private, no-store"
        groups = sug_res.json()["groups"]
        assert len(groups) == 1
        assert groups[0]["authority"] == "suggested"
        assert groups[0]["persisted"] is False
        assert {m["conversation_id"] for m in groups[0]["members"]} == {c1, c2}

        # 2. Suggestions did not persist any collection
        list_empty = await client.get("/api/conversations/collections")
        assert list_empty.status_code == 200
        assert list_empty.json()["collections"] == []

        # 3. Private-persona conversation and foreign conversation denied on create & membership
        deny_priv = await client.post(
            "/api/conversations/collections",
            json={"name": "Blocked Private", "conversation_ids": [c_priv]},
        )
        assert deny_priv.status_code == 404

        deny_other = await client.post(
            "/api/conversations/collections",
            json={"name": "Blocked Foreign", "conversation_ids": [c_other]},
        )
        assert deny_other.status_code == 404

        # 4. Create -> 201, duplicate name -> 409, rename -> 200, filter list -> 200
        created = await client.post(
            "/api/conversations/collections",
            json={"name": "Stopwatch Work", "description": "Active plugin work", "conversation_ids": [c1]},
        )
        assert created.status_code == 201
        assert created.headers["cache-control"] == "private, no-store"
        col_id = created.json()["collection_id"]
        assert created.json()["conversation_ids"] == [c1]

        dup = await client.post("/api/conversations/collections", json={"name": "  stopwatch   work  "})
        assert dup.status_code == 409

        renamed = await client.patch(f"/api/conversations/collections/{col_id}", json={"name": "Stopwatch Plugin"})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Stopwatch Plugin"

        added = await client.put(f"/api/conversations/collections/{col_id}/members/{c2}")
        assert added.status_code == 200

        filtered = await client.get(f"/api/conversations?collection_id={col_id}&active_only=false")
        assert filtered.status_code == 200
        assert {item["id"] for item in filtered.json()["conversations"]} == {c1, c2}

        # 5. Recall & /related include saved collection match cleanly
        recall = await client.get(f"/api/conversations/{c1}/recall")
        assert recall.status_code == 200
        assert recall.json()["related_conversations"][0]["conversation_id"] == c2
        assert recall.json()["related_conversations"][0]["authority"] == "saved_collection"
        assert recall.json()["related_conversations"][0]["persisted"] is True

        rel = await client.get(f"/api/conversations/{c1}/related")
        assert rel.status_code == 200
        assert rel.headers["cache-control"] == "private, no-store"
        assert rel.json()["related"][0]["collection_names"] == ["Stopwatch Plugin"]

        # 6. Cross-tenant access to owner's collection returns 404
        principal.update({"tenant_id": tenant_b, "user_id": user_b})
        other_list = await client.get("/api/conversations/collections")
        assert other_list.status_code == 200
        assert other_list.json()["collections"] == []
        other_del = await client.delete(f"/api/conversations/collections/{col_id}")
        assert other_del.status_code == 404

        # 7. Deleting collection removes membership only, preserving canonical conversations
        principal.update({"tenant_id": tenant_a, "user_id": user_a})
        rem = await client.delete(f"/api/conversations/collections/{col_id}/members/{c2}")
        assert rem.status_code == 200
        del_col = await client.delete(f"/api/conversations/collections/{col_id}")
        assert del_col.status_code == 200
        assert c1 in repo.conversations and c2 in repo.conversations

        # 8. Storage failure returns 503 (fail closed)
        repo.fail_collections = True
        unavailable = await client.get("/api/conversations/collections")
        assert unavailable.status_code == 503
