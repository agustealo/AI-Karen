"""Read-only durable cancellation status is owned by the existing scoped ledger."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.persistence.repositories import chat_run_repository as repo
from ai_karen_engine.api_routes.chat import runtime as ingress

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OWNER = "11111111-1111-1111-1111-111111111111"
THREAD = "4f6dc890-2644-4ff8-8f15-888888888888"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state,requested,terminal,live,wanted,confirmed",
    [
        ("running", False, False, True, "running", False),
        ("cancelling", True, False, True, "cancelling", False),
        ("cancelling", True, False, False, "interrupted", False),
        ("cancelled", True, True, None, "cancelled", True),
        ("cancelled", False, True, None, "cancelled", False),
        ("completed", False, True, None, "completed", False),
        ("failed", False, True, None, "failed", False),
    ],
)
async def test_scoped_run_status_no_mutation(
    monkeypatch, state, requested, terminal, live, wanted, confirmed,
):
    queries = []
    class Session:
        async def execute(self, statement, params):
            queries.append((str(statement), params))
            row = {
                "status": state, "stop_requested": requested,
                "terminal_recorded": terminal, "lease_live": live,
                "completion_bound": True,
            }
            return SimpleNamespace(
                mappings=lambda: SimpleNamespace(one_or_none=lambda: row)
            )

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert tenant == TENANT
        assert user_id == OWNER
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    result = await repo.SqlChatRunRepository().read_status(
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
        transport_run_id="run-exact",
    )
    assert result == {
        "status": wanted,
        "cancel_requested": requested,
        "cancellation_confirmed": confirmed,
    }
    assert len(queries) == 1
    sql, args = queries[0]
    assert sql.lstrip().startswith("SELECT")
    assert "UPDATE" not in sql and "INSERT" not in sql
    assert "tenant_id = CAST(:tenant AS uuid)" in sql
    assert "user_id = CAST(:owner AS uuid)" in sql
    assert "conversation_id = CAST(:conversation AS uuid)" in sql
    assert "transport_run_id = :run_id" in sql
    assert args == {
        "tenant": TENANT, "owner": OWNER,
        "conversation": THREAD, "run_id": "run-exact",
    }


@pytest.mark.asyncio
async def test_unknown_run_is_indistinguishable_without_mutating(monkeypatch):
    class Session:
        async def execute(self, statement, params):
            return SimpleNamespace(
                mappings=lambda: SimpleNamespace(one_or_none=lambda: None)
            )

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert (tenant, user_id) == (TENANT, OWNER)
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    assert await repo.SqlChatRunRepository().read_status(
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
        transport_run_id="missing",
    ) is None


@pytest.mark.asyncio
async def test_unverified_terminal_fails_closed(monkeypatch):
    class Session:
        async def execute(self, statement, params):
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: {
                    "status": "cancelled", "stop_requested": True,
                    "terminal_recorded": False, "lease_live": None,
                }
            ))

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    with pytest.raises(RuntimeError, match="unverified_chat_run_terminal"):
        await repo.SqlChatRunRepository().read_status(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            transport_run_id="run-exact",
        )


@pytest.mark.asyncio
async def test_readonly_endpoint_requires_enabled_durable_owner_and_no_leak(monkeypatch):
    class Coordinator:
        async def read_status(self, context, *, run_id):
            assert (context.tenant_id, context.user_id,
                    context.conversation_id, run_id) == (
                TENANT, OWNER, THREAD, "run-exact"
            )
            return {
                "status": "cancelling",
                "cancel_requested": True,
                "cancellation_confirmed": False,
            }

    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
        ),
    ))
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: Coordinator())
    response = await ingress.get_ag_ui_chat_run_status(
        THREAD, "run-exact", user={"user_id": OWNER, "tenant_id": TENANT}
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert b'"cancellation_confirmed":false' in response.body

    class Denied:
        async def read_status(self, context, *, run_id):
            raise PermissionError("private foreign user detail")

    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: Denied())
    with pytest.raises(HTTPException) as denied:
        await ingress.get_ag_ui_chat_run_status(
            THREAD, "run-exact", user={"user_id": OWNER, "tenant_id": TENANT}
        )
    assert denied.value.status_code == 404
    assert "private" not in denied.value.detail

    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=False,
        ),
    ))
    with pytest.raises(HTTPException) as off:
        await ingress.get_ag_ui_chat_run_status(
            THREAD, "run-exact", user={"user_id": OWNER, "tenant_id": TENANT}
        )
    assert off.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "live", "expected"), [
    ("running", True, "running"), ("cancelling", True, "cancelling"),
    ("running", False, "interrupted"), ("orphaned", None, "orphaned"),
    ("completed", None, None), ("failed", None, None), ("cancelled", None, None),
])
async def test_recovery_observation_is_scoped_and_never_an_execution_receipt(
    monkeypatch, state, live, expected,
):
    queries = []

    class Session:
        async def execute(self, statement, params):
            queries.append((str(statement), params))
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: {
                    "transport_run_id": "original-run", "submission_id": "original-turn",
                    "status": state, "stop_requested": state == "cancelling",
                    "terminal_recorded": state not in {"running", "cancelling"},
                    "lease_live": live, "completion_bound": True,
                },
            ))

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert (tenant, user_id) == (TENANT, OWNER)
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    result = await repo.SqlChatRunRepository().read_recovery_run(
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
    )
    assert result == (None if expected is None else {
        "runId": "original-run", "submissionId": "original-turn", "status": expected,
    })
    assert len(queries) == 1
    sql, args = queries[0]
    assert sql.lstrip().startswith("SELECT")
    assert "ORDER BY CASE WHEN status IN ('running', 'cancelling', 'orphaned')" in sql
    assert "lease_token" not in sql
    assert args == {"tenant": TENANT, "owner": OWNER, "conversation": THREAD}


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", [False, True])
@pytest.mark.parametrize("bound", [False, None])
async def test_completed_status_requires_exact_transcript_binding(monkeypatch, recovery, bound):
    class Session:
        async def execute(self, statement, params):
            sql = str(statement)
            assert "JOIN messages u" in sql
            assert "JOIN messages a" in sql
            assert "u.message_id::text = r.user_message_id::text" in sql
            assert "a.message_id::text = r.assistant_message_id::text" in sql
            assert "a.message_metadata::jsonb ->> 'request_id' = r.request_id" in sql
            assert "c.user_id = r.user_id" in sql
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: {
                    "status": "completed", "stop_requested": False,
                    "terminal_recorded": True, "lease_live": None,
                    "completion_bound": bound,
                },
            ))

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert (tenant, user_id) == (TENANT, OWNER)
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    ledger = repo.SqlChatRunRepository()
    identity = dict(tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD)
    with pytest.raises(RuntimeError, match="unverified_chat_run_completion_binding"):
        if recovery:
            await ledger.read_recovery_run(**identity)
        else:
            await ledger.read_status(**identity, transport_run_id="run-exact")



@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [False, True])
@pytest.mark.parametrize("outcome", ["success", "ineligible", "foreign", "missing", "invalid", "outage", "bad_receipt"])
async def test_draft_retry_ingress_is_scoped_and_fail_closed(monkeypatch, mutation, outcome):
    from unittest.mock import AsyncMock

    expected = 8 if mutation else {"eligible": True, "prepared_revision": None, "prepared_current": False}
    ineligible = None if mutation else {"eligible": False, "prepared_revision": None, "prepared_current": False}
    result = {
        "success": expected, "ineligible": ineligible, "foreign": PermissionError("private"),
        "missing": RuntimeError("conversation_not_found"), "invalid": ValueError("private"),
        "outage": OSError("private"), "bad_receipt": True,
    }[outcome]
    operation = AsyncMock(side_effect=result if isinstance(result, Exception) else None,
                          return_value=result)
    unused = AsyncMock(side_effect=AssertionError("wrong operation"))
    coordinator = SimpleNamespace(
        read_failed_draft_revision=unused if mutation else operation,
        advance_failed_draft_revision=operation if mutation else unused,
    )
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True),
    ))
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: coordinator)
    user = {"user_id": OWNER, "tenant_id": TENANT}
    payload = ingress.AGUIDraftRetryRequest(submitted_text="retained", attachment_references=[])
    async def invoke():
        if mutation:
            return await ingress.post_ag_ui_draft_retry(THREAD, "draft-v1-7", payload, user=user)
        return await ingress.get_ag_ui_draft_retry(THREAD, "draft-v1-7", user=user)
    if outcome == "success" or (outcome == "ineligible" and not mutation):
        import json
        response = await invoke()
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert json.loads(response.body) == {
            "submission_id": "draft-v1-7",
            **({"revision": 8} if mutation else result),
        }
    else:
        with pytest.raises(HTTPException) as caught:
            await invoke()
        assert caught.value.status_code == {
            "ineligible": 409, "foreign": 404, "missing": 404,
            "invalid": 422, "outage": 503, "bad_receipt": 503,
        }[outcome]
        assert "private" not in caught.value.detail
    operation.assert_awaited_once()
    args, kwargs = operation.await_args
    assert (args[0].tenant_id, args[0].user_id, args[0].conversation_id) == (TENANT, OWNER, THREAD)
    assert kwargs == {"submission_id": "draft-v1-7", **(
        {"submitted_text": "retained", "attachment_references": []} if mutation else {}
    )}
    unused.assert_not_awaited()


@pytest.mark.asyncio
async def test_draft_retry_rejects_disabled_or_invalid_protocol_before_coordinator(monkeypatch):
    from unittest.mock import Mock
    settings = SimpleNamespace(features=SimpleNamespace(
        enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=False,
    ))
    coordinator = Mock(side_effect=AssertionError("coordinator must not run"))
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: settings)
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", coordinator)
    user = {"user_id": OWNER, "tenant_id": TENANT}
    with pytest.raises(HTTPException) as disabled:
        await ingress.get_ag_ui_draft_retry(THREAD, "draft-v1-7", user=user)
    assert disabled.value.status_code == 404
    settings.features.enable_ag_ui_durable_runs = True
    for thread, identity in [(THREAD, "opaque"), (THREAD, "draft-v1-9007199254740990"), ("invalid", "draft-v1-7")]:
        with pytest.raises(HTTPException) as invalid:
            await ingress.get_ag_ui_draft_retry(thread, identity, user=user)
        assert invalid.value.status_code == 422
    coordinator.assert_not_called()


@pytest.mark.parametrize("body", [
    {"submitted_text": "retained"},
    {"submitted_text": "retained", "attachment_references": [], "tenant_id": TENANT},
    {"submitted_text": 1, "attachment_references": []},
    {"submitted_text": "retained", "attachment_references": [{"source_id": THREAD, "revision": 1}]},
])
def test_draft_retry_request_rejects_untrusted_shapes(body):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ingress.AGUIDraftRetryRequest.model_validate(body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state,live,terminal,bound,expected,error",
    [
        ("running", True, False, True, "running", None),
        ("cancelling", True, False, True, "cancelling", None),
        ("running", False, False, True, "interrupted", None),
        ("orphaned", None, True, True, "orphaned", None),
        ("completed", None, True, True, "completed", None),
        ("failed", None, True, True, "failed", None),
        ("cancelled", None, True, True, "cancelled", None),
        ("completed", None, True, False, None, "unverified_chat_run_completion_binding"),
        ("failed", None, False, True, None, "unverified_chat_run_terminal"),
    ],
)
async def test_exact_submission_status_reuses_scoped_terminal_evidence(
    monkeypatch, state, live, terminal, bound, expected, error,
):
    queries = []

    class Session:
        async def execute(self, statement, params):
            queries.append((str(statement), params))
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: {
                    "transport_run_id": "original-run",
                    "submission_id": "original-turn",
                    "status": state,
                    "stop_requested": state in {"cancelling", "cancelled"},
                    "terminal_recorded": terminal,
                    "lease_live": live,
                    "completion_bound": bound,
                },
            ))

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert (tenant, user_id) == (TENANT, OWNER)
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    ledger = repo.SqlChatRunRepository()
    args = dict(tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
                submission_id="original-turn")
    if error:
        with pytest.raises(RuntimeError, match=error):
            await ledger.read_submission_status(**args)
    else:
        result = await ledger.read_submission_status(**args)
        assert result == {
            "runId": "original-run",
            "submissionId": "original-turn",
            "status": expected,
            "cancel_requested": state in {"cancelling", "cancelled"},
            "cancellation_confirmed": state == "cancelled",
        }
    assert len(queries) == 1
    sql, params = queries[0]
    assert sql.lstrip().startswith("SELECT")
    assert "UPDATE" not in sql and "INSERT" not in sql
    assert "lease_token" not in sql
    assert "tenant_id = CAST(:tenant AS uuid)" in sql
    assert "user_id = CAST(:owner AS uuid)" in sql
    assert "conversation_id = CAST(:conversation AS uuid)" in sql
    assert "submission_id = :submission_id" in sql
    assert "ORDER BY" not in sql and "LIMIT 1" not in sql
    assert "JOIN messages u" in sql and "JOIN messages a" in sql
    assert params == {
        "tenant": TENANT, "owner": OWNER, "conversation": THREAD,
        "submission_id": "original-turn",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [
    None,
    {"transport_run_id": "foreign run", "submission_id": "original-turn"},
    {"transport_run_id": "other-run", "submission_id": "other-turn"},
])
async def test_exact_submission_absence_or_mismatch_never_falls_back(monkeypatch, row):
    class Session:
        async def execute(self, statement, params):
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: row,
            ))

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert (tenant, user_id) == (TENANT, OWNER)
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    ledger = repo.SqlChatRunRepository()
    args = dict(tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
                submission_id="original-turn")
    if row is None:
        assert await ledger.read_submission_status(**args) is None
    else:
        with pytest.raises(RuntimeError, match="unverified_chat_run_recovery_identity"):
            await ledger.read_submission_status(**args)


@pytest.mark.asyncio
@pytest.mark.parametrize("submission_id", ["", "bad id", "x" * 101, None])
async def test_invalid_exact_submission_is_rejected_before_database(monkeypatch, submission_id):
    def unexpected(*args, **kwargs):
        pytest.fail("Invalid selector entered the database")

    monkeypatch.setattr(repo, "async_transaction_scope", unexpected)
    with pytest.raises(ValueError, match="invalid_chat_submission_id"):
        await repo.SqlChatRunRepository().read_submission_status(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            submission_id=submission_id,
        )


@pytest.mark.asyncio
async def test_submission_coordinator_reauthorizes_before_ledger_read(monkeypatch):
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.runtime import chat_run_lifecycle
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

    calls = []
    context = ChatExecutionContext(
        user_id=OWNER, tenant_id=TENANT, session_id=THREAD,
        conversation_id=THREAD, request_id="request-submission",
        correlation_id="correlation-submission",
        authenticated_user=UserData(
            user_id=OWNER, tenant_id=TENANT, is_active=True, is_verified=True,
        ),
    )

    class Gateway:
        async def require_owned_conversation(self, execution_context):
            assert execution_context is context
            calls.append("authorize")

    class Ledger:
        async def read_submission_status(self, **kwargs):
            calls.append("read")
            assert kwargs == {
                "tenant_id": TENANT, "user_id": OWNER,
                "conversation_id": THREAD, "submission_id": "original-turn",
            }
            return {"runId": "original-run"}

    monkeypatch.setattr(
        chat_run_lifecycle, "get_conversation_runtime_gateway", lambda: Gateway(),
    )
    coordinator = chat_run_lifecycle.ChatRunCoordinator(Ledger())
    assert await coordinator.read_submission_status(
        context, submission_id="original-turn",
    ) == {"runId": "original-run"}
    assert calls == ["authorize", "read"]

    class Denied:
        async def require_owned_conversation(self, execution_context):
            raise PermissionError("foreign owner")

    monkeypatch.setattr(
        chat_run_lifecycle, "get_conversation_runtime_gateway", lambda: Denied(),
    )
    with pytest.raises(PermissionError):
        await coordinator.read_submission_status(context, submission_id="original-turn")
    assert calls == ["authorize", "read"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected", [
    ("valid", 200), ("missing", 404), ("denied", 404),
    ("invalid_identity", 422), ("disabled", 404),
    ("foreign_identity", 503), ("unverified", 503),
])
async def test_submission_status_endpoint_is_scoped_and_minimal(monkeypatch, case, expected):
    calls = []

    class Coordinator:
        async def read_submission_status(self, context, *, submission_id):
            calls.append(submission_id)
            assert (context.tenant_id, context.user_id, context.conversation_id) == (
                TENANT, OWNER, THREAD,
            )
            if case == "missing":
                return None
            if case == "denied":
                raise PermissionError("private foreign user detail")
            if case == "unverified":
                raise RuntimeError("private ledger error")
            return {
                "runId": "original-run",
                "submissionId": "foreign-turn" if case == "foreign_identity" else submission_id,
                "status": "completed", "cancel_requested": False,
                "cancellation_confirmed": False,
                "lease_token": "must-never-leave-ledger",
            }

    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=case != "disabled",
        ),
    ))
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: Coordinator())
    args = (THREAD, "bad identity" if case == "invalid_identity" else "original-turn")
    user = {"user_id": OWNER, "tenant_id": TENANT}
    if expected == 200:
        response = await ingress.get_ag_ui_chat_submission_status(*args, user=user)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert b'"runId":"original-run"' in response.body
        assert b'"submissionId":"original-turn"' in response.body
        assert b"lease_token" not in response.body
    else:
        with pytest.raises(HTTPException) as error:
            await ingress.get_ag_ui_chat_submission_status(*args, user=user)
        assert error.value.status_code == expected
        assert "private" not in error.value.detail
    assert calls == ([] if case in {"invalid_identity", "disabled"} else ["original-turn"])

@pytest.mark.asyncio
@pytest.mark.parametrize("observation,accepted", [
    ({"eligible": False, "prepared_revision": 8, "prepared_current": True}, True),
    ({"eligible": False, "prepared_revision": 8, "prepared_current": False}, True),
    ({"eligible": True, "prepared_revision": 8, "prepared_current": True}, False),
    ({"eligible": False, "prepared_revision": 9, "prepared_current": True}, False),
    ({"eligible": False, "prepared_revision": None, "prepared_current": True}, False),
    ({"eligible": False, "prepared_revision": True, "prepared_current": False}, False),
])
async def test_draft_retry_observation_validates_causal_receipt(monkeypatch, observation, accepted):
    from unittest.mock import AsyncMock
    import json

    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True),
    ))
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: SimpleNamespace(
        read_failed_draft_revision=AsyncMock(return_value=observation),
    ))
    user = {"user_id": OWNER, "tenant_id": TENANT}
    if accepted:
        response = await ingress.get_ag_ui_draft_retry(THREAD, "draft-v1-7", user=user)
        assert json.loads(response.body) == {"submission_id": "draft-v1-7", **observation}
    else:
        with pytest.raises(HTTPException) as caught:
            await ingress.get_ag_ui_draft_retry(THREAD, "draft-v1-7", user=user)
        assert caught.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [
    ("absent", 200), ("existing", 200), ("foreign", 404),
    ("missing_conversation", 404), ("outage", 503), ("invalid_identity", 422),
])
async def test_admission_view_only_attests_authorized_exact_absence(monkeypatch, outcome, expected):
    import json
    from unittest.mock import AsyncMock

    receipt = {
        "runId": "original-run", "submissionId": "draft-v1-7",
        "status": "failed", "cancel_requested": False, "cancellation_confirmed": False,
    }
    result = {
        "absent": None, "existing": receipt, "foreign": PermissionError("private"),
        "missing_conversation": RuntimeError("conversation_not_found"),
        "outage": RuntimeError("private"), "invalid_identity": None,
    }[outcome]
    read = AsyncMock(
        side_effect=result if isinstance(result, Exception) else None,
        return_value=result,
    )
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True),
    ))
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: SimpleNamespace(
        read_submission_status=read,
    ))
    identity = "opaque" if outcome == "invalid_identity" else "draft-v1-7"
    user = {"user_id": OWNER, "tenant_id": TENANT}
    if expected == 200:
        response = await ingress.get_ag_ui_chat_submission_status(
            THREAD, identity, user=user, view="admission",
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert json.loads(response.body) == (
            {"submissionId": identity, "status": "not_admitted"} if result is None else receipt
        )
    else:
        with pytest.raises(HTTPException) as caught:
            await ingress.get_ag_ui_chat_submission_status(
                THREAD, identity, user=user, view="admission",
            )
        assert caught.value.status_code == expected
        assert "private" not in caught.value.detail
    if outcome == "invalid_identity":
        read.assert_not_awaited()
    else:
        read.assert_awaited_once()
        args, kwargs = read.await_args
        assert (args[0].tenant_id, args[0].user_id, args[0].conversation_id) == (TENANT, OWNER, THREAD)
        assert kwargs == {"submission_id": identity}



@pytest.mark.asyncio
@pytest.mark.parametrize("source_id,raw,expected", [
    ("draft-v1-8", None, "admitted"),
    ("draft-v1-7", '{"scope":"personal","provider":"openai","model":"m1","credential_id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}', "prepared_retry"),
    (None, None, "not_admitted"),
    ("draft-v1-6", None, "invalid"),
    ("draft-v1-7", '{"scope":"shared","provider":"local","model":"m1","credential_id":null,"secret":"private"}', "invalid"),
])
async def test_connection_recovery_is_scoped_and_causal(monkeypatch, source_id, raw, expected):
    queries = []
    class Session:
        async def execute(self, statement, params):
            queries.append((str(statement), params))
            row = None if source_id is None else {"submission_id": source_id, "selection_json": raw}
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: row))

    @asynccontextmanager
    async def scope(tenant, *, user_id=None):
        assert (tenant, user_id) == (TENANT, OWNER)
        yield Session()

    monkeypatch.setattr(repo, "async_transaction_scope", scope)
    async def invoke():
        return await repo.SqlChatRunRepository().read_submission_model_connection(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD, submission_id="draft-v1-8",
        )
    if expected == "invalid":
        with pytest.raises(RuntimeError, match="invalid_durable_model_connection"):
            await invoke()
    else:
        source, original, selection = await invoke()
        assert (source, original) == (expected, source_id)
        if raw is None:
            assert selection is None
        else:
            assert selection.scope == "personal"
            assert str(selection.credential_id) == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    sql, params = queries[0]
    assert "r.retry_prepared_revision = :revision" in sql
    assert "exact.submission_id = :submission_id" in sql
    assert "r.tenant_id = CAST(:tenant AS uuid)" in sql
    assert "r.user_id = CAST(:owner AS uuid)" in sql
    assert "r.conversation_id = CAST(:conversation AS uuid)" in sql
    assert "INSERT" not in sql and "UPDATE" not in sql
    assert params == {"tenant": TENANT, "owner": OWNER, "conversation": THREAD,
                      "submission_id": "draft-v1-8", "revision": 8}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [("valid", 200), ("foreign", 404), ("malformed", 503)])
async def test_connection_view_projects_only_owner_binding(monkeypatch, outcome, expected):
    import json
    from uuid import UUID
    from unittest.mock import AsyncMock
    selection = repo.ChatRunModelSelection("personal", "openai", "m1", UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"))
    read = AsyncMock(return_value={
        "binding_source": "prepared_retry",
        "source_submission_id": "draft-v1-7" if outcome != "malformed" else "draft-v1-3",
        "model_connection_selection": selection, "connection_check": "unavailable",
        "private": "must not escape",
    }, side_effect=PermissionError("private") if outcome == "foreign" else None)
    monkeypatch.setattr(ingress, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True),
    ))
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: SimpleNamespace(
        read_submission_model_connection=read,
    ))
    async def invoke():
        return await ingress.get_ag_ui_chat_submission_status(
            THREAD, "draft-v1-8", user={"user_id": OWNER, "tenant_id": TENANT}, view="connection",
        )
    if expected == 200:
        response = await invoke()
        assert response.headers["cache-control"] == "private, no-store"
        assert json.loads(response.body) == {
            "submissionId": "draft-v1-8", "binding_source": "prepared_retry",
            "source_submission_id": "draft-v1-7", "model_connection_selection": json.loads(selection.to_json()),
            "connection_check": "unavailable",
        }
    else:
        with pytest.raises(HTTPException) as caught:
            await invoke()
        assert caught.value.status_code == expected
        assert "private" not in caught.value.detail
    args, kwargs = read.await_args
    assert (args[0].tenant_id, args[0].user_id, args[0].conversation_id) == (TENANT, OWNER, THREAD)
    assert kwargs == {"submission_id": "draft-v1-8"}



@pytest.mark.asyncio
@pytest.mark.parametrize("view,outcome", [
    (None, "ordinary"), ("admission", "ordinary"),
    ("connection", "same_principal"), ("connection", "foreign"),
    ("connection", "revoked"),
])
async def test_connection_status_dependency_requests_original_session_witness(monkeypatch, view, outcome):
    from unittest.mock import AsyncMock
    from ai_karen_engine.auth.models import UserData

    ordinary = {"user_id": OWNER, "tenant_id": TENANT}
    principal = UserData(user_id=OWNER, tenant_id=TENANT, is_active=True, is_verified=True)
    witness = (principal, object())
    vars(principal)["_runtime_session_witness"] = witness
    if outcome == "foreign":
        principal = UserData(user_id="22222222-2222-2222-2222-222222222222",
                             tenant_id=TENANT, is_active=True, is_verified=True)
    authenticate = AsyncMock(return_value=principal,
                             side_effect=HTTPException(status_code=401, detail="revoked")
                             if outcome == "revoked" else None)
    monkeypatch.setattr(ingress, "get_chat_execution_context", authenticate)
    request = SimpleNamespace()
    if outcome in {"foreign", "revoked"}:
        with pytest.raises(HTTPException) as caught:
            await ingress._ag_ui_submission_status_principal(request, user=ordinary, view=view)
        assert caught.value.status_code == (403 if outcome == "foreign" else 401)
    else:
        result = await ingress._ag_ui_submission_status_principal(request, user=ordinary, view=view)
        if outcome == "ordinary":
            assert result is ordinary
        else:
            assert result is principal
            assert vars(result)["_runtime_session_witness"] is witness
            context = ingress._execution_context(
                user=result, session_id=THREAD, conversation_id=THREAD,
                request_id="request", correlation_id="correlation",
            )
            assert context.authenticated_user is principal
    if outcome == "ordinary":
        authenticate.assert_not_awaited()
    else:
        authenticate.assert_awaited_once_with(request)
