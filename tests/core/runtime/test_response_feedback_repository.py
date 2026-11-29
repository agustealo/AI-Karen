"""SQL orchestration tests, not live transaction or schema proof."""
from types import SimpleNamespace
from uuid import UUID

import pytest

from ai_karen_engine.core.runtime.response_feedback_contract import (
    FeedbackConflict, FeedbackMutation,
)
from ai_karen_engine.persistence.repositories.response_feedback_repository import (
    FeedbackReceipt, FeedbackUnavailable, ResponseFeedbackRepository,
    PostgresConversationRepository,
)

TENANT, OWNER, THREAD, MESSAGE, KEY, RUN = (str(UUID(int=i)) for i in range(1, 7))
DIGEST = "a" * 64


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["create", "clear", "replay", "altered", "stale",
                                  "missing", "cas_failed", "receipt_failed"])
async def test_atomic_feedback_sql_contract(monkeypatch, case):
    request = FeedbackMutation(THREAD, MESSAGE, KEY, 1 if case == "clear" else 0,
                               None if case == "clear" else "helpful")
    calls = []

    async def verify(session, **kwargs):
        calls.append("verify")
        assert kwargs == dict(tenant_id=TENANT, user_id=OWNER,
                              conversation_id=THREAD, assistant_message_id=MESSAGE)
        return None if case == "missing" else (RUN, DIGEST)

    monkeypatch.setattr(PostgresConversationRepository, "lock_verified_feedback_response",
                        staticmethod(verify))

    class Session:
        async def execute(self, statement, params):
            sql = str(statement)
            assert params["tenant"] == TENANT and params["owner"] == OWNER
            if "pg_advisory_xact_lock" in sql:
                calls.append("lock")
                return None
            if "SELECT request_digest" in sql:
                calls.append("receipt_read")
                row = None
                if case in ("replay", "altered"):
                    row = dict(request_digest=request.request_digest(
                        tenant_id=TENANT, user_id=OWNER) if case == "replay" else "b" * 64,
                        rating="helpful", revision=1, execution_id=RUN, response_digest=DIGEST)
                return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: row))
            if "SELECT revision" in sql:
                calls.append("rating_read")
                row = dict(revision=1, execution_id=RUN, response_digest=DIGEST) if case in (
                    "clear", "stale") else None
                return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: row))
            if "INSERT INTO public.response_feedback_mutation_receipts" in sql:
                calls.append("receipt_write")
                if case == "receipt_failed":
                    raise RuntimeError("injected database failure")
                return None
            calls.append("rating_write")
            assert "RETURNING revision" in sql
            if case == "clear":
                assert "revision = :expected" in sql
                assert params["rating"] is None
            return SimpleNamespace(scalar_one_or_none=lambda: None if case == "cas_failed"
                                   else params["revision"])

    async def mutate():
        return await ResponseFeedbackRepository().mutate(
            Session(), tenant_id=TENANT, user_id=OWNER, mutation=request)

    if case == "missing":
        with pytest.raises(FeedbackUnavailable):
            await mutate()
        assert calls == ["verify"]
    elif case in ("altered", "stale", "cas_failed"):
        with pytest.raises(FeedbackConflict):
            await mutate()
        assert "receipt_write" not in calls
    elif case == "receipt_failed":
        with pytest.raises(RuntimeError, match="injected"):
            await mutate()
        assert calls[-2:] == ["rating_write", "receipt_write"]
    else:
        assert await mutate() == FeedbackReceipt(request.rating, 2 if case == "clear" else 1)
        assert calls == (["verify", "lock", "receipt_read"] if case == "replay" else
                         ["verify", "lock", "receipt_read", "rating_read",
                          "rating_write", "receipt_write"])
