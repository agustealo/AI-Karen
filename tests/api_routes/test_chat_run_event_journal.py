"""CK-07E0: observed-only event cursor fencing, replay and SSE contract."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_karen_engine.api_routes.chat import runtime as ingress
from ai_karen_engine.core.runtime.chat_runtime_contract import (
    ChatStreamChunk, ChatStreamEventType,
)
from ai_karen_engine.persistence.repositories import chat_run_repository as repository

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OWNER = "11111111-1111-1111-1111-111111111111"
THREAD = "44444444-4444-4444-8444-444444444444"
RUN_ID = "run_cursor"


def lease() -> repository.ChatRunLease:
    return repository.ChatRunLease(
        execution_id=str(uuid.uuid4()), lease_token=str(uuid.uuid4()),
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
        transport_run_id=RUN_ID,
        request_id="request-cursor", correlation_id="trace-cursor",
    )


class Transaction:
    def __init__(self, *, status="running", cursor=0, stored=None, terminal_recorded=True):
        self.status = status
        self.terminal_recorded = terminal_recorded
        self.stored = list(stored or [])
        self.cursor = max([cursor, *(int(item["event_seq"]) for item in self.stored)])
        self.queries = []
        self.params = []
        self.committed = False

    async def execute(self, statement, params):
        sql = str(statement)
        self.queries.append(sql)
        self.params.append(params)
        if "FOR UPDATE" in sql:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: {
                    "status": self.status,
                    "lease_token": params.get("token") if self.status in {"running", "cancelling"} else None,
                    "lease_expires_at": "future" if self.status in {"running", "cancelling"} else None,
                    "cancel_requested_at": None,
                    "terminal_at": "terminal" if self.status in {
                        "completed", "cancelled", "failed", "orphaned"
                    } else None,
                    "assistant_message_id": str(uuid.uuid4()),
                    "assistant_message_digest": "a" * 64,
                },
            ))
        if "FOR SHARE" in sql:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: {
                    "execution_id": params.get("execution", "33333333-3333-4333-8333-333333333333"),
                    "status": self.status,
                    "lease_expires_at": "future",
                    "terminal_at": (
                        "committed"
                        if self.terminal_recorded and self.status in {
                            "completed", "failed", "cancelled", "orphaned",
                        }
                        else None
                    ),
                },
            ))
        if "AS starts" in sql and "AS ends" in sql:
            events = [
                entry["event_payload"] for entry in self.stored
                if entry["event_payload"].get("messageId") == params["message_id"]
            ]
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: {
                "starts": sum(e["type"] == "TEXT_MESSAGE_START" and e.get("role") == "assistant" for e in events),
                "ends": sum(e["type"] == "TEXT_MESSAGE_END" for e in events),
            }))
        if "COALESCE(MAX(event_seq)" in sql:
            terminals = [
                entry for entry in self.stored
                if entry["event_payload"]["type"] in {"RUN_FINISHED", "RUN_ERROR"}
            ]
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one=lambda: {
                    "last_seq": self.cursor,
                    "bytes": 0,
                    "recorded_count": len(self.stored),
                    "terminal_count": len(terminals),
                    "terminal_type": (
                        min(item["event_payload"]["type"] for item in terminals)
                        if terminals else None
                    ),
                    "terminal_seq": (
                        max(int(item["event_seq"]) for item in terminals)
                        if terminals else None
                    ),
                },
            ))
        if "SELECT event_seq, event_payload" in sql:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                all=lambda: [
                    entry for entry in self.stored
                    if int(entry["event_seq"]) > params["after"]
                ][:params["limit"]],
            ))
        if "INSERT INTO public.runtime_chat_run_events" in sql:
            self.cursor = params["seq"]
            self.stored.append({
                "event_seq": self.cursor,
                "event_payload": json.loads(params["event_payload"]),
            })
            return SimpleNamespace(scalar_one_or_none=lambda: self.cursor)
        if "SELECT 1" in sql:
            return SimpleNamespace(scalar_one_or_none=lambda: (
                1 if self.status == "running" else None
            ))
        raise AssertionError("Unexpected SQL: " + sql)

    @asynccontextmanager
    async def scope(self, tenant, *, user_id):
        assert tenant == TENANT and user_id == OWNER
        yield self
        self.committed = True


def scoped(monkeypatch, tx: Transaction):
    monkeypatch.setattr(repository, "async_transaction_scope", tx.scope)


@pytest.mark.asyncio
async def test_serialized_append_preserves_owner_fence_and_monotonic_cursor(monkeypatch):
    tx = Transaction()
    scoped(monkeypatch, tx)
    owned = lease()
    repo = repository.SqlChatRunRepository()
    assert await repo.append_projected_event(
        owned, event={"type": "RUN_STARTED", "threadId": THREAD, "runId": RUN_ID},
    ) == 1
    assert await repo.append_projected_event(
        owned, event={"type": "TEXT_MESSAGE_CONTENT", "messageId": "assistant-test",
                      "delta": "observed, not synthesized"},
    ) == 2
    assert tx.committed
    assert all("FOR UPDATE" in tx.queries[i] for i in (0, 4))
    insert_params = [
        args for sql, args in zip(tx.queries, tx.params)
        if "INSERT INTO public.runtime_chat_run_events" in sql
    ]
    assert [p["seq"] for p in insert_params] == [1, 2]
    assert all(p["execution"] == owned.execution_id for p in insert_params)
    assert all(p["tenant"] == TENANT and p["owner"] == OWNER for p in insert_params)


@pytest.mark.asyncio
async def test_repository_accepts_source_free_withheld_code_marker_and_rejects_unknown_custom(monkeypatch):
    """The real journal allowlist must accept the marker, not only a mocked append."""
    tx = Transaction()
    scoped(monkeypatch, tx)
    owned = lease()
    repo = repository.SqlChatRunRepository()
    withheld = {
        "type": "CUSTOM",
        "name": "karen.presentation.withheld.v1",
        "value": {"reason": "revocable_code_not_replayable"},
    }
    assert await repo.append_projected_event(owned, event=withheld) == 1
    writes = [
        params for sql, params in zip(tx.queries, tx.params)
        if "INSERT INTO public.runtime_chat_run_events" in sql
    ]
    assert len(writes) == 1
    encoded = writes[0]["event_payload"]
    assert json.loads(encoded) == withheld
    assert "print(" not in encoded
    with pytest.raises(ValueError, match="unsupported_chat_projection_custom_event"):
        await repo.append_projected_event(owned, event={
            "type": "CUSTOM",
            "name": "karen.presentation.withheld.untrusted",
            "value": {"reason": "revocable_code_not_replayable"},
        })
    assert len([
        sql for sql in tx.queries
        if "INSERT INTO public.runtime_chat_run_events" in sql
    ]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        {"component_type": "code.artifact", "data": {"source": "print('secret')"}},
        {"items": [
            {"component_type": "chart.bar", "data": {"labels": ["safe"]}},
            {"value": {"component_type": "code.artifact",
                       "data": {"source": "print('secret')"}}},
        ]},
        {"items": [{"children": [{"component_type": "code.artifact",
                                    "data": {"source": "print('secret')"}}]}]},
    ],
)
async def test_repository_rejects_direct_revocable_code_before_any_sql(
    monkeypatch, value,
):
    """A direct journal caller cannot bypass the coordinator's source scrub."""
    tx = Transaction()
    scoped(monkeypatch, tx)
    event = {
        "type": "CUSTOM",
        "name": "karen.presentation.v1",
        "value": value,
    }
    with pytest.raises(
        ValueError, match="chat_projection_revocable_code_not_durable",
    ):
        await repository.SqlChatRunRepository().append_projected_event(
            lease(), event=event,
        )
    assert tx.queries == []


@pytest.mark.asyncio
async def test_repository_rejects_top_level_legacy_source_extension_before_sql(
    monkeypatch,
):
    """Direct writes must not hide a code artifact outside presentation value."""
    tx = Transaction()
    scoped(monkeypatch, tx)
    event = {
        "type": "CUSTOM",
        "name": "karen.presentation.v1",
        "value": {
            "component_type": "data.table",
            "data": {"rows": []},
        },
        "extension": {
            "metadata": {
                "component_type": "code.artifact",
                "data": {"source": "print('secret')"},
            },
        },
    }
    with pytest.raises(
        ValueError, match="chat_projection_revocable_code_not_durable",
    ):
        await repository.SqlChatRunRepository().append_projected_event(
            lease(), event=event,
        )
    assert tx.queries == []


@pytest.mark.asyncio
async def test_repository_allows_non_code_presentation_from_direct_caller(
    monkeypatch,
):
    """The durable code fence must not block an ordinary safe presentation."""
    tx = Transaction()
    scoped(monkeypatch, tx)
    event = {
        "type": "CUSTOM",
        "name": "karen.presentation.v1",
        "value": {
            "component_type": "data.table",
            "data": {"rows": [{"name": "non-code observation"}]},
        },
    }
    assert await repository.SqlChatRunRepository().append_projected_event(
        lease(), event=event,
    ) == 1
    writes = [
        params for sql, params in zip(tx.queries, tx.params)
        if "INSERT INTO public.runtime_chat_run_events" in sql
    ]
    assert len(writes) == 1
    assert json.loads(writes[0]["event_payload"]) == event


@pytest.mark.asyncio
async def test_stop_or_expired_fence_refuses_further_projected_tokens(monkeypatch):
    tx = Transaction(status="cancelling")
    scoped(monkeypatch, tx)
    with pytest.raises(ValueError, match="not_active"):
        await repository.SqlChatRunRepository().append_projected_event(
            lease(), event={"type": "TEXT_MESSAGE_CONTENT",
                            "messageId": "a", "delta": "should not be seen"},
        )
    assert not any("INSERT INTO public.runtime_chat_run_events" in s for s in tx.queries)


@pytest.mark.asyncio
async def test_atomic_completed_status_accepts_only_verifiable_final_envelope(monkeypatch):
    tx = Transaction(status="completed")
    scoped(monkeypatch, tx)
    owned = lease()
    repo = repository.SqlChatRunRepository()
    assert await repo.append_projected_event(
        owned, event={"type": "TEXT_MESSAGE_END", "messageId": "assistant-run_cursor"},
    ) == 1
    assert await repo.append_projected_event(
        owned, event={"type": "CUSTOM", "name": "karen.execution_receipt.v1",
                      "value": {"actual_model": "observed"}},
    ) == 2
    assert await repo.append_projected_event(
        owned, event={"type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID},
    ) == 3
    with pytest.raises(ValueError, match="not_active"):
        await repo.append_projected_event(
            owned, event={"type": "TEXT_MESSAGE_CONTENT",
                          "messageId": "a", "delta": "late token"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "cancelled"])
async def test_failed_terminal_can_close_only_observed_assistant_message(monkeypatch, status):
    tx = Transaction()
    scoped(monkeypatch, tx)
    owned = lease()
    repo = repository.SqlChatRunRepository()
    message_id = "assistant-" + RUN_ID
    end = {"type": "TEXT_MESSAGE_END", "messageId": message_id}
    tx.status = status
    with pytest.raises(ValueError, match="not_active"):
        await repo.append_projected_event(owned, event=end)
    tx.status = "running"
    await repo.append_projected_event(
        owned, event={"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"},
    )
    await repo.append_projected_event(
        owned, event={"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": "partial"},
    )
    tx.status = status
    for event in (
        {**end, "messageId": "foreign"},
        {**end, "delta": "late"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": "late"},
        {"type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID},
    ):
        with pytest.raises(ValueError, match="not_active"):
            await repo.append_projected_event(owned, event=event)
    assert await repo.append_projected_event(owned, event=end) == 3
    with pytest.raises(ValueError, match="not_active"):
        await repo.append_projected_event(owned, event=end)
    assert await repo.append_projected_event(
        owned, event={"type": "RUN_ERROR", "message": "failed", "code": "CHAT_GENERATION_FAILED"},
    ) == 4
    assert [e["event_payload"]["type"] for e in tx.stored] == [
        "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "RUN_ERROR",
    ]


@pytest.mark.asyncio
async def test_partial_runtime_failure_retains_original_journal_error_code(monkeypatch):
    from ai_karen_engine.core.runtime.chat_run_lifecycle import ChatRunCoordinator

    tx = Transaction()
    scoped(monkeypatch, tx)
    owned = lease()

    class Ledger(repository.SqlChatRunRepository):
        async def cancel_requested(self, lease):
            return False

        async def finish(self, lease, *, status, error_code):
            assert status == "failed" and error_code == "CHAT_GENERATION_FAILED"
            tx.status = status
            return True

    coordinator = ChatRunCoordinator(Ledger())

    class Runtime:
        async def execute_stream(self, request):
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT, content="partial",
                correlation_id=owned.correlation_id,
            )
            yield ChatStreamChunk(
                type=ChatStreamEventType.ERROR, content="Generation failed.",
                correlation_id=owned.correlation_id,
                metadata={"error_code": "CHAT_GENERATION_FAILED"},
            )

    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=True,
        )),
    )
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: coordinator)
    monkeypatch.setattr(ingress, "get_chat_runtime", lambda: Runtime())
    request = ingress._stream_execution_request(
        request=ingress.ChatStreamRequest(
            message="hi", session_id=THREAD, conversation_id=THREAD,
        ),
        user={"user_id": OWNER, "tenant_id": TENANT},
        session_id=THREAD, correlation_id=owned.correlation_id,
        response_id=owned.request_id,
    )
    stream = "".join([
        part async for part in ingress._ag_ui_sse(
            request, thread_id=THREAD, run_id=RUN_ID, run_lease=owned,
        )
    ])
    assert tx.status == "failed"
    assert [e["event_payload"]["type"] for e in tx.stored] == [
        "RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END", "RUN_ERROR",
    ]
    assert tx.stored[-1]["event_payload"]["code"] == "CHAT_GENERATION_FAILED"
    assert "CHAT_EVENT_JOURNAL_UNAVAILABLE" not in stream
    assert "RUN_FINISHED" not in stream
    assert [line for line in stream.splitlines() if line.startswith("id: ")] == [
        f"id: {i}" for i in range(1, 6)
    ]


@pytest.mark.asyncio
async def test_untrusted_event_types_and_unbounded_fields_fail_before_sql(monkeypatch):
    tx = Transaction()
    scoped(monkeypatch, tx)
    cases = [
        {"type": "RUN_FINISHED", "threadId": "foreign", "runId": RUN_ID},
        {"type": "CUSTOM", "name": "karen.admin_action",
         "value": {"tools": ["execute"]}},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "a" * 33000},
        {"type": "TOOL_CALL_START", "toolCallId": "forged", "token": float("nan")},
    ]
    for case in cases:
        with pytest.raises(ValueError):
            await repository.SqlChatRunRepository().append_projected_event(
                lease(), event=case,
            )
    assert tx.queries == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        {"type": "RUN_ERROR", "runId": "foreign-run", "message": "failed"},
        {"type": "RUN_ERROR", "threadId": "foreign-thread", "message": "failed"},
        {"type": "TEXT_MESSAGE_CONTENT", "runId": "foreign-run", "delta": "unowned"},
        {"type": "TEXT_MESSAGE_CONTENT", "threadId": "foreign-thread", "delta": "unowned"},
        {"type": "CUSTOM", "name": "karen.status", "runId": "foreign-run",
         "value": {"state": "running"}},
        {"type": "TOOL_CALL_START", "threadId": "foreign-thread",
         "toolCallId": "unowned"},
        {"type": "RUN_STARTED", "threadId": THREAD},
        {"type": "RUN_FINISHED", "runId": RUN_ID},
    ],
)
async def test_projected_event_rejects_foreign_or_incomplete_run_identity_before_sql(
    monkeypatch, event,
):
    """Even nonterminal observations cannot carry a foreign top-level run."""
    tx = Transaction()
    scoped(monkeypatch, tx)
    with pytest.raises(ValueError, match="chat_projection_identity_mismatch"):
        await repository.SqlChatRunRepository().append_projected_event(
            lease(), event=event,
        )
    assert tx.queries == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "event"),
    [
        ("running", {"type": "RUN_STARTED", "threadId": THREAD, "runId": RUN_ID}),
        ("running", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "owned",
                     "delta": "hello"}),
        ("running", {"type": "TEXT_MESSAGE_CONTENT", "threadId": THREAD,
                     "runId": RUN_ID, "messageId": "owned", "delta": "hello"}),
        ("failed", {"type": "RUN_ERROR", "message": "verified failure"}),
        ("failed", {"type": "RUN_ERROR", "threadId": THREAD, "runId": RUN_ID,
                    "message": "verified failure"}),
    ],
)
async def test_projected_event_retains_valid_optional_scoped_identity(
    monkeypatch, status, event,
):
    """Optional IDs may be absent, but present IDs must remain scoped."""
    tx = Transaction(status=status)
    scoped(monkeypatch, tx)
    assert await repository.SqlChatRunRepository().append_projected_event(
        lease(), event=event,
    ) == 1
    writes = [
        params for sql, params in zip(tx.queries, tx.params)
        if "INSERT INTO public.runtime_chat_run_events" in sql
    ]
    assert len(writes) == 1
    assert writes[0]["tenant"] == TENANT
    assert writes[0]["owner"] == OWNER
    assert writes[0]["conversation"] == THREAD




@pytest.mark.asyncio
@pytest.mark.parametrize(
    "late_event",
    [
        {"type": "TEXT_MESSAGE_END", "messageId": "assistant-run_cursor"},
        {"type": "CUSTOM", "name": "karen.execution_receipt.v1",
         "value": {"actual_model": "observed"}},
        {"type": "CUSTOM", "name": "karen.response_integrity.v1",
         "value": {"status": "verified"}},
    ],
)
async def test_committed_journal_terminal_rejects_late_final_envelope(
    monkeypatch, late_event,
):
    """A completed transcript never permits new observations after RUN_FINISHED."""
    tx = Transaction(status="completed")
    scoped(monkeypatch, tx)
    repo = repository.SqlChatRunRepository()
    owned = lease()
    assert await repo.append_projected_event(
        owned, event={"type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID},
    ) == 1
    with pytest.raises(ValueError, match="chat_projection_post_terminal_event"):
        await repo.append_projected_event(owned, event=late_event)
    assert [item["event_payload"]["type"] for item in tx.stored] == ["RUN_FINISHED"]


@pytest.mark.asyncio
async def test_duplicate_journal_terminal_fails_under_serialized_run_lock(monkeypatch):
    tx = Transaction(status="completed")
    scoped(monkeypatch, tx)
    repo = repository.SqlChatRunRepository()
    owned = lease()
    event = {"type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID}
    await repo.append_projected_event(owned, event=event)
    with pytest.raises(ValueError, match="chat_projection_terminal_already_recorded"):
        await repo.append_projected_event(owned, event=event)
    assert len(tx.stored) == 1
    assert sum("FOR UPDATE" in sql for sql in tx.queries) == 2


@pytest.mark.asyncio
async def test_paged_event_read_marks_expired_lease_interrupted_without_success(monkeypatch):
    tx = Transaction(status="running", stored=[
        *[
            {"event_seq": seq, "event_payload": {
                "type": "TEXT_MESSAGE_CONTENT",
                "messageId": "a", "delta": f"prior {seq}",
            }} for seq in range(1, 8)
        ],
        {"event_seq": 8, "event_payload": {"type": "TEXT_MESSAGE_CONTENT",
                                         "messageId": "a", "delta": "observed"}},
        {"event_seq": 9, "event_payload": {"type": "TEXT_MESSAGE_END",
                                         "messageId": "a"}},
        {"event_seq": 10, "event_payload": {"type": "TEXT_MESSAGE_CONTENT",
                                          "messageId": "a", "delta": "more observed"}},
    ])
    # Our fake clock returns no active lease when the live run is expired.
    original_execute = tx.execute

    async def expired_execute(statement, params):
        if "lease_expires_at > clock_timestamp()" in str(statement):
            return SimpleNamespace(scalar_one_or_none=lambda: None)
        return await original_execute(statement, params)

    tx.execute = expired_execute
    scoped(monkeypatch, tx)
    result = await repository.SqlChatRunRepository().read_projected_events(
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
        transport_run_id=RUN_ID, after=7, limit=2,
    )
    assert result["runStatus"] == "interrupted"
    assert result["terminalConfirmed"] is False
    assert result["journalTerminalObserved"] is False
    assert result["continuationAvailable"] is False
    assert result["nextCursor"] == 9
    assert result["hasMore"] is True
    assert [p["seq"] for p in result["events"]] == [8, 9]
    assert all(p["event"]["type"] != "RESUME_EXECUTION" for p in result["events"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal_status",
    ["completed", "failed", "cancelled", "orphaned"],
)
async def test_journal_replay_rejects_terminal_status_without_durable_marker(
    monkeypatch, terminal_status,
):
    """A row label alone must not become a verified terminal on reconnect."""
    tx = Transaction(status=terminal_status, terminal_recorded=False)
    scoped(monkeypatch, tx)

    with pytest.raises(RuntimeError, match="unverified_chat_run_terminal"):
        await repository.SqlChatRunRepository().read_projected_events(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            transport_run_id=RUN_ID,
        )
    assert not any(
        "SELECT event_seq, event_payload" in statement
        for statement in tx.queries
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal_status",
    ["completed", "failed", "cancelled", "orphaned"],
)
async def test_journal_replay_distinguishes_durable_terminal_from_observed_event(
    monkeypatch, terminal_status,
):
    """Committed run truth is valid without inventing journal observations."""
    tx = Transaction(status=terminal_status, terminal_recorded=True)
    scoped(monkeypatch, tx)

    result = await repository.SqlChatRunRepository().read_projected_events(
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
        transport_run_id=RUN_ID,
    )

    assert result["runStatus"] == terminal_status
    assert result["terminalConfirmed"] is True
    assert result["journalTerminalObserved"] is False
    assert result["events"] == []
    assert result["continuationAvailable"] is False


@pytest.mark.asyncio
async def test_journal_replay_rejects_unrecognized_status_before_reading_events(
    monkeypatch,
):
    tx = Transaction(status="unknown")
    scoped(monkeypatch, tx)

    with pytest.raises(RuntimeError, match="unrecognized_chat_run_status"):
        await repository.SqlChatRunRepository().read_projected_events(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            transport_run_id=RUN_ID,
        )
    assert not any(
        "SELECT event_seq, event_payload" in statement
        for statement in tx.queries
    )


@pytest.mark.asyncio
async def test_replay_rejects_cursor_ahead_of_committed_journal(monkeypatch):
    tx = Transaction(stored=[
        {"event_seq": 1, "event_payload": {
            "type": "RUN_STARTED", "threadId": THREAD, "runId": RUN_ID,
        }},
    ])
    scoped(monkeypatch, tx)
    with pytest.raises(ValueError, match="chat_projection_cursor_ahead_of_journal"):
        await repository.SqlChatRunRepository().read_projected_events(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            transport_run_id=RUN_ID, after=2,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [0, 3])
async def test_replay_rejects_missing_committed_sequence_in_page(monkeypatch, after):
    tx = Transaction(stored=[
        {"event_seq": 1, "event_payload": {
            "type": "RUN_STARTED", "threadId": THREAD, "runId": RUN_ID,
        }},
        {"event_seq": 3, "event_payload": {
            "type": "TEXT_MESSAGE_CONTENT", "delta": "lost event 2",
        }},
    ])
    scoped(monkeypatch, tx)
    with pytest.raises(RuntimeError, match="chat_projection_journal_sequence_gap"):
        await repository.SqlChatRunRepository().read_projected_events(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            transport_run_id=RUN_ID, after=after,
        )


@pytest.mark.asyncio
async def test_replay_detects_post_terminal_and_duplicate_terminal_rows(monkeypatch):
    finished = {"event_seq": 1, "event_payload": {
        "type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID,
    }}
    for bad in [
        {"event_seq": 2, "event_payload": {
            "type": "TEXT_MESSAGE_END", "messageId": "late",
        }},
        {"event_seq": 2, "event_payload": {
            "type": "RUN_ERROR", "message": "contradictory",
        }},
    ]:
        tx = Transaction(status="completed", stored=[finished, bad])
        scoped(monkeypatch, tx)
        with pytest.raises(RuntimeError, match="journal_(post_terminal_event|multiple_terminals)"):
            await repository.SqlChatRunRepository().read_projected_events(
                tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
                transport_run_id=RUN_ID,
            )


@pytest.mark.asyncio
async def test_replay_cursor_uses_only_committed_contiguous_page(monkeypatch):
    tx = Transaction(stored=[
        {"event_seq": seq, "event_payload": {
            "type": "TEXT_MESSAGE_CONTENT", "delta": str(seq),
        }} for seq in (1, 2, 3)
    ])
    scoped(monkeypatch, tx)
    repo = repository.SqlChatRunRepository()
    scope = {
        "tenant_id": TENANT, "user_id": OWNER, "conversation_id": THREAD,
        "transport_run_id": RUN_ID,
    }
    first = await repo.read_projected_events(**scope, after=0, limit=2)
    assert [event["seq"] for event in first["events"]] == [1, 2]
    assert first["nextCursor"] == 2
    assert first["hasMore"] is True
    second = await repo.read_projected_events(**scope, after=first["nextCursor"], limit=2)
    assert [event["seq"] for event in second["events"]] == [3]
    assert second["nextCursor"] == 3
    assert second["hasMore"] is False


@pytest.mark.asyncio
async def test_cursor_rejects_contradictory_terminal_journal_and_running_ledger(
    monkeypatch,
):
    tx = Transaction(status="running", stored=[
        {"event_seq": 1, "event_payload": {
            "type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID,
        }},
    ])
    scoped(monkeypatch, tx)
    with pytest.raises(RuntimeError, match="terminal_state_mismatch"):
        await repository.SqlChatRunRepository().read_projected_events(
            tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
            transport_run_id=RUN_ID,
        )


@pytest.mark.asyncio
async def test_scoped_cursor_missing_run_has_no_leakage(monkeypatch):
    tx = Transaction()

    async def missing(statement, params):
        if "FOR SHARE" in str(statement):
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one_or_none=lambda: None,
            ))
        raise AssertionError("No foreign run's events should be read")

    tx.execute = missing
    scoped(monkeypatch, tx)
    result = await repository.SqlChatRunRepository().read_projected_events(
        tenant_id=TENANT, user_id=OWNER, conversation_id=THREAD,
        transport_run_id="unknown", after=0, limit=50,
    )
    assert result is None


@pytest.mark.asyncio
async def test_sse_journal_failure_before_start_never_launches_model(monkeypatch):
    started = []
    failed = []
    recorded = []

    class Journal:
        async def append_observed_event(self, lease, event):
            recorded.append(event["type"])
            raise RuntimeError("postgres unavailable")

        async def fail_unstarted_event_journal(self, lease):
            failed.append(lease.execution_id)
            return True

    class Runtime:
        async def execute_stream(self, request):
            started.append(request)
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT, content="should not run",
                correlation_id=request.context.correlation_id,
            )

    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=True,
        )),
    )
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: Journal())
    monkeypatch.setattr(ingress, "get_chat_runtime", lambda: Runtime())
    owned = lease()
    request = ingress._stream_execution_request(
        request=ingress.ChatStreamRequest(
            message="hi", session_id=THREAD, conversation_id=THREAD,
        ),
        user={"user_id": OWNER, "tenant_id": TENANT},
        session_id=THREAD, correlation_id=owned.correlation_id,
        response_id=owned.request_id,
    )
    stream = "".join([
        piece async for piece in ingress._ag_ui_sse(
            request, thread_id=THREAD, run_id=RUN_ID, run_lease=owned,
        )
    ])
    assert started == []
    assert failed == [owned.execution_id]
    assert recorded == ["RUN_STARTED", "RUN_ERROR"]
    assert "RUN_ERROR" in stream
    assert "RUN_FINISHED" not in stream


@pytest.mark.asyncio
async def test_journal_enabled_runtime_exception_is_not_mislabelled_as_database_outage(
    monkeypatch,
):
    """Journal availability must not disguise a real runtime exception."""
    recorded = []

    class Journal:
        async def append_observed_event(self, owned, event):
            recorded.append(event["type"])
            return len(recorded)

        async def stream(self, chunks, *, lease):
            async for chunk in chunks:
                yield chunk

    class Runtime:
        async def execute_stream(self, request):
            raise RuntimeError("private provider transport failure")
            yield  # pragma: no cover - preserve async generator

    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True,
            enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=True,
        )),
    )
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: Journal())
    monkeypatch.setattr(ingress, "get_chat_runtime", lambda: Runtime())

    owned = lease()
    request = ingress._stream_execution_request(
        request=ingress.ChatStreamRequest(
            message="hi", session_id=THREAD, conversation_id=THREAD,
        ),
        user={"user_id": OWNER, "tenant_id": TENANT},
        session_id=THREAD,
        correlation_id=owned.correlation_id,
        response_id=owned.request_id,
    )
    frames = [
        frame async for frame in ingress._ag_ui_sse(
            request, thread_id=THREAD, run_id=RUN_ID, run_lease=owned,
        )
    ]
    assert recorded == ["RUN_STARTED", "RUN_ERROR"]
    assert all("private provider transport failure" not in frame for frame in frames)
    events = [
        json.loads(part[6:])
        for frame in frames
        for part in frame.splitlines()
        if part.startswith("data: ")
    ]
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert events[-1]["code"] == "CHAT_STREAM_RUNTIME_EXCEPTION"
    assert "CHAT_EVENT_JOURNAL_UNAVAILABLE" not in "".join(frames)
    assert "RUN_FINISHED" not in "".join(frames)


@pytest.mark.asyncio
async def test_sse_cursor_is_emitted_only_after_successful_append(monkeypatch):
    records = []
    class Journal:
        async def append_observed_event(self, lease, event):
            records.append(event)
            return len(records)

        async def stream(self, chunks, *, lease):
            async for chunk in chunks:
                yield chunk

    class Runtime:
        async def execute_stream(self, request):
            yield ChatStreamChunk(
                type=ChatStreamEventType.CONTENT, content="token",
                correlation_id=request.context.correlation_id,
            )
            yield ChatStreamChunk(
                type=ChatStreamEventType.COMPLETE,
                correlation_id=request.context.correlation_id,
                metadata={
                "transcript_persistence_status": "persisted",
                "actual_provider": "local", "actual_model": "observed",
                "response_source": "model",
            },
            )

    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True, enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=True,
        )),
    )
    monkeypatch.setattr(ingress, "get_chat_run_coordinator", lambda: Journal())
    monkeypatch.setattr(ingress, "get_chat_runtime", lambda: Runtime())
    owned = lease()
    request = ingress._stream_execution_request(
        request=ingress.ChatStreamRequest(
            message="hi", session_id=THREAD, conversation_id=THREAD,
        ),
        user={"user_id": OWNER, "tenant_id": TENANT},
        session_id=THREAD, correlation_id=owned.correlation_id,
        response_id=owned.request_id,
    )
    stream = "".join([
        piece async for piece in ingress._ag_ui_sse(
            request, thread_id=THREAD, run_id=RUN_ID, run_lease=owned,
        )
    ])
    assert [r["type"] for r in records] == [
        "RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END", "CUSTOM", "RUN_FINISHED",
    ]
    assert [line for line in stream.splitlines() if line.startswith("id: ")] == [
        f"id: {index}" for index in range(1, len(records) + 1)
    ]


def test_cursor_schema_is_principal_scoped_and_bounded():
    from pathlib import Path
    path = (
        Path(__file__).resolve().parents[2]
        / "supabase/migrations/20261025050000_46_runtime_chat_event_journal.sql"
    )
    sql = path.read_text(encoding="utf-8")
    assert "FOREIGN KEY (execution_id, tenant_id, user_id, conversation_id)" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "current_setting('app.current_user_id', true)" in sql
    assert "octet_length(event_payload::text) <= 32768" in sql
    assert "event_seq <= 2048" in sql
    assert "CREATE TABLE public.runtime_chat_run_events" in sql


@pytest.mark.asyncio
async def test_cursor_ingress_is_authenticated_owner_scoped_and_never_calls_model(
    monkeypatch,
):
    received = []
    class ReadOnlyCoordinator:
        async def read_observed_events(self, ctx, *, run_id, after, limit):
            received.append((
                ctx.tenant_id, ctx.user_id, ctx.conversation_id,
                run_id, after, limit,
            ))
            return {
                "threadId": THREAD, "runId": run_id, "events": [],
                "nextCursor": after, "hasMore": False,
                "runStatus": "interrupted", "terminalConfirmed": False,
                "continuationAvailable": False,
                "responseSource": "observed_event_journal",
            }
    class ForbiddenRuntime:
        def execute_stream(self, request):
            raise AssertionError("Cursor read must not execute inference")
    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True,
            enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=True,
        )),
    )
    monkeypatch.setattr(
        ingress, "get_chat_run_coordinator", lambda: ReadOnlyCoordinator(),
    )
    monkeypatch.setattr(
        ingress, "get_chat_runtime", lambda: ForbiddenRuntime(),
    )
    response = await ingress.get_ag_ui_run_observed_events(
        thread_id=THREAD, run_id=RUN_ID, after=7, limit=25,
        user={"user_id": OWNER, "tenant_id": TENANT},
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = json.loads(response.body)
    assert body["runStatus"] == "interrupted"
    assert body["terminalConfirmed"] is False
    assert received == [(TENANT, OWNER, THREAD, RUN_ID, 7, 25)]


@pytest.mark.asyncio
async def test_event_read_refuses_flag_off_foreign_run_and_unbounded_cursors(
    monkeypatch,
):
    calls = []
    class NoOwnRun:
        async def read_observed_events(self, *args, **kwargs):
            calls.append(kwargs)
            return None
    monkeypatch.setattr(
        ingress, "get_chat_run_coordinator", lambda: NoOwnRun(),
    )
    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True,
            enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=False,
        )),
    )
    user = {"user_id": OWNER, "tenant_id": TENANT}
    with pytest.raises(HTTPException) as blocked:
        await ingress.get_ag_ui_run_observed_events(
            thread_id=THREAD, run_id=RUN_ID, user=user,
        )
    assert blocked.value.status_code == 404
    assert calls == []
    monkeypatch.setattr(
        ingress, "get_runtime_settings",
        lambda: SimpleNamespace(features=SimpleNamespace(
            enable_ag_ui_bridge=True,
            enable_ag_ui_durable_runs=True,
            enable_ag_ui_event_journal=True,
        )),
    )
    for parameters in [
        {"thread_id": "not-uuid", "run_id": RUN_ID},
        {"thread_id": THREAD, "run_id": "wrong run ID"},
        {"thread_id": THREAD, "run_id": RUN_ID, "after": -1},
        {"thread_id": THREAD, "run_id": RUN_ID, "after": 2049},
        {"thread_id": THREAD, "run_id": RUN_ID, "limit": 101},
        {"thread_id": THREAD, "run_id": RUN_ID, "limit": 0},
    ]:
        with pytest.raises(HTTPException) as denied:
            await ingress.get_ag_ui_run_observed_events(
                **parameters, user=user,
            )
        assert denied.value.status_code == 422
    assert calls == []
    with pytest.raises(HTTPException) as absent:
        await ingress.get_ag_ui_run_observed_events(
            thread_id=THREAD, run_id=RUN_ID, user=user,
        )
    assert absent.value.status_code == 404
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_request_id", ["foreign-request", "", None, 123])
async def test_journal_rejects_foreign_receipt_request_identity_before_sql(
    monkeypatch, runtime_request_id,
):
    tx = Transaction(status="completed")
    scoped(monkeypatch, tx)
    with pytest.raises(ValueError, match="chat_projection_identity_mismatch"):
        await repository.SqlChatRunRepository().append_projected_event(
            lease(), event={
                "type": "CUSTOM", "name": "karen.execution_receipt.v1",
                "value": {"runtime_request_id": runtime_request_id, "actual_model": "observed"},
            },
        )
    assert tx.queries == []


@pytest.mark.asyncio
async def test_journal_retains_exact_receipt_request_identity(monkeypatch):
    tx = Transaction(status="completed")
    scoped(monkeypatch, tx)
    owned = lease()
    event = {
        "type": "CUSTOM", "name": "karen.execution_receipt.v1",
        "value": {"runtime_request_id": owned.request_id, "actual_model": "observed"},
    }
    assert await repository.SqlChatRunRepository().append_projected_event(owned, event=event) == 1
    assert tx.stored[0]["event_payload"] == event


@pytest.mark.asyncio
@pytest.mark.parametrize("save", [False, True])
async def test_standalone_journal_requires_exact_completed_response(monkeypatch, save):
    from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
        PostgresConversationRepository,
    )
    from ai_karen_engine.services.database.repositories.conversation_repository import Message
    owned = lease()
    key = "standalone_task_save_receipt" if save else "standalone_task_proposal"
    capability = "automation.task.save" if save else "automation.task.propose"
    status = "saved" if save else "awaiting_confirmation"
    stamp = "2026-12-03T12:00:00+00:00"
    value = (
        {"task_id": "task_" + "a" * 32, "task_name": "Inspect tools", "agent": "researcher",
         "persisted_at": stamp, "status": status, "replayed": False}
        if save else {"purpose": "Inspect tools", "primary_agent": "researcher",
                      "acceptance_criteria": "", "expires_at": stamp, "status": status, "persisted": False}
    )
    event = {"type": "CUSTOM", "name": f"karen.{key}.v1", "value": value}
    message = Message(id="assistant", conversation_id=THREAD, tenant_id=TENANT,
        role="assistant", content="canonical response", metadata={
            "source": "chat_runtime", "request_id": owned.request_id,
            "runtime_engine": "direct_capability",
            "response_source": "standalone_task_save" if save else key,
            "capability_executor": capability,
            "structured_content": {"status": status, "required_capability": capability, key: value},
        })

    class JournalTransaction(Transaction):
        async def execute(self, statement, params):
            if "event_payload::jsonb ->> 'name'" in str(statement):
                return SimpleNamespace(scalar_one_or_none=lambda: next(
                    (1 for item in self.stored if item["event_payload"].get("name") == params["name"]), None,
                ))
            return await super().execute(statement, params)

    tx = JournalTransaction(status="completed")
    scoped(monkeypatch, tx)
    proof = (owned.execution_id, "a" * 64, message)

    async def verify(session, **scope):
        assert session is tx
        assert scope["tenant_id"] == TENANT and scope["user_id"] == OWNER
        assert scope["conversation_id"] == THREAD
        return proof

    monkeypatch.setattr(PostgresConversationRepository, "lock_verified_completed_response", staticmethod(verify))
    repo = repository.SqlChatRunRepository()
    for invalid in (
        {**event, "private": "secret"},
        {**event, "value": {**value, "cron_id": "fake"}},
    ):
        with pytest.raises(ValueError, match="invalid_chat_projection_standalone_event"):
            await repo.append_projected_event(owned, event=invalid)
    assert not tx.queries
    for invalid_status in ("running", "cancelled", "failed"):
        tx.status = invalid_status
        with pytest.raises(ValueError, match="not_active"):
            await repo.append_projected_event(owned, event=event)
    tx.status = "completed"
    forged = {**event, "value": {**value, "agent" if save else "primary_agent": "other"}}
    with pytest.raises(ValueError, match="not_active"):
        await repo.append_projected_event(owned, event=forged)
    assert await repo.append_projected_event(owned, event=event) == 1
    assert tx.stored[0]["event_payload"] == event
    with pytest.raises(ValueError, match="duplicate_standalone_event"):
        await repo.append_projected_event(owned, event=event)
    await repo.append_projected_event(owned, event={"type": "RUN_FINISHED", "threadId": THREAD, "runId": RUN_ID})
    with pytest.raises(ValueError, match="post_terminal_event"):
        await repo.append_projected_event(owned, event=event)
