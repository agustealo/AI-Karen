"""Canonical conversation API exposes already-persisted structured response data."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from ai_karen_engine.api_routes.chat.conversation import (
    _canonical_message_to_response,
)


def message_with_metadata(metadata: dict):
    return SimpleNamespace(
        id=uuid4(),
        role="assistant",
        content="Detroit is 60.3°F.",
        created_at=datetime(2026, 10, 21, tzinfo=timezone.utc),
        metadata=metadata,
    )


def test_structured_content_is_projected_from_durable_metadata():
    structured = {
        "location": "Detroit, Michigan, US",
        "temperature_f": 60.3,
        "wind_speed_mph": 0.3,
    }
    response = _canonical_message_to_response(
        message_with_metadata({"structured_content": structured})
    )
    assert response.structured_content == structured
    assert response.model_dump()["structured_content"] == structured


def test_absent_or_malformed_structured_content_is_not_fabricated():
    for metadata in ({}, {"structured_content": "untrusted"}, {"structured_content": []}):
        response = _canonical_message_to_response(message_with_metadata(metadata))
        assert response.structured_content is None


import pytest
from fastapi import HTTPException
from ai_karen_engine.api_routes.chat.conversation import get_conversation
from ai_karen_engine.core.runtime.conversation_runtime_gateway import ConversationSnapshot


class _ScopedGateway:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    async def get_owned_snapshot(self, context, *, message_limit=100, message_offset=0):
        if str(context.user_id) != "owner" or str(context.tenant_id) != "tenant-a":
            raise PermissionError("conversation_user_mismatch")
        assert isinstance(message_limit, int) and 0 < message_limit <= 501
        assert message_offset == 0
        return self.snapshot


@pytest.mark.asyncio
async def test_authorized_conversation_api_exposes_persisted_presentation():
    conversation_id = str(uuid4())
    envelope = {
        "schema_version": 1,
        "presentation_id": "weather-result",
        "component_type": "weather.observation",
        "evidence_ref": "request-1:weather-tool",
        "data": {"location": "Detroit", "temperature_f": 60.3},
    }
    stored = message_with_metadata({
        "structured_content": {"presentation": envelope},
        "actual_provider": "ollama",
        "actual_model": "verified-local-model",
        "runtime_engine": "ollama",
        "response_source": "grounded_observation_model",
        "degraded_mode": False,
    })
    now = datetime(2026, 10, 21, tzinfo=timezone.utc)
    conversation = SimpleNamespace(
        id=conversation_id, user_id="owner", tenant_id="tenant-a",
        session_id="session-1", title="Weather", metadata={},
        summary=None, tags=[],
        is_active=True, created_at=now, updated_at=now,
    )
    # Model optional fields are filled by the canonical snapshot serializer.
    gateway = _ScopedGateway(ConversationSnapshot(
        conversation=conversation, messages=(stored,),
    ))
    result = await get_conversation(
        conversation_id, message_limit=100, message_offset=0, conversation_gateway=gateway,
        tenant_id="tenant-a", user_ctx={"user_id": "owner"},
    )
    assert result.messages[0].structured_content == {"presentation": envelope}
    restored = result.messages[0]
    assert restored.content == "Detroit is 60.3°F."
    assert restored.metadata["actual_provider"] == "ollama"
    assert restored.metadata["actual_model"] == "verified-local-model"
    assert restored.metadata["runtime_engine"] == "ollama"
    assert restored.metadata["response_source"] == "grounded_observation_model"
    assert restored.metadata["degraded_mode"] is False

    with pytest.raises(HTTPException) as exc:
        await get_conversation(
            conversation_id, message_limit=100, message_offset=0, conversation_gateway=gateway,
            tenant_id="tenant-b", user_ctx={"user_id": "attacker"},
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_authorized_replay_preserves_search_citations_and_synthesis_receipt():
    conversation_id = str(uuid4())
    citation = {"url": "https://example.org/research", "title": "Verified source"}
    stored = message_with_metadata({
        "answer_composition_status": "grounded_model",
        "actual_provider": "local",
        "actual_model": "selected-model",
        "response_source": "grounded_search_model",
        "citations": [citation],
        "sources": [{"url": citation["url"], "evidence_level": "fetched_page"}],
    })
    now = datetime(2026, 10, 25, tzinfo=timezone.utc)
    conversation = SimpleNamespace(
        id=conversation_id, user_id="owner", tenant_id="tenant-a",
        session_id="session-1", title="Research", metadata={},
        summary=None, tags=[], is_active=True,
        created_at=now, updated_at=now,
    )
    gateway = _ScopedGateway(ConversationSnapshot(
        conversation=conversation, messages=(stored,),
    ))
    restored = await get_conversation(
        conversation_id, message_limit=100, message_offset=0, conversation_gateway=gateway,
        tenant_id="tenant-a", user_ctx={"user_id": "owner"},
    )
    metadata = restored.messages[0].metadata
    assert metadata["answer_composition_status"] == "grounded_model"
    assert metadata["actual_provider"] == "local"
    assert metadata["actual_model"] == "selected-model"
    assert metadata["response_source"] == "grounded_search_model"
    assert metadata["citations"] == [citation]
    assert metadata["sources"][0]["url"] == citation["url"]

    with pytest.raises(HTTPException) as denied:
        await get_conversation(
            conversation_id, message_limit=100, message_offset=0, conversation_gateway=gateway,
            tenant_id="tenant-a", user_ctx={"user_id": "other"},
        )
    assert denied.value.status_code == 404


def test_client_evidence_label_uses_persisted_status_only():
    from pathlib import Path
    component = (
        Path(__file__).resolve().parents[3]
        / "src/ui_launchers/Karen-AI-Theme/src/components/chat/MessageBubble.tsx"
    ).read_text(encoding="utf-8")
    assert "message.metadata?.answer_composition_status" in component
    assert "chat-evidence-status" in component
    assert "Verified grounded answer" in component
    assert "Retrieved evidence only" in component
    assert "Live capability unavailable" in component


def _revoked_artifact():
    return {
        "schema_version": 1, "presentation_id": "legacy-source",
        "component_type": "code.artifact", "evidence_ref": "run:code",
        "data": {"filename": "legacy.py", "language": "python",
                 "code": "REVOKED_SOURCE_SENTINEL = 928341"},
    }


def test_legacy_conversation_readback_withholds_revoked_code_in_all_metadata_fields():
    from ai_karen_engine.core.runtime.presentation_contract import (
        redact_revocable_code_metadata,
    )
    artifact = _revoked_artifact()
    metadata = {
        "structured_content": {"presentation": artifact},
        "verified_presentations_v1": [artifact],
        "function_response": {"result": artifact},
        "edit_history": [{"old": artifact}],
        "actual_provider": "local",
        "actual_model": "model-a",
        "degraded_mode": False,
    }
    response = _canonical_message_to_response(message_with_metadata(metadata))
    assert "REVOKED_SOURCE_SENTINEL" not in response.model_dump_json()
    assert response.structured_content is None
    assert response.function_response is None
    assert response.edit_history == []
    assert response.metadata == {
        "actual_provider": "local", "actual_model": "model-a",
        "degraded_mode": False,
    }
    assert "REVOKED_SOURCE_SENTINEL" in repr(metadata)  # Original stored bytes intact.
    assert redact_revocable_code_metadata(artifact) == {}


@pytest.mark.asyncio
async def test_owned_conversation_response_fences_legacy_code_but_keeps_safe_provenance():
    from ai_karen_engine.api_routes.chat.conversation import (
        _canonical_snapshot_to_response,
    )
    artifact = _revoked_artifact()
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    conversation = SimpleNamespace(
        id=str(uuid4()), user_id="owner", tenant_id="tenant-a",
        session_id="s", title="Saved", summary=None, tags=[],
        metadata={"historic": artifact, "priority": "normal"},
        is_active=True, created_at=now, updated_at=now,
    )
    message = message_with_metadata({
        "structured_content": {"presentation": artifact},
        "verified_presentations_v1": [artifact],
        "actual_provider": "local",
    })
    snapshot = ConversationSnapshot(conversation=conversation, messages=(message,))
    projected = _canonical_snapshot_to_response(snapshot)
    assert "REVOKED_SOURCE_SENTINEL" not in projected.model_dump_json()
    assert projected.metadata == {"priority": "normal"}
    assert projected.messages[0].metadata == {"actual_provider": "local"}
    result = await get_conversation(
        str(conversation.id), message_limit=100, message_offset=0,
        conversation_gateway=_ScopedGateway(snapshot),
        tenant_id="tenant-a", user_ctx={"user_id": "owner"},
    )
    assert "REVOKED_SOURCE_SENTINEL" not in result.model_dump_json()



def test_legacy_message_dto_withholds_private_completed_receipts():
    metadata = {
        "verified_attachment_receipt_v1": {"references": [{"source_id": "PRIVATE_REFERENCE_SENTINEL"}]},
        "verified_citation_receipt_v1": {"request_id": "PRIVATE_CITATION_SENTINEL"},
        "actual_provider": "local",
    }
    response = _canonical_message_to_response(message_with_metadata(metadata))
    assert response.metadata == {"actual_provider": "local"}
    assert "PRIVATE_REFERENCE_SENTINEL" not in response.model_dump_json()
    assert "PRIVATE_CITATION_SENTINEL" not in response.model_dump_json()
    assert len(metadata) == 3


@pytest.mark.asyncio
async def test_search_route_binds_principal_and_returns_only_plain_result_fields():
    import json
    from ai_karen_engine.api_routes.chat.conversation import (
        ConversationTextSearchRequest, search_conversations,
    )
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        ConversationTextSearchHit, ConversationTextSearchPage,
    )

    cid, mid, tenant, owner = [str(uuid4()) for _ in range(4)]

    class Gateway:
        async def search_owned_text(self, context, **kwargs):
            assert (context.tenant_id, context.user_id) == (tenant, owner)
            assert context.conversation_id is None
            assert kwargs == {
                "text": "Wa a gwaan?", "limit": 2,
                "before_updated_at": None, "before_conversation_id": None,
            }
            return ConversationTextSearchPage(
                hits=(ConversationTextSearchHit(
                    conversation_id=cid, title="Language",
                    updated_at=datetime(2026, 11, 28), match_kind="message",
                    excerpt="Wa a gwaan?", message_id=mid,
                ),), has_more=False,
            )

    response = await search_conversations(
        ConversationTextSearchRequest(text="Wa a gwaan?", limit=2),
        conversation_gateway=Gateway(), tenant_id=tenant, user_ctx={"user_id": owner},
    )
    assert response.headers["cache-control"] == "no-store"
    body = json.loads(response.body)
    assert body == {"hits": [{
        "conversation_id": cid, "title": "Language",
        "updated_at": "2026-11-28T00:00:00", "match_kind": "message",
        "excerpt": "Wa a gwaan?", "message_id": mid,
    }], "has_more": False}


@pytest.mark.asyncio
async def test_search_route_rejects_forged_scope_and_sanitizes_failure():
    from pydantic import ValidationError
    from ai_karen_engine.api_routes.chat.conversation import (
        ConversationTextSearchRequest, search_conversations,
    )

    for extra in ({"user_id": "foreign"}, {"tenant_id": "foreign"}, {"persona_scope_id": "private"}):
        with pytest.raises(ValidationError):
            ConversationTextSearchRequest(text="needle", **extra)

    class Gateway:
        async def search_owned_text(self, context, **kwargs):
            raise RuntimeError("private query or SQL parameters")

    request = ConversationTextSearchRequest(text="needle")
    with pytest.raises(HTTPException) as missing:
        await search_conversations(
            request, conversation_gateway=Gateway(), tenant_id="tenant", user_ctx={},
        )
    assert missing.value.status_code == 401
    with pytest.raises(HTTPException) as failure:
        await search_conversations(
            request, conversation_gateway=Gateway(), tenant_id="tenant",
            user_ctx={"user_id": "owner"},
        )
    assert failure.value.status_code == 503
    assert failure.value.detail == "Conversation search unavailable"



@pytest.mark.asyncio
async def test_search_http_boundary_uses_authenticated_identity_and_redacts_invalid_body(monkeypatch, caplog):
    import logging

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from ai_karen_engine.api_routes.chat.conversation import router
    from ai_karen_engine.auth import auth_middleware
    from ai_karen_engine.core.runtime.conversation_runtime_gateway import get_conversation_runtime_gateway
    from ai_karen_engine.core.security.auth_config import auth_config
    from ai_karen_engine.server.exception_handlers import setup_exception_handlers
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        ConversationTextSearchHit, ConversationTextSearchPage,
    )

    tenant, owner, cid, mid = [str(uuid4()) for _ in range(4)]
    private = "PRIVATE_SEARCH_BODY_SENTINEL"
    principal = {"tenant_id": tenant, "user_id": owner}
    calls = []
    fail = False

    async def authenticated_user(request):
        # Boundary fixture only. The real dependency resolution remains
        # installed; this does not attest token/session validation.
        return dict(principal)

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
    monkeypatch.setattr(auth_middleware, "get_current_user", authenticated_user)

    class Gateway:
        async def search_owned_text(self, context, **kwargs):
            calls.append((context.tenant_id, context.user_id, kwargs))
            if fail:
                raise RuntimeError(private)
            return ConversationTextSearchPage(
                hits=(ConversationTextSearchHit(
                    conversation_id=cid, title="Language", updated_at=datetime(2026, 11, 28),
                    match_kind="message", excerpt="Wa a gwaan?", message_id=mid,
                ),), has_more=False,
            )

    app = FastAPI()
    setup_exception_handlers(app)
    app.include_router(router, prefix="/api/conversations")
    app.dependency_overrides[get_conversation_runtime_gateway] = lambda: Gateway()
    endpoint = "/api/conversations/search"
    with caplog.at_level(logging.WARNING):
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            good = await client.post(endpoint, json={"text": "Wa a gwaan?", "limit": 2},
                headers={"X-Tenant-ID": str(uuid4()), "X-User-ID": str(uuid4())})
            assert good.status_code == 200
            assert good.headers["cache-control"] == "no-store"
            assert good.json() == {"hits": [{
                "conversation_id": cid, "title": "Language",
                "updated_at": "2026-11-28T00:00:00", "match_kind": "message",
                "excerpt": "Wa a gwaan?", "message_id": mid,
            }], "has_more": False}
            assert calls == [(tenant, owner, {
                "text": "Wa a gwaan?", "limit": 2,
                "before_updated_at": None, "before_conversation_id": None,
            })]

            rejected = []
            for body in (
                {"text": private, "tenant_id": private},
                {"text": private, "user_id": private},
                {"text": private, "persona_scope_id": private},
                {"text": {"private": private}},
                {"text": private, "limit": True},
                {"text": private, "before_updated_at": private},
                {"text": private * 10},
            ):
                response = await client.post(endpoint, json=body)
                assert response.status_code == 422
                assert response.json()["detail"] == "Validation error"
                rejected.append(response.text)

            for invalid_principal in (
                {"tenant_id": tenant},
                {"user_id": owner},
                {"tenant_id": "default", "user_id": owner},
            ):
                principal.clear()
                principal.update(invalid_principal)
                response = await client.post(endpoint, json={"text": private})
                assert response.status_code == 401
                rejected.append(response.text)

            assert len(calls) == 1
            principal.clear()
            principal.update(tenant_id=tenant, user_id=owner)
            fail = True
            response = await client.post(endpoint, json={"text": private})
            assert response.status_code == 503
            assert response.json()["detail"] == "Conversation search unavailable"
            rejected.append(response.text)
            assert len(calls) == 2
            assert calls[-1][:2] == (tenant, owner)

    assert private not in caplog.text + "".join(rejected)
