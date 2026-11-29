"""Strict authenticated feedback transport and safe receipt/error mapping."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from ai_karen_engine.api_routes.chat import runtime as ingress
from ai_karen_engine.core.runtime.response_feedback_contract import FeedbackConflict
from ai_karen_engine.core.runtime.response_feedback_mutation import ResponseFeedbackMutation
from ai_karen_engine.persistence.repositories.response_feedback_repository import (
    FeedbackReceipt, FeedbackState, FeedbackUnavailable,
)


def payload():
    return {
        "conversation_id": str(uuid4()), "assistant_message_id": str(uuid4()),
        "idempotency_key": str(uuid4()), "expected_revision": 0, "rating": None,
    }


@pytest.mark.parametrize("extra", [
    {"tenant_id": "foreign"}, {"user_id": "foreign"}, {"committed": True},
    {"expected_revision": True}, {"expected_revision": "0"},
    {"expected_revision": 9007199254740991}, {"rating": "other"},
    {"conversation_id": "x" * 36},
])
def test_invalid_feedback_payload(extra):
    with pytest.raises(ValidationError):
        ingress.ResponseFeedbackMutationRequest(**(payload() | extra))


def test_clear_must_be_explicit():
    data = payload()
    del data["rating"]
    with pytest.raises(ValidationError):
        ingress.ResponseFeedbackMutationRequest(**data)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status", [
    (None, 200), (FeedbackConflict("secret"), 409),
    (FeedbackUnavailable("secret"), 404), (PermissionError("secret"), 403),
    (RuntimeError("secret"), 503), (ValueError("secret"), 422),
])
async def test_feedback_receipt_and_errors(monkeypatch, failure, status):
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
                                 enable_response_feedback_mutations=True),
    ))
    context = SimpleNamespace(require_authenticated_user=Mock())
    monkeypatch.setattr(ingress, "_execution_context", Mock(return_value=context))
    execute = AsyncMock(return_value=FeedbackReceipt(None, 1), side_effect=failure)
    monkeypatch.setattr(ResponseFeedbackMutation, "execute", execute)
    request = ingress.ResponseFeedbackMutationRequest(**payload())
    if failure is None:
        response = await ingress.mutate_ag_ui_response_feedback(request, user={})
        body = json.loads(response.body)
        assert response.status_code == 200
        assert body["committed"] is True
        assert body["receipt"] == {
            "idempotency_key": request.idempotency_key, "conversation_id": request.conversation_id,
            "assistant_message_id": request.assistant_message_id, "rating": None, "revision": 1,
        }
        assert response.headers["cache-control"] == "private, no-store"
        assert execute.await_args.kwargs["context"] is context
    else:
        with pytest.raises(HTTPException) as caught:
            await ingress.mutate_ag_ui_response_feedback(request, user={})
        assert caught.value.status_code == status
        assert "secret" not in str(caught.value.detail)
        assert caught.value.headers["Cache-Control"] == "private, no-store"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_denied_never_executes(monkeypatch, enabled):
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
                                 enable_response_feedback_mutations=enabled),
    ))
    factory = Mock(side_effect=PermissionError("revoked"))
    execute = AsyncMock()
    monkeypatch.setattr(ingress, "_execution_context", factory)
    monkeypatch.setattr(ResponseFeedbackMutation, "execute", execute)
    with pytest.raises(HTTPException) as caught:
        await ingress.mutate_ag_ui_response_feedback(
            ingress.ResponseFeedbackMutationRequest(**payload()), user={},
        )
    assert caught.value.status_code == (401 if enabled else 404)
    execute.assert_not_awaited()
    if not enabled:
        factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [FeedbackState(None, 0), FeedbackState(None, 3), FeedbackState("helpful", 2)])
async def test_readback_returns_current_state_not_receipt(monkeypatch, state):
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
                                 enable_response_feedback_mutations=True),
    ))
    context = SimpleNamespace(require_authenticated_user=Mock())
    monkeypatch.setattr(ingress, "_execution_context", Mock(return_value=context))
    read = AsyncMock(return_value=state)
    monkeypatch.setattr(ResponseFeedbackMutation, "read_current", read)
    data = payload()
    response = await ingress.get_ag_ui_response_feedback(
        data["conversation_id"], data["assistant_message_id"], user={},
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert json.loads(response.body) == {
        "schema_version": 1, "conversation_id": data["conversation_id"],
        "assistant_message_id": data["assistant_message_id"],
        "rating": state.rating, "revision": state.revision,
    }
    assert read.await_args.kwargs["context"] is context
    assert read.await_args.kwargs["target"].assistant_message_id == data["assistant_message_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status", [
    (PermissionError("secret"), 403), (FeedbackUnavailable("secret"), 404),
    (RuntimeError("secret"), 503),
])
async def test_readback_fails_closed(monkeypatch, failure, status):
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
                                 enable_response_feedback_mutations=True),
    ))
    monkeypatch.setattr(ingress, "_execution_context", Mock(
        return_value=SimpleNamespace(require_authenticated_user=Mock()),
    ))
    monkeypatch.setattr(ResponseFeedbackMutation, "read_current", AsyncMock(side_effect=failure))
    data = payload()
    with pytest.raises(HTTPException) as caught:
        await ingress.get_ag_ui_response_feedback(
            data["conversation_id"], data["assistant_message_id"], user={},
        )
    assert caught.value.status_code == status
    assert "secret" not in caught.value.detail
    assert caught.value.headers["Cache-Control"] == "private, no-store"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,valid,expected", [(False, True, 404), (True, False, 422), (True, True, 401)])
async def test_readback_rejects_before_repository(monkeypatch, enabled, valid, expected):
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
                                 enable_response_feedback_mutations=enabled),
    ))
    monkeypatch.setattr(ingress, "_execution_context", Mock(side_effect=PermissionError("revoked")))
    read = AsyncMock()
    monkeypatch.setattr(ResponseFeedbackMutation, "read_current", read)
    data = payload()
    with pytest.raises(HTTPException) as caught:
        await ingress.get_ag_ui_response_feedback(
            data["conversation_id"] if valid else "invalid", data["assistant_message_id"], user={},
        )
    assert caught.value.status_code == expected
    read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge,durable,writes,enabled", [
    (True, True, True, True), (True, True, False, False),
    (True, False, True, False), (False, True, True, False),
    (True, True, "true", False),
])
async def test_feedback_capability_is_authenticated_feature_hint(
    monkeypatch, bridge, durable, writes, enabled,
):
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=bridge, enable_ag_ui_durable_runs=durable,
                                 enable_response_feedback_mutations=writes),
    ))
    context = SimpleNamespace(
        tenant_id="tenant", user_id="owner", request_id="request",
        correlation_id="correlation", require_authenticated_user=Mock(),
    )
    factory = Mock(return_value=context)
    monkeypatch.setattr(ingress, "_execution_context", factory)
    read = AsyncMock()
    execute = AsyncMock()
    monkeypatch.setattr(ResponseFeedbackMutation, "read_current", read)
    monkeypatch.setattr(ResponseFeedbackMutation, "execute", execute)
    response = await ingress.get_ag_ui_feedback_capabilities(user={})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-correlation-id"]
    assert json.loads(response.body) == {"schema_version": 1, "mutation_enabled": enabled}
    context.require_authenticated_user.assert_called_once()
    assert factory.call_args.kwargs["conversation_id"] is None
    read.assert_not_awaited()
    execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("denied,tenant", [(True, "tenant"), (False, None)])
async def test_feedback_capability_rejects_unverified_context(monkeypatch, denied, tenant):
    context = SimpleNamespace(
        tenant_id=tenant, user_id="owner", request_id="request", correlation_id="correlation",
        require_authenticated_user=Mock(side_effect=PermissionError("secret") if denied else None),
    )
    monkeypatch.setattr(ingress, "_execution_context", Mock(return_value=context))
    with pytest.raises(HTTPException) as caught:
        await ingress.get_ag_ui_feedback_capabilities(user={})
    assert caught.value.status_code == 401
    assert caught.value.headers["Cache-Control"] == "private, no-store"
    assert "secret" not in caught.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("authorization", [None, "Bearer invalid-feedback-capability-token"])
async def test_feedback_capability_http_rejects_unsigned_sessions(monkeypatch, authorization):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from ai_karen_engine.core.security.auth_config import auth_config

    monkeypatch.setattr(auth_config, "should_bypass_auth", lambda: False)
    app = FastAPI()
    app.include_router(ingress.router)
    headers = {"Authorization": authorization} if authorization else {}
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as http:
        response = await http.get("/chat/ag-ui/feedback/capabilities", headers=headers)
    assert response.status_code == 401
