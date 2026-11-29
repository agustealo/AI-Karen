"""Feedback coordination: ordering, denial and committed-receipt boundary."""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.core.runtime.response_feedback_contract import FeedbackMutation, FeedbackTarget
from ai_karen_engine.core.runtime.response_feedback_mutation import ResponseFeedbackMutation
from ai_karen_engine.persistence.repositories.response_feedback_repository import FeedbackReceipt, FeedbackState

MODULE = "ai_karen_engine.core.runtime.response_feedback_mutation"


@pytest.fixture(autouse=True)
def enabled_feedback(monkeypatch):
    from types import SimpleNamespace
    from ai_karen_engine.core.runtime import response_feedback_mutation

    monkeypatch.setattr(response_feedback_mutation, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
                                 enable_response_feedback_mutations=True),
    ))


def inputs():
    tenant, user, conversation, message, key = (str(uuid4()) for _ in range(5))
    principal = UserData(user_id=user, tenant_id=tenant, roles=["user"], permissions=[])
    context = ChatExecutionContext(
        user_id=user, tenant_id=tenant, authenticated_user=principal,
        request_id=str(uuid4()), correlation_id=str(uuid4()),
    )
    return context, FeedbackMutation(conversation, message, key, 0, "helpful")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "policy", "repository", "commit"])
async def test_feedback_transaction_boundary(failure):
    context, mutation = inputs()
    events = []
    session = object()
    expected = FeedbackReceipt("helpful", 1)

    @asynccontextmanager
    async def transaction(tenant_id, *, user_id):
        assert (tenant_id, user_id) == (context.tenant_id, context.user_id)
        events.append("begin")
        try:
            yield session
            if failure == "commit":
                raise RuntimeError("commit failed")
            events.append("commit")
        except BaseException:
            events.append("rollback")
            raise

    async def admit(*, context, db_session):
        assert db_session is session
        events.append("policy")
        if failure == "policy":
            raise PermissionError("denied")

    async def persist(db_session, **kwargs):
        assert db_session is session
        assert kwargs == {
            "tenant_id": context.tenant_id, "user_id": context.user_id,
            "mutation": mutation,
        }
        events.append("repository")
        if failure == "repository":
            raise RuntimeError("repository failed")
        return expected

    with (
        patch(MODULE + ".async_transaction_scope", transaction),
        patch(MODULE + ".RuntimePolicyEnforcer.authorize_response_feedback_write",
              new=AsyncMock(side_effect=admit)),
        patch(MODULE + ".ResponseFeedbackRepository.mutate",
              new=AsyncMock(side_effect=persist)) as write,
    ):
        operation = ResponseFeedbackMutation().execute(context=context, mutation=mutation)
        if failure is None:
            assert await operation is expected
            assert events == ["begin", "policy", "repository", "commit"]
        else:
            with pytest.raises(PermissionError if failure == "policy" else RuntimeError):
                await operation
            assert events[-1] == "rollback"
            if failure == "policy":
                write.assert_not_awaited()
                assert events == ["begin", "policy", "rollback"]
            else:
                assert events == ["begin", "policy", "repository", "rollback"]


@pytest.mark.asyncio
async def test_feedback_forged_principal_never_opens_transaction():
    context, mutation = inputs()
    context.user_id = str(uuid4())
    with patch(MODULE + ".async_transaction_scope") as transaction:
        with pytest.raises(PermissionError):
            await ResponseFeedbackMutation().execute(context=context, mutation=mutation)
        transaction.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", [False, True])
async def test_readback_revalidates_inside_transaction(denied):
    context, mutation = inputs()
    target = FeedbackTarget(mutation.conversation_id, mutation.assistant_message_id)
    events = []
    session = object()

    @asynccontextmanager
    async def transaction(tenant_id, *, user_id):
        assert (tenant_id, user_id) == (context.tenant_id, context.user_id)
        events.append("begin")
        yield session
        events.append("end")

    async def authorize(*, context, db_session):
        assert db_session is session
        events.append("authorize")
        if denied:
            raise PermissionError("revoked")

    async def read(db_session, **kwargs):
        assert db_session is session
        assert kwargs["target"] is target
        events.append("read")
        return FeedbackState(None, 3)

    with (
        patch(MODULE + ".async_transaction_scope", transaction),
        patch(MODULE + ".RuntimePolicyEnforcer.authorize_response_feedback_write",
              new=AsyncMock(side_effect=authorize)),
        patch(MODULE + ".ResponseFeedbackRepository.read_current",
              new=AsyncMock(side_effect=read)) as lookup,
    ):
        operation = ResponseFeedbackMutation().read_current(context=context, target=target)
        if denied:
            with pytest.raises(PermissionError):
                await operation
            lookup.assert_not_awaited()
            assert events == ["begin", "authorize"]
        else:
            assert await operation == FeedbackState(None, 3)
            assert events == ["begin", "authorize", "read", "end"]
