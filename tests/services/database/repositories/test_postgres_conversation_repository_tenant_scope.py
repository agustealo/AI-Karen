from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from ai_karen_engine.services.database.repositories.conversation_repository import (
    ConversationTextSearchQuery, Message,
)
from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
    PostgresConversationRepository,
)


class _Result:
    def __init__(self, *, rowcount: int = 0, rows: list[Any] | None = None) -> None:
        self.rowcount = rowcount
        self._rows = list(rows or [])

    def fetchall(self) -> list[Any]:
        return list(self._rows)

    def fetchone(self) -> Any | None:
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(self, results: list[_Result]) -> None:
        self._results = list(results)
        self.executions: list[tuple[str, dict[str, Any]]] = []
        self.commits = 0
        self.rollbacks = 0

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def execute(
        self,
        statement: Any,
        params: dict[str, Any] | None = None,
    ) -> _Result:
        self.executions.append((str(statement), dict(params or {})))
        if not self._results:
            raise AssertionError("unexpected execute")
        return self._results.pop(0)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _repository(session: _Session) -> PostgresConversationRepository:
    return PostgresConversationRepository(session_factory=lambda: session)


def _message(*, tenant_id: str = "tenant-a") -> Message:
    return Message(
        id="11111111-1111-1111-1111-111111111111",
        conversation_id="22222222-2222-2222-2222-222222222222",
        tenant_id=tenant_id,
        role="assistant",
        content="durable response",
        created_at=datetime(2026, 9, 27, 12, 0, 0),
        metadata={"request_id": "request-1"},
    )


@pytest.mark.asyncio
async def test_add_message_is_atomically_scoped_to_parent_tenant() -> None:
    session = _Session([_Result(rowcount=1)])
    result = await _repository(session).add_message(_message())

    assert result.success is True
    assert result.data == "11111111-1111-1111-1111-111111111111"
    assert result.metadata["idempotent_replay"] is False
    assert session.commits == 1
    assert session.rollbacks == 0

    sql, params = session.executions[0]
    normalized_sql = " ".join(sql.split())
    assert "INSERT INTO messages" in normalized_sql
    assert "FROM conversations c" in normalized_sql
    assert "c.conversation_id = :conversation_id" in normalized_sql
    assert "c.tenant_id = :tenant_id" in normalized_sql
    assert "ON CONFLICT (message_id) DO NOTHING" in normalized_sql
    assert "updated_at" not in normalized_sql
    assert params["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_add_message_accepts_exact_retry_as_idempotent_replay() -> None:
    existing = SimpleNamespace(role="assistant", content="durable response")
    session = _Session(
        [
            _Result(rowcount=0),
            _Result(rows=[existing]),
        ]
    )

    result = await _repository(session).add_message(_message())

    assert result.success is True
    assert result.data == "11111111-1111-1111-1111-111111111111"
    assert result.metadata["idempotent_replay"] is True
    assert session.commits == 1
    assert session.rollbacks == 0

    replay_sql, replay_params = session.executions[1]
    normalized_sql = " ".join(replay_sql.split())
    assert "JOIN conversations c" in normalized_sql
    assert "m.message_id = :id" in normalized_sql
    assert "m.conversation_id = :conversation_id" in normalized_sql
    assert "c.tenant_id = :tenant_id" in normalized_sql
    assert replay_params["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_add_message_rejects_idempotency_conflict() -> None:
    conflicting = SimpleNamespace(role="assistant", content="different response")
    session = _Session(
        [
            _Result(rowcount=0),
            _Result(rows=[conflicting]),
        ]
    )

    result = await _repository(session).add_message(_message())

    assert result.success is False
    assert result.error == "message_idempotency_conflict"
    assert session.commits == 0
    assert session.rollbacks == 1


@pytest.mark.asyncio
async def test_add_message_rejects_cross_tenant_or_missing_conversation() -> None:
    session = _Session(
        [
            _Result(rowcount=0),
            _Result(rows=[]),
        ]
    )
    result = await _repository(session).add_message(_message(tenant_id="tenant-b"))

    assert result.success is False
    assert result.error == "conversation_not_found_or_tenant_mismatch"
    assert session.commits == 0
    assert session.rollbacks == 1


@pytest.mark.asyncio
async def test_get_messages_uses_parent_conversation_tenant_scope_and_real_schema() -> None:
    created_at = datetime(2026, 9, 27, 12, 0, 0)
    row = SimpleNamespace(
        message_id="11111111-1111-1111-1111-111111111111",
        conversation_id="22222222-2222-2222-2222-222222222222",
        tenant_id="tenant-a",
        role="user",
        content="hello",
        message_metadata={"request_id": "request-1"},
        created_at=created_at,
    )
    session = _Session([_Result(rows=[row])])

    result = await _repository(session).get_messages(
        conversation_id=row.conversation_id,
        tenant_id="tenant-a",
        limit=20,
    )

    assert result.success is True
    assert result.data is not None
    assert len(result.data) == 1
    message = result.data[0]
    assert message.tenant_id == "tenant-a"
    assert message.created_at == created_at
    assert message.updated_at == created_at

    sql, params = session.executions[0]
    normalized_sql = " ".join(sql.split())
    assert "JOIN conversations c" in normalized_sql
    assert "c.tenant_id = :tenant_id" in normalized_sql
    assert "m.updated_at" not in normalized_sql
    assert "ORDER BY m.created_at ASC" in normalized_sql
    assert "CASE m.role WHEN 'user' THEN 0 WHEN 'assistant' THEN 1 ELSE 2 END ASC" in normalized_sql
    assert "m.message_id ASC" in normalized_sql
    assert params["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_get_messages_preserves_offset_while_enforcing_tenant_scope_and_stable_order() -> None:
    session = _Session([_Result(rows=[])])
    result = await _repository(session).get_messages(
        conversation_id="22222222-2222-2222-2222-222222222222",
        tenant_id="tenant-a", limit=501, offset=500,
    )
    assert result.success is True
    assert result.data == []
    sql, params = session.executions[0]
    assert "ORDER BY m.created_at ASC" in sql
    assert "m.message_id ASC" in sql
    assert "c.tenant_id = :tenant_id" in sql
    assert params["tenant_id"] == "tenant-a"
    assert params["limit"] == 501
    assert params["offset"] == 500


@pytest.mark.asyncio
async def test_recent_messages_use_inverse_stable_sql_order_under_same_tenant_scope() -> None:
    created_at = datetime(2026, 9, 27, 12, 0, 0)
    rows = [
        SimpleNamespace(
            message_id=str(index), conversation_id="conversation-a",
            tenant_id="tenant-a", role="assistant", content=str(index),
            message_metadata={}, created_at=created_at,
        )
        for index in (9, 8)
    ]
    session = _Session([_Result(rows=rows)])
    result = await _repository(session).get_messages(
        "conversation-a", "tenant-a", limit=501, newest_first=True,
    )
    assert result.success is True
    assert [message.id for message in result.data] == ["9", "8"]
    sql, params = session.executions[0]
    assert "ORDER BY m.created_at DESC" in sql
    assert "m.message_id DESC" in sql
    assert "c.tenant_id = :tenant_id" in sql
    assert params["limit"] == 501
    assert params["offset"] == 0
    assert params["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_update_message_is_tenant_scoped_and_does_not_write_missing_column() -> None:
    session = _Session([_Result(rowcount=1)])
    result = await _repository(session).update_message(_message())

    assert result.success is True
    assert result.data is True
    assert session.commits == 1

    sql, params = session.executions[0]
    normalized_sql = " ".join(sql.split())
    assert "UPDATE messages m" in normalized_sql
    assert "FROM conversations c" in normalized_sql
    assert "m.conversation_id = c.conversation_id" in normalized_sql
    assert "c.tenant_id = :tenant_id" in normalized_sql
    assert "updated_at" not in normalized_sql
    assert params["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_composed_surface_and_receipt_survive_canonical_repository_roundtrip() -> None:
    """Contract test for stored metadata; live PostgreSQL remains a separate gate."""
    import json
    from ai_karen_engine.core.runtime.presentation_contract import validate_presentation

    clock = {
        "schema_version": 1, "presentation_id": "time-1",
        "component_type": "time.observation", "evidence_ref": "req-1:clock",
        "data": {"formatted": "10:15 AM", "timezone": "America/Detroit"},
    }
    surface = validate_presentation({
        "schema_version": 1, "presentation_id": "surface-1",
        "component_type": "surface.composition", "evidence_ref": "req-1:clock",
        "data": {"layout": "stack", "items": [clock]},
    })
    assert surface is not None
    metadata = {
        "actual_provider": "local-provider",
        "actual_model": "authorized-model",
        "response_source": "grounded_observation_model",
        "presentation_layout_provenance": {"provider": "layout-local", "model": "layout-model", "response_source": "surface_layout_model", "part_ids": ["time-1"]},
        "structured_content": {"presentation": surface},
    }
    message = _message()
    message.metadata = metadata
    created = datetime(2026, 9, 27, 12, 0, 0)
    row = SimpleNamespace(
        message_id=message.id, conversation_id=message.conversation_id,
        tenant_id=message.tenant_id, role=message.role,
        content=message.content, message_metadata=json.dumps(metadata),
        created_at=created,
    )
    session = _Session([_Result(rowcount=1), _Result(rows=[row])])
    repository = _repository(session)
    saved = await repository.add_message(message)
    assert saved.success is True
    write_params = session.executions[0][1]
    assert json.loads(write_params["metadata"]) == metadata
    retrieved = await repository.get_messages(message.conversation_id, message.tenant_id)
    assert retrieved.success is True
    restored = retrieved.data[0].metadata
    assert restored["actual_provider"] == "local-provider"
    assert restored["actual_model"] == "authorized-model"
    assert restored["presentation_layout_provenance"] == metadata["presentation_layout_provenance"]
    assert restored["structured_content"]["presentation"] == surface
    assert validate_presentation(restored["structured_content"]["presentation"]) == surface
    assert session.executions[1][1]["tenant_id"] == message.tenant_id



class _SecretBearingStatementFailure:
    """SQLAlchemy includes the SQL and bound inputs in exception text."""

    marker = "SECRET_BOUND_VALUE_DO_NOT_LOG"

    def __init__(self) -> None:
        from sqlalchemy.exc import StatementError

        self.exception = StatementError(
            "private database failure",
            "SELECT :private_input",
            {"private_input": self.marker},
            RuntimeError("private driver detail"),
        )
        assert self.marker in str(self.exception)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def begin(self):
        return self

    async def execute(self, *_args, **_kwargs):
        raise self.exception


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    (
        "health_check", "create_conversation", "get_conversation",
        "get_conversation_by_session", "list_conversations",
        "count_conversations", "update_conversation", "delete_conversation",
        "add_message", "get_messages", "update_message", "delete_message",
        "add_completed_turn",
    ),
)
async def test_repository_sql_error_does_not_leak_bound_values(
    caplog: pytest.LogCaptureFixture, operation: str,
) -> None:
    """All repository failure paths redact SQL, parameters, and source text."""
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        Conversation, ConversationQuery,
    )

    broken = _SecretBearingStatementFailure()
    repository = _repository(broken)
    conversation = Conversation(
        id="22222222-2222-2222-2222-222222222222",
        tenant_id="tenant-secret", user_id="owner-secret", title=broken.marker,
    )
    assistant = Message(
        id="11111111-1111-1111-1111-111111111111",
        conversation_id=conversation.id, tenant_id=conversation.tenant_id,
        role="assistant", content=broken.marker,
        metadata={"authorized_user_id": conversation.user_id},
    )
    user = Message(
        id="33333333-3333-3333-3333-333333333333",
        conversation_id=conversation.id, tenant_id=conversation.tenant_id,
        role="user", content=broken.marker,
        metadata={"authorized_user_id": conversation.user_id},
    )
    calls = {
        "health_check": lambda: repository.health_check(),
        "create_conversation": lambda: repository.create_conversation(conversation),
        "get_conversation": lambda: repository.get_conversation(
            conversation.id, conversation.tenant_id,
        ),
        "get_conversation_by_session": lambda: repository.get_conversation_by_session(
            "session-secret", conversation.tenant_id, conversation.user_id,
        ),
        "list_conversations": lambda: repository.list_conversations(
            ConversationQuery(tenant_id=conversation.tenant_id),
        ),
        "count_conversations": lambda: repository.count_conversations(
            ConversationQuery(tenant_id=conversation.tenant_id),
        ),
        "update_conversation": lambda: repository.update_conversation(conversation),
        "delete_conversation": lambda: repository.delete_conversation(
            conversation.id, conversation.tenant_id, user_id=conversation.user_id,
        ),
        "add_message": lambda: repository.add_message(assistant),
        "get_messages": lambda: repository.get_messages(
            conversation.id, conversation.tenant_id,
        ),
        "update_message": lambda: repository.update_message(assistant),
        "delete_message": lambda: repository.delete_message(
            assistant.id, conversation.tenant_id,
        ),
        "add_completed_turn": lambda: repository.add_completed_turn(user, assistant),
    }
    with caplog.at_level(
        "ERROR",
        logger="ai_karen_engine.services.database.repositories.postgres_conversation_repository",
    ):
        result = await calls[operation]()

    assert result.success is False
    assert result.error == (
        "completed_turn_write_failed"
        if operation == "add_completed_turn" else "conversation_storage_unavailable"
    )
    assert result.metadata["failure_class"] == "database_failure_unclassified"
    assert broken.marker not in caplog.text
    assert broken.marker not in repr(result)
    assert "SELECT :private_input" not in caplog.text
    assert "private driver detail" not in caplog.text
    records = [
        record for record in caplog.records
        if record.name
        == "ai_karen_engine.services.database.repositories.postgres_conversation_repository"
    ]
    assert records
    assert all(record.exc_info is None for record in records)
    assert any(getattr(record, "operation", None) == operation for record in records)


@pytest.mark.asyncio
async def test_untrusted_valueerror_text_is_not_exposed_as_completed_turn_failure() -> None:
    broken = _SecretBearingStatementFailure()
    broken.exception = ValueError(broken.marker)
    repository = _repository(broken)
    user = Message(
        id="11111111-1111-1111-1111-111111111111",
        conversation_id="22222222-2222-2222-2222-222222222222",
        tenant_id="tenant-a", role="user", content="content",
        metadata={"authorized_user_id": "user-a"},
    )
    assistant = Message(
        id="33333333-3333-3333-3333-333333333333",
        conversation_id=user.conversation_id, tenant_id=user.tenant_id,
        role="assistant", content="content",
        metadata={"authorized_user_id": "user-a"},
    )
    result = await repository.add_completed_turn(user, assistant)
    assert result.success is False
    assert result.error == "completed_turn_write_failed"
    assert broken.marker not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"tenant_id": ""}, {"user_id": ""}, {"text": " "},
    {"text": "x" * 161}, {"text": "x\x00y"},
    {"limit": 0}, {"limit": 51}, {"limit": True},
    {"before_conversation_id": "11111111-1111-1111-1111-111111111111"},
])
async def test_owned_text_search_rejects_invalid_inputs_before_database(overrides) -> None:
    session = _Session([])
    query = ConversationTextSearchQuery(**{
        "tenant_id": "11111111-1111-1111-1111-111111111111",
        "user_id": "22222222-2222-2222-2222-222222222222",
        "text": "Wa a gwaan?", **overrides,
    })
    result = await _repository(session).search_owned_text(query)
    assert not result.success
    assert result.error == "invalid_conversation_search_query"
    assert result.data is None
    assert session.executions == []


@pytest.mark.asyncio
async def test_owned_text_search_storage_failure_is_not_empty_success() -> None:
    result = await _repository(_Session([])).search_owned_text(ConversationTextSearchQuery(
        tenant_id="11111111-1111-1111-1111-111111111111",
        user_id="22222222-2222-2222-2222-222222222222", text="private phrase",
    ))
    assert not result.success
    assert result.error == "conversation_storage_unavailable"
    assert result.data is None


@pytest.mark.asyncio
async def test_list_conversations_uses_deterministic_tiebreaker_and_keyset_cursor() -> None:
    from datetime import timezone
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        ConversationQuery,
    )

    session = _Session([_Result(rows=[])])
    cursor_at = datetime(2026, 12, 1, 15, 30, 0, tzinfo=timezone.utc)
    cursor_id = "11111111-1111-1111-1111-111111111111"
    result = await _repository(session).list_conversations(
        ConversationQuery(
            tenant_id="tenant-a",
            user_id="user-a",
            is_active=True,
            limit=51,
            offset=20,
            before_updated_at=cursor_at,
            before_conversation_id=cursor_id,
        )
    )
    assert result.success is True
    sql, params = session.executions[0]
    normalized = " ".join(sql.split())
    assert "ORDER BY COALESCE(updated_at, created_at, TIMESTAMP '1970-01-01') DESC, conversation_id DESC" in normalized
    assert "(COALESCE(updated_at, created_at, TIMESTAMP '1970-01-01'), conversation_id) < (CAST(:before_updated_at AS timestamp), CAST(:before_conversation_id AS uuid))" in normalized
    assert params["offset"] == 0
    assert params["limit"] == 51
    assert params["before_updated_at"] == datetime(2026, 12, 1, 15, 30, 0)
    assert params["before_conversation_id"] == cursor_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"before_updated_at": datetime(2026, 12, 1, 12, 0, 0), "before_conversation_id": None},
        {"before_updated_at": None, "before_conversation_id": "11111111-1111-1111-1111-111111111111"},
        {"before_updated_at": datetime(2026, 12, 1, 12, 0, 0), "before_conversation_id": "invalid-uuid"},
    ],
)
async def test_list_conversations_rejects_invalid_cursor_before_sql(bad_kwargs) -> None:
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        ConversationQuery,
    )

    session = _Session([])
    result = await _repository(session).list_conversations(
        ConversationQuery(tenant_id="tenant-a", **bad_kwargs)
    )
    assert result.success is False
    assert result.error == "invalid_conversation_cursor"
    assert session.executions == []


@pytest.mark.asyncio
async def test_update_title_if_eligible_cas_sql_and_input_validation() -> None:
    # apply_authenticated_transaction_context executes 3 set_config calls + 1 CAS UPDATE
    session = _Session([_Result(), _Result(), _Result(), _Result(rowcount=1)])
    session.begin = lambda: session  # type: ignore[attr-defined]
    repo = _repository(session)

    res = await repo.update_title_if_eligible(
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
        user_id="33333333-3333-3333-3333-333333333333",
        title="Stopwatch Chat Integration",
        expected_title_revision=0,
    )
    assert res.success is True
    assert res.data is True
    update_sql, update_params = session.executions[-1]
    normalized = " ".join(update_sql.split())
    assert "title_source" in normalized and "<> 'user'" in normalized
    assert "= :expected_revision" in normalized
    assert update_params["next_revision"] == 1

    # Invalid inputs rejected before DB
    bad_session = _Session([])
    bad_repo = _repository(bad_session)
    assert (await bad_repo.update_title_if_eligible(
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
        user_id="33333333-3333-3333-3333-333333333333",
        title="   ",
        expected_title_revision=0,
    )).error == "invalid_conversation_title"
    assert (await bad_repo.update_title_if_eligible(
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
        user_id="33333333-3333-3333-3333-333333333333",
        title="Valid",
        expected_title_revision=True,  # type: ignore[arg-type]
    )).error == "invalid_conversation_title_revision"
    assert bad_session.executions == []


@pytest.mark.asyncio
async def test_update_summary_if_current_cas_sql_and_private_persona_denial() -> None:
    conv_id = "11111111-1111-1111-1111-111111111111"
    tenant_id = "22222222-2222-2222-2222-222222222222"
    user_id = "33333333-3333-3333-3333-333333333333"
    tail_id = "44444444-4444-4444-4444-444444444444"

    # 3 set_config + 1 SELECT FOR UPDATE + 1 SELECT COUNT + 1 SELECT tail + 1 UPDATE
    session = _Session([
        _Result(),
        _Result(),
        _Result(),
        _Result(rows=[SimpleNamespace(conversation_id=conv_id, conversation_metadata={})]),
        _Result(rows=[SimpleNamespace(msg_count=2)]),
        _Result(rows=[SimpleNamespace(message_id=tail_id)]),
        _Result(rowcount=1),
    ])
    session.begin = lambda: session  # type: ignore[attr-defined]
    res = await _repository(session).update_summary_if_current(
        conv_id,
        tenant_id,
        user_id=user_id,
        summary_text="Kenya news · 1 verified result",
        recall_envelope={"schema_version": "recall_summary_v1", "message_count": 2},
        expected_message_count=2,
        expected_last_message_id=tail_id,
    )
    assert res.success is True
    assert res.data is True
    update_sql, _ = session.executions[-1]
    normalized = " ".join(update_sql.split())
    assert "recall_summary_v1" in normalized
    assert "persona_scope_id" in normalized
    assert "updated_at =" not in normalized

    # Rejects private persona scope before DB
    priv_session = _Session([])
    priv_res = await _repository(priv_session).update_summary_if_current(
        conv_id, tenant_id, user_id=user_id, summary_text="Secret",
        recall_envelope={}, expected_message_count=2, expected_last_message_id=tail_id,
        expected_persona_scope_id="persona-1",
    )
    assert priv_res.success is False
    assert priv_res.error == "private_persona_summary_denied"
    assert priv_session.executions == []


@pytest.mark.asyncio
async def test_hybrid_search_sql_enforces_scope_and_branches_without_vectors() -> None:
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        ConversationHybridSearchQuery,
    )

    tenant_id = "11111111-1111-1111-1111-111111111111"
    user_id = "22222222-2222-2222-2222-222222222222"

    # Without query_embedding: never touches memory_items vector cast
    session_no_vec = _Session([_Result(), _Result(), _Result(), _Result(), _Result(), _Result(rows=[])])
    res_no_vec = await _repository(session_no_vec).search_owned_hybrid(
        ConversationHybridSearchQuery(
            tenant_id=tenant_id, user_id=user_id, text="time plugin",
            include_archived=False, include_semantic=True, sort="relevance",
        )
    )
    assert res_no_vec.success is True
    assert res_no_vec.data.retrieval_mode == "lexical_and_fts"
    assert res_no_vec.data.semantic_status == "no_indexed_vectors"
    hybrid_sql, _ = session_no_vec.executions[-1]
    normalized = " ".join(hybrid_sql.split())
    assert "websearch_to_tsquery('english', :needle)" in normalized
    assert "plainto_tsquery('simple', :needle)" in normalized
    assert "persona_scope_id" in normalized
    assert "memory_items" not in normalized

    # With 768-dim query_embedding: queries memory_items with pgvector cosine operator
    session_vec = _Session([_Result(), _Result(), _Result(), _Result(), _Result(), _Result(rows=[])])
    res_vec = await _repository(session_vec).search_owned_hybrid(
        ConversationHybridSearchQuery(
            tenant_id=tenant_id, user_id=user_id, text="time plugin",
            query_embedding=tuple([0.05] * 768),
        )
    )
    assert res_vec.success is True
    assert res_vec.data.retrieval_mode == "hybrid_lexical_fts_semantic"
    assert res_vec.data.semantic_status == "applied"
    vec_sql, vec_params = session_vec.executions[-1]
    assert "memory_items mi" in vec_sql
    assert "mi.embeddings <=>" in vec_sql
    assert "query_vec" in vec_params

    # Invalid cursor rejected before DB
    bad_session = _Session([])
    bad_res = await _repository(bad_session).search_owned_hybrid(
        ConversationHybridSearchQuery(
            tenant_id=tenant_id, user_id=user_id, text="time plugin",
            before_updated_at=datetime(2026, 12, 1, 12, 0, 0),
            before_conversation_id=tenant_id,
            before_score=None,
        )
    )
    assert bad_res.success is False
    assert bad_res.error == "invalid_conversation_search_query"
    assert bad_session.executions == []


@pytest.mark.asyncio
async def test_collections_and_organization_sql_enforces_rls_and_non_private_scope() -> None:
    from ai_karen_engine.services.database.repositories.conversation_repository import (
        ConversationQuery,
    )

    class _ScalarResult(_Result):
        def __init__(self, *, scalar: Any = None, rowcount: int = 0, rows: list[Any] | None = None) -> None:
            super().__init__(rowcount=rowcount, rows=rows)
            self._scalar = scalar

        def scalar_one_or_none(self) -> Any:
            return self._scalar

    tenant_id = "11111111-1111-1111-1111-111111111111"
    user_id = "22222222-2222-2222-2222-222222222222"
    col_id = "33333333-3333-3333-3333-333333333333"
    conv_id = "44444444-4444-4444-4444-444444444444"

    # 1. list_collections fails closed if table missing
    missing_session = _Session([
        _Result(), _Result(), _Result(), _Result(), _Result(), _ScalarResult(scalar=False),
    ])
    missing_res = await _repository(missing_session).list_collections(tenant_id, user_id)
    assert missing_res.success is False
    assert missing_res.error == "conversation_collections_storage_unavailable"

    # 2. add_collection_member rejects private-persona conversation before inserting membership
    priv_session = _Session([
        _Result(),
        _Result(),
        _Result(),
        _ScalarResult(scalar=True),
        _ScalarResult(scalar=1),
        _Result(rows=[SimpleNamespace(is_ordinary=False)]),
    ])
    priv_session.begin = lambda: priv_session  # type: ignore[attr-defined]
    priv_res = await _repository(priv_session).add_collection_member(
        col_id, conv_id, tenant_id=tenant_id, user_id=user_id,
    )
    assert priv_res.success is False
    assert priv_res.error == "private_persona_collection_denied"

    # 3. list_organization_candidates runs READ ONLY with RLS and persona exclusion
    cand_session = _Session([
        _Result(), _Result(), _Result(), _Result(), _Result(), _Result(rows=[]),
    ])
    cand_res = await _repository(cand_session).list_organization_candidates(
        tenant_id, user_id, include_archived=False, limit=50,
    )
    assert cand_res.success is True
    assert cand_res.data == ()
    assert "SET TRANSACTION READ ONLY" in cand_session.executions[0][0]
    cand_sql, _ = cand_session.executions[-1]
    assert "persona_scope_id" in cand_sql
    assert "COALESCE(c.is_active, TRUE)" in cand_sql

    # 4. list_conversations(collection_id=...) validates scope and joins conversation_collection_members with RLS
    bad_col_session = _Session([])
    bad_col_res = await _repository(bad_col_session).list_conversations(
        ConversationQuery(tenant_id=tenant_id, user_id=user_id, collection_id="not-a-uuid"),
    )
    assert bad_col_res.success is False
    assert bad_col_res.error == "invalid_conversation_collection_id"
    assert bad_col_session.executions == []

    list_col_session = _Session([
        _Result(), _Result(), _Result(), _Result(), _ScalarResult(scalar=True), _Result(rows=[]),
    ])
    list_col_res = await _repository(list_col_session).list_conversations(
        ConversationQuery(tenant_id=tenant_id, user_id=user_id, collection_id=col_id),
    )
    assert list_col_res.success is True
    list_sql, list_params = list_col_session.executions[-1]
    assert "conversation_collection_members" in list_sql
    assert "persona_scope_id" in list_sql
    assert list_params["collection_id"] == col_id
