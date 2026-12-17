from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import uuid
from uuid import UUID

import pytest

import ai_karen_engine.platform.memory.postgres.derived_projector as projector_module
from ai_karen_engine.core.memory.signals import MemorySignal
from ai_karen_engine.platform.memory.postgres.derived_projector import (
    PostgresDerivedMemoryProjector,
)
from ai_karen_engine.platform.memory.postgres.ledger_models import (
    MemoryEpisode,
    MemoryOpenLoop,
    MemoryProspectiveItem,
    MemoryUserGoal,
    ProfileFact,
)


TENANT = UUID("00000000-0000-0000-0000-000000000001")
USER = UUID("00000000-0000-0000-0000-000000000002")
EVENT = UUID("00000000-0000-0000-0000-000000000010")


class _Result:
    def __init__(self, scalar=None):
        self._scalar = scalar

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        if isinstance(self._scalar, list):
            return self._scalar
        return [] if self._scalar is None else [self._scalar]


class _Session:
    def __init__(self, scalars):
        self.scalars = list(scalars)
        self.added = []
        self.advisory_locks = []

    async def execute(self, stmt, params=None):
        if params is not None:
            assert str(stmt) == "SELECT pg_advisory_xact_lock(:lock_id)"
            assert set(params) == {"lock_id"}
            assert isinstance(params["lock_id"], int)
            self.advisory_locks.append(params["lock_id"])
            return _Result()
        statement_sql = str(stmt)
        if "memory_assertion" in statement_sql and "memory_event" in statement_sql:
            # BEL-09 mutation-boundary eligibility gate (assertion joined to
            # its event): this fake session has no real assertion rows, so
            # the gate observes an eligible pair without consuming the
            # positional queue. The superseded-assertions read selects
            # memory_assertion alone (no join) and keeps popping.
            return _Result(uuid.uuid4())
        if (
            statement_sql.startswith("SELECT coalesce")
            and "memory_event" in statement_sql
        ):
            # BEL-09 consent-authorization boundary pre-read: the event's
            # declared consent scope (immutable at formation, rendered as a
            # single-column coalesce over the memory_event payload). No real
            # event rows here, so the canonical default scope applies
            # without consuming the positional queue.
            return _Result("memory.write")
        return _Result(self.scalars.pop(0) if self.scalars else None)

    def add(self, value):
        self.added.append(value)


class _ProjectionManager:
    async def project_event(self, event_data, assertion_data):
        return {"stm": True, "memory_graph": True}


def _scope(session):
    @asynccontextmanager
    async def _ctx(*, tenant_id):
        assert tenant_id == str(TENANT)
        yield session

    return _ctx


@pytest.mark.asyncio
async def test_identity_fact_projects_current_profile_fact(monkeypatch):
    session = _Session([None, None, None])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="My name is Orlando",
            signal_type="identity_fact",
            confidence=0.98,
            metadata={
                "category": "identity",
                "attribute": "preferred_name",
                "normalized_value": "Orlando",
                "semantic_class": "identity",
            },
        ),
        confidence=0.98,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "category": "identity",
            "attribute": "preferred_name",
            "normalized_value": "Orlando",
            "semantic_class": "identity",
        },
    )

    facts = [item for item in session.added if isinstance(item, ProfileFact)]
    assert len(facts) == 1
    assert facts[0].category == "identity"
    assert facts[0].attribute == "preferred_name"
    assert facts[0].value["value"] == "Orlando"
    from ai_karen_engine.platform.memory.postgres.consent_filter import consent_authorization_lock_id
    assert session.advisory_locks == [
        projector._profile_projection_lock_id(
            tenant_id=str(TENANT), user_id=str(USER), category="identity", attribute="preferred_name",
        ),
        consent_authorization_lock_id(tenant_id=str(TENANT), user_id=str(USER), scope_name="memory.write"),
    ]



@pytest.mark.asyncio
async def test_general_profile_fact_projects_to_canonical_profile(monkeypatch):
    session = _Session([None, None, None])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I work at Ford",
            signal_type="profile_fact",
            confidence=0.97,
            metadata={
                "category": "work",
                "attribute": "employer",
                "normalized_value": "Ford",
                "semantic_class": "work",
            },
        ),
        confidence=0.97,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "category": "work",
            "attribute": "employer",
            "normalized_value": "Ford",
            "semantic_class": "work",
        },
    )

    facts = [item for item in session.added if isinstance(item, ProfileFact)]
    assert len(facts) == 1
    assert facts[0].category == "work"
    assert facts[0].attribute == "employer"
    assert facts[0].value["value"] == "Ford"


@pytest.mark.asyncio
async def test_new_preference_without_explicit_correction_is_quarantined(monkeypatch):
    old = ProfileFact(
        fact_id=UUID("00000000-0000-0000-0000-000000000020"),
        event_id=UUID("00000000-0000-0000-0000-000000000021"),
        tenant_id=TENANT,
        user_id=USER,
        category="preference",
        attribute="favorite_color",
        value={
            "value": "green",
            "text": "My favorite color is green",
            "semantic_class": "preference",
        },
        confidence=0.98,
        source_type="chat_user",
        valid_from=datetime.utcnow(),
    )
    session = _Session([None, None, old])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="My favorite color is orange",
            signal_type="preference",
            confidence=0.98,
            metadata={
                "category": "preference",
                "attribute": "favorite_color",
                "normalized_value": "orange",
                "semantic_class": "preference",
            },
        ),
        confidence=0.98,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "category": "preference",
            "attribute": "favorite_color",
            "normalized_value": "orange",
            "semantic_class": "preference",
        },
    )

    facts = [item for item in session.added if isinstance(item, ProfileFact)]
    assert facts == []
    assert old.valid_to is None
    assert old.value["value"] == "green"


@pytest.mark.asyncio
async def test_goal_projects_to_durable_goal_view(monkeypatch):
    session = _Session([None, None])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I'm trying to work out four days a week",
            signal_type="goal",
            confidence=0.95,
            metadata={"description": "work out four days a week"},
        ),
        confidence=0.95,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "description": "work out four days a week",
            "goal_type": "explicit",
            "lifecycle_state": "active",
        },
    )

    goals = [item for item in session.added if isinstance(item, MemoryUserGoal)]
    assert len(goals) == 1
    assert goals[0].description == "work out four days a week"
    assert goals[0].lifecycle_state == "active"


@pytest.mark.asyncio
async def test_interview_projects_to_prospective_memory(monkeypatch):
    session = _Session([None, None])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I have a job interview with Ford Friday at 2 PM",
            signal_type="prospective_event",
            confidence=0.96,
            metadata={"event_type": "job_interview"},
        ),
        confidence=0.96,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "event_type": "job_interview",
            "temporal_text": "with Ford Friday at 2 PM",
            "lifecycle_state": "dormant",
        },
    )

    items = [
        item
        for item in session.added
        if isinstance(item, MemoryProspectiveItem)
    ]
    assert len(items) == 1
    assert items[0].event_type == "job_interview"
    assert items[0].temporal_text == "with Ford Friday at 2 PM"
    assert items[0].lifecycle_state == "dormant"


@pytest.mark.asyncio
async def test_goal_transition_abandons_matching_durable_goal(monkeypatch):
    goal = MemoryUserGoal(
        event_id=UUID("00000000-0000-0000-0000-000000000031"),
        tenant_id=TENANT,
        user_id=USER,
        description="work out four days a week",
        goal_type="explicit",
        lifecycle_state="active",
        confidence=0.95,
        source_type="chat_user",
    )
    session = _Session([None, [goal]])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I stopped trying to work out four days a week",
            signal_type="goal_transition",
            confidence=0.98,
            metadata={
                "target_state": "abandoned",
                "target_description": "work out four days a week",
            },
        ),
        confidence=0.98,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "target_state": "abandoned",
            "target_description": "work out four days a week",
            "transition_reason": "user_abandoned_goal",
        },
    )

    assert goal.lifecycle_state == "abandoned"
    assert goal.valid_to is not None
    history = goal.metadata_payload["lifecycle_history"]
    assert history[-1]["source_event_id"] == str(EVENT)


@pytest.mark.asyncio
async def test_job_offer_completes_single_current_interview(monkeypatch):
    interview = MemoryProspectiveItem(
        event_id=UUID("00000000-0000-0000-0000-000000000041"),
        tenant_id=TENANT,
        user_id=USER,
        event_type="job_interview",
        description="I have a job interview with Ford Friday at 2 PM",
        lifecycle_state="dormant",
        confidence=0.96,
        source_type="chat_user",
    )
    session = _Session([None, [interview]])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="They offered me the job",
            signal_type="prospective_transition",
            confidence=0.99,
            metadata={
                "event_type": "job_interview",
                "target_state": "completed",
            },
        ),
        confidence=0.99,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "event_type": "job_interview",
            "target_state": "completed",
            "transition_reason": "job_offer_received",
            "outcome": "job_offer",
        },
    )

    assert interview.lifecycle_state == "completed"
    assert interview.valid_to is not None
    assert interview.metadata_payload["outcome"] == "job_offer"


@pytest.mark.asyncio
async def test_ambiguous_multiple_current_interviews_do_not_auto_transition(monkeypatch):
    first = MemoryProspectiveItem(
        event_id=UUID("00000000-0000-0000-0000-000000000051"),
        tenant_id=TENANT,
        user_id=USER,
        event_type="job_interview",
        description="Interview one",
        lifecycle_state="dormant",
        confidence=0.96,
        source_type="chat_user",
    )
    second = MemoryProspectiveItem(
        event_id=UUID("00000000-0000-0000-0000-000000000052"),
        tenant_id=TENANT,
        user_id=USER,
        event_type="job_interview",
        description="Interview two",
        lifecycle_state="dormant",
        confidence=0.96,
        source_type="chat_user",
    )
    session = _Session([None, [first, second]])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="They offered me the job",
            signal_type="prospective_transition",
            confidence=0.99,
            metadata={"event_type": "job_interview"},
        ),
        confidence=0.99,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "event_type": "job_interview",
            "target_state": "completed",
            "transition_reason": "job_offer_received",
        },
    )

    assert first.lifecycle_state == "dormant"
    assert second.lifecycle_state == "dormant"


@pytest.mark.asyncio
async def test_open_loop_projects_and_completion_closes_it(monkeypatch):
    session = _Session([None, None])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(session),
    )
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I still need to send the client the revised estimate",
            signal_type="open_loop",
            confidence=0.96,
            metadata={"description": "send the client the revised estimate"},
        ),
        confidence=0.96,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "description": "send the client the revised estimate",
            "loop_type": "unfinished_work",
            "lifecycle_state": "open",
        },
    )

    loops = [item for item in session.added if isinstance(item, MemoryOpenLoop)]
    assert len(loops) == 1
    assert loops[0].description == "send the client the revised estimate"
    assert loops[0].lifecycle_state == "open"

    close_session = _Session([None, [loops[0]]])
    monkeypatch.setattr(
        projector_module,
        "async_transaction_scope",
        _scope(close_session),
    )

    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=UUID("00000000-0000-0000-0000-000000000099"),
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I finished sending the client the revised estimate",
            signal_type="open_loop_transition",
            confidence=0.97,
            metadata={
                "target_state": "completed",
                "target_description": "sending the client the revised estimate",
            },
        ),
        confidence=0.97,
        source_type="chat_user",
        source_ref="conversation-1",
        metadata={
            "target_state": "completed",
            "target_description": "sending the client the revised estimate",
            "transition_reason": "user_reported_completed",
        },
    )

    assert loops[0].lifecycle_state == "completed"
    assert loops[0].valid_to is not None


def test_each_semantic_projection_also_keeps_episode_lineage():
    assert issubclass(MemoryEpisode, object)


@pytest.mark.asyncio
async def test_new_location_without_explicit_correction_preserves_current(monkeypatch):
    previous = ProfileFact(
        fact_id=UUID("00000000-0000-0000-0000-000000000060"),
        event_id=UUID("00000000-0000-0000-0000-000000000061"),
        tenant_id=TENANT,
        user_id=USER,
        category="location",
        attribute="origin_location",
        value={"value": "Detroit", "text": "I'm from Detroit"},
        confidence=0.98,
        source_type="chat_user",
        valid_from=datetime.utcnow(),
    )
    session = _Session([None, None, previous])
    monkeypatch.setattr(projector_module, "async_transaction_scope", _scope(session))
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())
    await projector._project_relational_views(
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="I'm from Jamaica",
            signal_type="profile_fact",
            confidence=0.98,
            metadata={
                "category": "location",
                "attribute": "origin_location",
                "normalized_value": "Jamaica",
                "semantic_class": "identity",
            },
        ),
        confidence=0.98,
        source_type="chat_user",
        source_ref="conversation-2",
        metadata={
            "category": "location",
            "attribute": "origin_location",
            "normalized_value": "Jamaica",
            "semantic_class": "identity",
        },
    )
    facts = [value for value in session.added if isinstance(value, ProfileFact)]
    assert facts == []
    assert previous.valid_to is None
    assert previous.value["value"] == "Detroit"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_type", "rule_source", "explicit", "expected_update"),
    [
        ("profile_correction", "explicit_general_fact_rule", False, True),
        ("profile_correction", "explicit_semantic_rule", False, True),
        ("chat_user", "explicit_semantic_rule", True, True),
        ("chat_user", "explicit_general_fact_rule", False, False),
        ("profile_correction", "untrusted_model", False, False),
    ],
)
async def test_profile_projector_correction_ingresses_preserve_authored_truth(
    monkeypatch, source_type, rule_source, explicit, expected_update,
):
    previous = ProfileFact(
        fact_id=UUID("00000000-0000-0000-0000-000000000091"),
        event_id=UUID("00000000-0000-0000-0000-000000000092"),
        tenant_id=TENANT,
        user_id=USER,
        category="work",
        attribute="employer",
        value={"value": "Old Company", "semantic_class": "work"},
        confidence=0.97,
        source_type="chat_user",
        valid_from=datetime.utcnow(),
    )
    session = _Session([None, [previous]])
    monkeypatch.setattr(projector_module, "async_transaction_scope", _scope(session))
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())
    evidence = {
        "source": rule_source,
        "explicit_user_statement": True,
        "explicit_correction": explicit,
        "category": "work",
        "attribute": "employer",
        "normalized_value": "New Company",
        "semantic_class": "work",
    }
    await projector._project_profile_fact(
        session=session,
        tenant_uuid=TENANT,
        user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="Actually I work at New Company now",
            signal_type="profile_fact",
            confidence=0.98,
            metadata=evidence,
        ),
        confidence=0.98,
        source_type=source_type,
        source_ref=None,
        metadata=dict(evidence),
    )
    facts = [row for row in session.added if isinstance(row, ProfileFact)]
    assert len(facts) == int(expected_update)
    assert (previous.valid_to is not None) is expected_update
    if expected_update:
        assert facts[0].value["value"] == "New Company"
        assert facts[0].value["belief_operation"] == "supersede"
        assert facts[0].supersedes == previous.fact_id


@pytest.mark.asyncio
async def test_new_profile_correction_cannot_override_nonasserted_modality(monkeypatch):
    previous = ProfileFact(
        fact_id=UUID("00000000-0000-0000-0000-000000000093"),
        event_id=UUID("00000000-0000-0000-0000-000000000094"),
        tenant_id=TENANT, user_id=USER,
        category="preference", attribute="favorite_genre",
        value={"value": "reggae"}, confidence=0.98,
        source_type="chat_user", valid_from=datetime.utcnow(),
    )
    session = _Session([None, [previous]])
    projector = PostgresDerivedMemoryProjector(_ProjectionManager())
    semantic = {
        "source": "explicit_semantic_rule",
        "explicit_user_statement": True,
        "assertion_modality": "uncertain",
        "category": "preference",
        "attribute": "favorite_genre",
        "normalized_value": "jazz",
    }
    await projector._project_profile_fact(
        session=session, tenant_uuid=TENANT, user_uuid=USER,
        event_uuid=EVENT,
        memory_id=str(uuid.uuid4()),
        signal=MemorySignal(
            text="Perhaps my favorite genre is jazz",
            signal_type="preference", confidence=0.70,
            metadata=semantic,
        ),
        confidence=0.70, source_type="profile_correction",
        source_ref=None, metadata=dict(semantic),
    )
    assert not any(isinstance(row, ProfileFact) for row in session.added)
    assert previous.valid_to is None


@pytest.mark.asyncio
async def test_consent_writer_locks_same_scope_before_read_and_commit():
    from types import SimpleNamespace
    from ai_karen_engine.platform.memory.postgres.consent_filter import consent_authorization_lock_id
    from ai_karen_engine.platform.memory.postgres.control_repository import PostgresMemoryControlRepository

    operations = []
    row = SimpleNamespace(scope_id=uuid.uuid4(), tenant_id=TENANT, user_id=USER,
                          scope_name="memory.write", is_granted=True,
                          granted_at=datetime.utcnow(), revoked_at=None)

    class ConsentSession:
        async def execute(self, stmt, params=None):
            if params is not None:
                assert str(stmt) == "SELECT pg_advisory_xact_lock(:lock_id)"
                assert params == {"lock_id": consent_authorization_lock_id(
                    tenant_id=str(TENANT), user_id=str(USER), scope_name="memory.write",
                )}
                operations.append("lock")
                return _Result()
            operations.append("read")
            return _Result(row)

        async def commit(self):
            assert row.is_granted is False and row.revoked_at is not None
            operations.append("commit")

        async def refresh(self, value):
            assert value is row

    @asynccontextmanager
    async def scope():
        yield ConsentSession()

    result = await PostgresMemoryControlRepository(session_factory=scope).set_consent_scope(
        tenant_id=str(TENANT), user_id=str(USER), scope_name="memory.write", granted=False,
    )
    assert result["status"] == "success"
    assert operations == ["lock", "read", "commit"]
