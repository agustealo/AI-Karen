"""Unit & API HTTP boundary tests for KSR-HYBRID search, degradation, and tenant safety."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from ai_karen_engine.api_routes.chat.conversation import (
    ConversationHybridSearchRequest,
    router,
)
from ai_karen_engine.auth import auth_middleware
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
    ConversationRuntimeGateway,
    get_conversation_runtime_gateway,
)
from ai_karen_engine.core.security.auth_config import auth_config
from ai_karen_engine.server.exception_handlers import setup_exception_handlers
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Conversation,
    ConversationHybridSearchHit,
    ConversationHybridSearchPage,
    ConversationHybridSearchQuery,
    ConversationRepository,
    Message,
    RepositoryResult,
)


class _HybridRepo(ConversationRepository):
    def __init__(self, *, has_vectors: bool = False) -> None:
        self.has_vectors = has_vectors
        self.queries: list[ConversationHybridSearchQuery] = []
        self.fail_search = False

    async def health_check(self):
        return RepositoryResult(success=True, data=True)

    async def create_conversation(self, conversation: Conversation):
        return RepositoryResult(success=True, data=conversation.id)

    async def get_conversation(self, conversation_id: str, tenant_id: str, *, db_session=None):
        return RepositoryResult(success=True, data=None)

    async def get_conversation_by_session(self, session_id: str, tenant_id: str, user_id: str):
        return RepositoryResult(success=True, data=None)

    async def list_conversations(self, query):
        return RepositoryResult(success=True, data=[])

    async def count_conversations(self, query):
        return RepositoryResult(success=True, data=0)

    async def update_conversation(self, conversation: Conversation):
        return RepositoryResult(success=True, data=True)

    async def delete_conversation(self, conversation_id: str, tenant_id: str, *, user_id: str):
        return RepositoryResult(success=True, data=True)

    async def add_message(self, message: Message):
        return RepositoryResult(success=True, data=message.id)

    async def get_messages(self, conversation_id: str, tenant_id: str, limit: int = 100, offset: int = 0, *, newest_first: bool = False, db_session=None):
        return RepositoryResult(success=True, data=[])

    async def update_message(self, message: Message):
        return RepositoryResult(success=True, data=True)

    async def delete_message(self, message_id: str, tenant_id: str):
        return RepositoryResult(success=True, data=True)

    async def has_owned_conversation_embeddings(self, tenant_id: str, user_id: str):
        return RepositoryResult(success=True, data=self.has_vectors)

    async def search_owned_hybrid(self, query: ConversationHybridSearchQuery):
        self.queries.append(query)
        if self.fail_search:
            return RepositoryResult(success=False, error="conversation_storage_unavailable")
        cid = str(uuid4())
        use_vec = query.include_semantic and query.query_embedding is not None
        return RepositoryResult(
            success=True,
            data=ConversationHybridSearchPage(
                hits=(
                    ConversationHybridSearchHit(
                        conversation_id=cid,
                        title="Stopwatch Chat Integration",
                        updated_at=datetime(2026, 11, 30, 23, 21, 0),
                        is_active=True,
                        match_kind="fts" if not use_vec else "semantic",
                        match_signals=("full_text", "semantic") if use_vec else ("full_text",),
                        relevance_score=2.5,
                        excerpt="Use our stopwatch feature inside our time query plugin",
                        message_id=str(uuid4()),
                    ),
                ),
                has_more=False,
                retrieval_mode="hybrid_lexical_fts_semantic" if use_vec else "lexical_and_fts",
                semantic_status="applied" if use_vec else "no_indexed_vectors",
            ),
        )


def _ctx(tenant: str, user: str) -> ChatExecutionContext:
    return ChatExecutionContext(
        tenant_id=tenant, user_id=user, request_id="r-hybrid", correlation_id="c-hybrid",
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"text": "  "},
        {"text": "a\x00b"},
        {"limit": 0},
        {"limit": 51},
        {"limit": True},
        {"include_archived": "yes"},
        {"sort": "invalid"},
        {"updated_after": datetime(2026, 12, 2), "updated_before": datetime(2026, 12, 1)},
        {"updated_after": datetime(2026, 12, 1, tzinfo=timezone.utc)},
        {"before_updated_at": datetime(2026, 12, 1), "before_conversation_id": None},
        {"before_updated_at": datetime(2026, 12, 1), "before_conversation_id": str(uuid4()), "before_score": None},
        {"before_score": 1.0},
        {"query_embedding": (0.1, 0.2)},
        {"query_embedding": tuple([float("nan")] * 768)},
    ],
)
def test_hybrid_query_validation_rejects_invalid_inputs(overrides) -> None:
    query = ConversationHybridSearchQuery(
        **{
            "tenant_id": str(uuid4()),
            "user_id": str(uuid4()),
            "text": "time plugin",
            **overrides,
        }
    )
    with pytest.raises(ValueError):
        query.validate()


@pytest.mark.asyncio
async def test_gateway_hybrid_search_degrades_honestly_without_dropping_lexical_fts() -> None:
    tenant, owner = str(uuid4()), str(uuid4())
    embed_calls = 0

    async def ok_embedder(text: str):
        nonlocal embed_calls
        embed_calls += 1
        return [0.1] * 768

    # 1. No indexed vectors -> skips embedder and reports no_indexed_vectors
    repo_no_vec = _HybridRepo(has_vectors=False)
    gw_no_vec = ConversationRuntimeGateway(repository=repo_no_vec)
    page1 = await gw_no_vec.search_owned_hybrid(
        _ctx(tenant, owner), text="time plugin", embedder=ok_embedder,
    )
    assert embed_calls == 0
    assert page1.semantic_status == "no_indexed_vectors"
    assert page1.retrieval_mode == "lexical_and_fts"
    assert len(page1.hits) == 1

    # 2. Has vectors, embedder fails -> degrades to semantic_status='unavailable', keeps lexical+FTS hits
    async def failing_embedder(_text: str):
        raise RuntimeError("encoder crashed")

    repo_vec = _HybridRepo(has_vectors=True)
    gw_vec = ConversationRuntimeGateway(repository=repo_vec)
    page2 = await gw_vec.search_owned_hybrid(
        _ctx(tenant, owner), text="time plugin", embedder=failing_embedder,
    )
    assert page2.semantic_status == "unavailable"
    assert page2.retrieval_mode == "lexical_and_fts"
    assert len(page2.hits) == 1
    assert repo_vec.queries[-1].query_embedding is None

    # 3. Has vectors + valid 768-dim embedding -> applied!
    page3 = await gw_vec.search_owned_hybrid(
        _ctx(tenant, owner),
        text="time plugin",
        updated_after=datetime(2026, 11, 1, tzinfo=timezone.utc),
        embedder=ok_embedder,
    )
    assert embed_calls == 1
    assert page3.semantic_status == "applied"
    assert page3.retrieval_mode == "hybrid_lexical_fts_semantic"
    assert repo_vec.queries[-1].updated_after == datetime(2026, 11, 1)


@pytest.mark.asyncio
async def test_hybrid_search_http_boundary_security_and_validation(monkeypatch, caplog) -> None:
    tenant, owner, cid, mid = [str(uuid4()) for _ in range(4)]
    private_needle = "PRIVATE_HYBRID_BODY_SENTINEL"
    principal = {"tenant_id": tenant, "user_id": owner}
    fail_gw = False
    recorded_calls = []

    async def authenticated_user(_request):
        return dict(principal)

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
    monkeypatch.setattr(auth_middleware, "get_current_user", authenticated_user)

    class Gateway:
        async def search_owned_hybrid(self, context, **kwargs):
            recorded_calls.append((context.tenant_id, context.user_id, kwargs))
            if fail_gw:
                raise RuntimeError(private_needle)
            return ConversationHybridSearchPage(
                hits=(
                    ConversationHybridSearchHit(
                        conversation_id=cid,
                        title="Stopwatch Chat Integration",
                        updated_at=datetime(2026, 11, 30, 23, 0, 0),
                        is_active=True,
                        match_kind="fts",
                        match_signals=("full_text",),
                        relevance_score=1.75,
                        excerpt="Stopwatch integration inside time plugin",
                        message_id=mid,
                    ),
                ),
                has_more=False,
                retrieval_mode="lexical_and_fts",
                semantic_status="no_indexed_vectors",
            )

    for extra in ({"tenant_id": tenant}, {"user_id": owner}, {"persona_scope_id": "priv"}):
        with pytest.raises(ValidationError):
            ConversationHybridSearchRequest(text="time plugin", **extra)

    app = FastAPI()
    setup_exception_handlers(app)
    app.include_router(router, prefix="/api/conversations")
    app.dependency_overrides[get_conversation_runtime_gateway] = lambda: Gateway()
    endpoint = "/api/conversations/search/hybrid"

    with caplog.at_level(logging.WARNING):
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            ok = await client.post(
                endpoint,
                json={"text": "time plugin", "limit": 10, "include_archived": True, "sort": "relevance"},
                headers={"X-Tenant-ID": str(uuid4()), "X-User-ID": str(uuid4())},
            )
            assert ok.status_code == 200
            assert ok.headers["cache-control"] == "no-store"
            body = ok.json()
            assert body["retrieval_mode"] == "lexical_and_fts"
            assert body["semantic_status"] == "no_indexed_vectors"
            assert body["hits"][0]["match_signals"] == ["full_text"]
            assert body["hits"][0]["relevance_score"] == 1.75
            assert recorded_calls[0][:2] == (tenant, owner)

            for bad_body in (
                {"text": private_needle, "tenant_id": "x"},
                {"text": private_needle, "persona_scope_id": "x"},
                {"text": private_needle, "limit": True},
                {"text": private_needle, "sort": "magic"},
            ):
                bad = await client.post(endpoint, json=bad_body)
                assert bad.status_code == 422

            principal.clear()
            principal.update({"tenant_id": tenant})
            unauth = await client.post(endpoint, json={"text": private_needle})
            assert unauth.status_code == 401

            principal.update({"tenant_id": tenant, "user_id": owner})
            fail_gw = True
            err = await client.post(endpoint, json={"text": private_needle})
            assert err.status_code == 503
            assert err.json()["detail"] == "Conversation search unavailable"

    assert private_needle not in caplog.text
