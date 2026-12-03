"""CK-07D canonical owned-history ingress: auth, RLS and no execution."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.chat import runtime as route
from ai_karen_engine.core.runtime.conversation_runtime_gateway import ConversationSnapshot
from ai_karen_engine.services.database.repositories.conversation_repository import (
    Conversation, Message, canonical_message_digest,
)

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER = "11111111-1111-1111-1111-111111111111"
THREAD = "44444444-4444-4444-8444-444444444444"
ASSISTANT = "22222222-2222-5222-8222-222222222222"
REQUEST = "33333333-3333-4333-8333-333333333333"
SNAPSHOT_SESSION = object()


def snapshot(*, rich=False):
    return ConversationSnapshot(
        conversation=Conversation(id=THREAD, user_id=USER, tenant_id=TENANT),
        messages=(
            Message(id="user-1", conversation_id=THREAD, tenant_id=TENANT,
                    role="user", content="hello", metadata={}),
            Message(
                id=ASSISTANT, conversation_id=THREAD, tenant_id=TENANT,
                role="assistant", content="canonical answer",
                metadata={
                    **({
                        "source": "chat_runtime",
                        "request_id": REQUEST,
                        "requested_model": "model-selected",
                        "actual_provider": "local",
                        "actual_model": "model-observed",
                        "response_source": "local_inference",
                    } if rich else {}),
                    "secret_debug_field": "never expose",
                },
            ),
        ),
    )


class RecoveryLedger:
    async def read_recovery_run(self, **kwargs):
        assert kwargs == {
            "tenant_id": TENANT, "user_id": USER, "conversation_id": THREAD,
            "db_session": SNAPSHOT_SESSION,
        }
        return None


@pytest.fixture
def replay_on(monkeypatch):
    from ai_karen_engine.core.runtime import conversation_runtime_gateway

    @asynccontextmanager
    async def snapshot_scope(tenant_id, *, user_id, read_only_snapshot):
        assert tenant_id == TENANT and user_id == USER and read_only_snapshot is True
        yield SNAPSHOT_SESSION

    monkeypatch.setattr(conversation_runtime_gateway, "async_transaction_scope", snapshot_scope)
    monkeypatch.setattr(route, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
        ),
    ))


@pytest.mark.asyncio
async def test_backend_governed_history_uses_canonical_owner_and_ledger_only(
    monkeypatch, replay_on,
):
    calls = []

    class Owned:
        async def get_owned_snapshot(self, ctx, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            calls.append(("owned", ctx.tenant_id, ctx.user_id, ctx.conversation_id, message_limit))
            return snapshot(rich=True)

    class Attestation(RecoveryLedger):
        async def read_recovery_run(self, **kwargs):
            await super().read_recovery_run(**kwargs)
            return {"runId": "interrupted-run", "submissionId": "original-turn",
                    "status": "interrupted"}

        async def completed_replay_attestations(self, **kwargs):
            calls.append(("attested", kwargs))
            saved = snapshot(rich=True).messages[1]
            return {ASSISTANT: (REQUEST, canonical_message_digest(saved))}

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        lambda: Owned(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", Attestation)

    result = await route.get_ag_ui_owned_history(
        thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
    )
    assert result.status_code == 200
    assert result.headers["cache-control"] == "private, no-store"
    import json
    body = json.loads(result.body)
    assert body["threadId"] == THREAD
    assert body["owner_user_id"] == USER
    assert body["owner_tenant_id"] == TENANT
    assert body["recovery_run"] == {
        "runId": "interrupted-run", "submissionId": "original-turn", "status": "interrupted",
    }
    assert [e["name"] for e in body["replayEvents"]] == [
        "karen.execution_receipt.v1",
    ]
    assert body["replayEvents"][0]["messageId"] == ASSISTANT
    assert body["replayEvents"][0]["value"]["runtime_request_id"] == REQUEST
    assert "never expose" not in str(body)
    assert calls[0] == ("owned", TENANT, USER, THREAD, 501)
    assert calls[1] == ("attested", {
        "tenant_id": TENANT, "user_id": USER, "conversation_id": THREAD,
            "db_session": SNAPSHOT_SESSION,
    })


@pytest.mark.asyncio
async def test_owned_text_continuation_is_explicit_and_requires_completed_run_digest(
    monkeypatch, replay_on,
):
    import json

    original = snapshot(rich=True)
    original.messages[1].metadata.update({
        "attachments": [{"name": "private.pdf"}],
        "citations": [{"url": "https://hidden.example.invalid"}],
        "structured_content": {"future_surface": {"private": True}},
    })
    recorded_digest = canonical_message_digest(original.messages[1])

    class Owned:
        async def get_owned_snapshot(self, context, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            assert context.tenant_id == TENANT
            assert context.user_id == USER
            assert message_limit == 501
            return original

        async def get_owned_recent_snapshot(self, context, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            assert context.tenant_id == TENANT
            assert context.user_id == USER
            assert message_limit == 501
            return original

    class Attestation(RecoveryLedger):
        async def completed_replay_attestations(self, **kwargs):
            assert kwargs == {
                "tenant_id": TENANT, "user_id": USER, "conversation_id": THREAD,
            "db_session": SNAPSHOT_SESSION,
            }
            return {ASSISTANT: (REQUEST, recorded_digest)}

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        lambda: Owned(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", Attestation)

    with pytest.raises(HTTPException) as default_failure:
        await route.get_ag_ui_owned_history(
            thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
        )
    assert default_failure.value.status_code == 409
    assert default_failure.value.headers is not None
    assert default_failure.value.headers["X-Karen-History-Replay-Reason"] == "unsupported_rich_history"
    assert default_failure.value.headers["X-Correlation-Id"]

    response = await route.get_ag_ui_owned_history(
        thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
        view="text_continuation",
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = json.loads(response.body)
    assert body["continuation_authorized"] is True
    assert body["text_only"] is True
    assert body["replayEvents"] == []
    assert body["omitted_rich_message_count"] == 1
    assert body["history_window_has_older"] is False
    assert body["history_window_message_limit"] == 500
    assert body["messages"][-1] == {
        "id": ASSISTANT, "role": "assistant", "content": "canonical answer",
    }
    for secret in ("private.pdf", "hidden.example.invalid",
                   "future_surface", "never expose"):
        assert secret not in str(body)

    original.messages[1].content = "Modified historical answer"
    with pytest.raises(HTTPException) as tampered:
        await route.get_ag_ui_owned_history(
            thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
            view="text_continuation",
        )
    assert tampered.value.status_code == 409
    assert tampered.value.headers is not None
    assert tampered.value.headers["X-Karen-History-Replay-Reason"] == "modified_attested_message"


@pytest.mark.asyncio
async def test_long_original_thread_continuation_reads_only_newest_500_attested_messages(
    monkeypatch, replay_on,
):
    import json

    full = [
        Message(
            id=f"m-{index}", conversation_id=THREAD, tenant_id=TENANT,
            role="assistant" if index % 2 else "user",
            content=f"Saved message {index}", metadata={},
        )
        for index in range(1004)
    ]
    # Metadata with a run receipt requires exact canonical digest; older
    # entries outside the recent window are never passed to UI projection.
    last = full[-1]
    last.metadata.update({
        "source": "chat_runtime", "request_id": REQUEST,
        "actual_provider": "local", "actual_model": "real-local",
        "response_source": "local_inference",
        "attachments": [{"name": "opaque-old-card"}],
    })
    recorded_digest = canonical_message_digest(last)
    latest = ConversationSnapshot(
        conversation=Conversation(id=THREAD, user_id=USER, tenant_id=TENANT),
        messages=tuple(full[-501:]),
    )

    class Owned:
        async def get_owned_recent_snapshot(self, context, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            assert context.tenant_id == TENANT and context.user_id == USER
            assert message_limit == 501
            return latest

        async def get_owned_snapshot(self, context, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            raise AssertionError("Text continuation must not fetch the oldest page")

    class Attestation(RecoveryLedger):
        async def completed_replay_attestations(self, **kwargs):
            return {last.id: (REQUEST, recorded_digest)}

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        lambda: Owned(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", Attestation)
    response = await route.get_ag_ui_owned_history(
        thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
        view="text_continuation",
    )
    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["continuation_authorized"] is True
    assert body["text_only"] is True
    assert body["history_window_has_older"] is True
    assert body["history_window_message_limit"] == 500
    assert len(body["messages"]) == 500
    assert body["messages"][0]["id"] == "m-504"
    assert body["messages"][-1]["id"] == "m-1003"
    assert body["replayEvents"] == []
    assert "Saved message 0" not in str(body)
    assert "opaque-old-card" not in str(body)

    last.content = "Unauthorized modification"
    with pytest.raises(HTTPException) as denied:
        await route.get_ag_ui_owned_history(
            thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
            view="text_continuation",
        )
    assert denied.value.status_code == 409


@pytest.mark.asyncio
async def test_first_prompt_verified_direct_capability_surface_returns_200_not_409(
    monkeypatch, replay_on,
):
    """Real owned-history HTTP projection must accept the canonical first UI."""
    import json

    envelope = {
        "schema_version": 1,
        "presentation_id": "first-time",
        "component_type": "time.observation",
        "evidence_ref": REQUEST + ":time-query",
        "data": {"formatted": "10:42 PM", "timezone": "America/Detroit"},
    }
    original = snapshot(rich=True)
    original.messages[1].metadata.update({
        "structured_content": {
            "formatted": "10:42 PM", "timezone": "America/Detroit",
            "presentation": envelope,
        },
        "verified_presentations_v1": [envelope],
    })

    class Owned:
        async def get_owned_snapshot(self, context, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            assert context.tenant_id == TENANT and context.user_id == USER
            assert message_limit == 501
            return original

    class Attestation(RecoveryLedger):
        async def completed_replay_attestations(self, **kwargs):
            return {ASSISTANT: (
                REQUEST, canonical_message_digest(original.messages[1]),
            )}

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        lambda: Owned(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", Attestation)
    result = await route.get_ag_ui_owned_history(
        thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
    )
    assert result.status_code == 200
    body = json.loads(result.body)
    assert [event["name"] for event in body["replayEvents"]] == [
        "karen.presentation.v1", "karen.execution_receipt.v1",
    ]
    assert body["replayEvents"][0]["messageId"] == ASSISTANT
    assert body["replayEvents"][0]["value"] == envelope
    assert "structured_content" not in str(body)
    assert "never expose" not in str(body)


@pytest.mark.asyncio
async def test_governed_history_refuses_foreign_conversation_and_skips_attestation(
    monkeypatch, replay_on,
):
    calls = []

    class Forbidden:
        async def get_owned_snapshot(self, ctx, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            raise PermissionError("conversation_user_mismatch")

    class NoLedger:
        def __init__(self):
            calls.append("created")

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        lambda: Forbidden(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", NoLedger)
    with pytest.raises(HTTPException) as error:
        await route.get_ag_ui_owned_history(
            thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
        )
    assert error.value.status_code == 404
    assert calls == []


@pytest.mark.asyncio
async def test_unknown_or_unattested_rich_history_refuses_entire_snapshot(
    monkeypatch, replay_on, caplog,
):
    class Owned:
        async def get_owned_snapshot(self, ctx, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            return snapshot(rich=True)

    class NoAttestation(RecoveryLedger):
        async def completed_replay_attestations(self, **kwargs):
            return {}

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        lambda: Owned(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", NoAttestation)
    with pytest.raises(HTTPException) as error:
        await route.get_ag_ui_owned_history(
            thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
        )
    assert error.value.status_code == 409
    assert error.value.detail == "Complete governed replay is unavailable"
    assert error.value.headers is not None
    assert error.value.headers["X-Karen-History-Replay-Reason"] == "unattested_runtime_metadata"
    assert error.value.headers["X-Correlation-Id"]
    rejected = [
        record for record in caplog.records
        if record.message == "governed_history_replay_rejected"
    ]
    assert len(rejected) == 1
    assert rejected[0].reason_code == "unattested_runtime_metadata"
    assert rejected[0].failure_class == "governed_history_replay"
    assert rejected[0].correlation_id
    assert "secret_debug_field" not in caplog.text
    assert "canonical answer" not in caplog.text


@pytest.mark.asyncio
async def test_governed_history_allows_brand_new_empty_owned_conversation(
    monkeypatch, replay_on,
):
    from ai_karen_engine.core.runtime import conversation_runtime_gateway

    class Owned:
        async def get_owned_snapshot(self, ctx, *, message_limit, db_session):
            assert db_session is SNAPSHOT_SESSION
            assert message_limit == 501
            return ConversationSnapshot(
                conversation=Conversation(
                    id=THREAD, user_id=USER, tenant_id=TENANT,
                ),
                messages=(),
            )

    class NoRuns(RecoveryLedger):
        async def completed_replay_attestations(self, **kwargs):
            return {}

    monkeypatch.setattr(
        conversation_runtime_gateway,
        "get_conversation_runtime_gateway",
        lambda: Owned(),
    )
    monkeypatch.setattr(route, "SqlChatRunRepository", NoRuns)
    response = await route.get_ag_ui_owned_history(
        thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
    )
    assert response.status_code == 200
    import json

    body = json.loads(response.body)
    assert body["messages"] == []
    assert body["replayEvents"] == []
    assert body["replay_only"] is True


@pytest.mark.asyncio
async def test_feature_gate_and_malformed_thread_denied_before_history_lookup(
    monkeypatch,
):
    calls = []

    class NoGateway:
        def __init__(self):
            calls.append("unwanted")

    from ai_karen_engine.core.runtime import conversation_runtime_gateway
    monkeypatch.setattr(
        conversation_runtime_gateway, "get_conversation_runtime_gateway",
        NoGateway,
    )
    monkeypatch.setattr(route, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=False,
        ),
    ))
    with pytest.raises(HTTPException) as disabled:
        await route.get_ag_ui_owned_history(
            thread_id=THREAD, user={"user_id": USER, "tenant_id": TENANT},
        )
    assert disabled.value.status_code == 404
    monkeypatch.setattr(route, "get_runtime_settings", lambda: SimpleNamespace(
        features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
        ),
    ))
    with pytest.raises(HTTPException) as malformed:
        await route.get_ag_ui_owned_history(
            thread_id="not-a-uuid", user={"user_id": USER, "tenant_id": TENANT},
        )
    assert malformed.value.status_code == 422
    assert calls == []


@pytest.mark.parametrize("save", [False, True])
def test_standalone_history_requires_exact_completed_run_attestation(save):
    from ai_karen_engine.core.runtime.owned_history_projection import (
        project_owned_history, UnreplayableHistory,
    )
    snap = snapshot()
    message = snap.messages[1]
    key = "standalone_task_save_receipt" if save else "standalone_task_proposal"
    status = "saved" if save else "awaiting_confirmation"
    capability = "automation.task.save" if save else "automation.task.propose"
    stamp = "2026-12-03T12:00:00+00:00"
    value = (
        {"task_id": "task_" + "a" * 32, "task_name": "Inspect tools",
         "agent": "researcher", "persisted_at": stamp, "status": status, "replayed": False}
        if save else {"purpose": "Inspect tools", "primary_agent": "researcher",
                      "acceptance_criteria": "", "expires_at": stamp, "status": status, "persisted": False}
    )
    message.metadata.update({
        "source": "chat_runtime", "request_id": REQUEST, "runtime_engine": "direct_capability",
        "response_source": "standalone_task_save" if save else key,
        "capability_executor": capability,
        "structured_content": {"status": status, "required_capability": capability, key: value},
    })
    attested = {ASSISTANT: (REQUEST, canonical_message_digest(message))}
    assert project_owned_history(snap, attestations=attested)["replayEvents"] == [
        {"type": "CUSTOM", "name": f"karen.{key}.v1", "messageId": ASSISTANT, "value": value},
    ]
    with pytest.raises(UnreplayableHistory, match="unattested_runtime_metadata"):
        project_owned_history(snap, attestations={})
    message.metadata["structured_content"][key] = {**value, "agent" if save else "primary_agent": "other"}
    with pytest.raises(UnreplayableHistory, match="modified_attested_message"):
        project_owned_history(snap, attestations=attested)
