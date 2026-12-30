"""CAL-06R1 live proof: unified agenda over real PostgreSQL.

Proves the projection-facing defects on the real repository rather than a fake:
recurring series are consumed as already-expanded canonical occurrences (exactly
once, never re-expanded from a generated occurrence id), cancelled occurrences
stay excluded, overridden occurrences keep their authoritative time, and the
advertised actions follow the caller's real write authority.

Runs only when DATABASE_URL points at a disposable/local database with the
calendar migration applied.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, text

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.core.calendar.agenda import AgendaSourceType, TemporalAgendaService
from ai_karen_engine.core.calendar.contracts import (
    CalendarEventCreate,
    OccurrenceCancel,
    OccurrenceOverride,
)
from ai_karen_engine.persistence.postgres.engine import (
    get_postgres_engine,
)
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarEventRepository,
)

DATABASE_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="DATABASE_URL required for live agenda proof",
)

SYNC_URL = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
TENANT = uuid4()
OWNER = uuid4()
NY = ZoneInfo("America/New_York")


def _engine():
    return create_engine(SYNC_URL, future=True)


@pytest.fixture(scope="module", autouse=True)
def provisioned():
    engine = _engine()
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO public.tenants (id, name, slug, subscription_tier, settings, is_active)
                VALUES (:id, :name, :slug, 'basic', '{}'::jsonb, true)
            """), {"id": TENANT, "name": "cal06r1", "slug": f"cal06r1-{uuid4().hex[:8]}"})
            conn.execute(text("""
                INSERT INTO public.auth_users (user_id, email, tenant_id, roles)
                VALUES (:id, :email, :tenant, '["user"]'::jsonb)
            """), {
                "id": OWNER, "email": f"cal06r1-{uuid4().hex[:8]}@example.test",
                "tenant": TENANT,
            })
    finally:
        engine.dispose()
    yield
    engine = _engine()
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM public.personal_calendar_events WHERE tenant_id = :t"
            ), {"t": TENANT})
            conn.execute(text("DELETE FROM public.auth_users WHERE user_id = :o"), {"o": OWNER})
            conn.execute(text("DELETE FROM public.tenants WHERE id = :t"), {"t": TENANT})
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
async def _close_engine_between_loops():
    """pytest-asyncio uses a fresh loop per test; drop pooled sockets."""
    yield
    try:
        await get_postgres_engine().cleanup()
    except Exception:  # pragma: no cover - best effort
        pass


def _principal(*, permissions: list[str]) -> UserData:
    return UserData(
        user_id=str(OWNER), tenant_id=str(TENANT), is_active=True,
        roles=["user"], permissions=permissions,
    )


def _agenda(*, check=None) -> TemporalAgendaService:
    from ai_karen_engine.services.calendar_events import CalendarEventService

    return TemporalAgendaService(
        calendar_service=CalendarEventService(CalendarEventRepository()),
        planner_service=None,
        definition_service=None,
        job_service=None,
        permission_check=check,
    )


@pytest.mark.asyncio
async def test_recurring_series_appears_exactly_once_with_stable_identity():
    repo = CalendarEventRepository()
    anchor = datetime(2027, 3, 5, 7, 0, tzinfo=NY)
    series, _ = await repo.create(
        tenant_id=TENANT, owner_id=OWNER, correlation_id=f"cal06r1-{uuid4().hex}",
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Jamaica news briefing",
            timezone="America/New_York", starts_at=anchor,
            ends_at=anchor + timedelta(hours=1), recurrence_rule="FREQ=DAILY;COUNT=5",
        ),
    )
    window_start = datetime(2027, 3, 5, 0, 0, tzinfo=NY)
    window_end = datetime(2027, 3, 8, 0, 0, tzinfo=NY)

    page = await _agenda().agenda(
        user=_principal(permissions=["calendar:read"]),
        window_start=window_start, window_end=window_end,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    )

    calendar_status = page.sources[0]
    assert calendar_status.status == "ok"
    assert calendar_status.complete is True, calendar_status.error
    assert page.partial is False

    # Three occurrences fall inside the window; each appears once.
    keys = [item.occurrence_id for item in page.items]
    assert keys == ["20270305T120000Z", "20270306T120000Z", "20270307T120000Z"]
    assert len(set(keys)) == len(keys)
    assert {item.source_id for item in page.items} == {str(series.id)}
    assert [item.starts_at for item in page.items] == [
        anchor.astimezone(ZoneInfo("UTC")),
        (anchor + timedelta(days=1)).astimezone(ZoneInfo("UTC")),
        (anchor + timedelta(days=2)).astimezone(ZoneInfo("UTC")),
    ]
    assert all(item.blocks_availability for item in page.items)


@pytest.mark.asyncio
async def test_cancelled_and_overridden_occurrences_keep_their_effects():
    repo = CalendarEventRepository()
    anchor = datetime(2027, 4, 6, 9, 0, tzinfo=NY)
    series, _ = await repo.create(
        tenant_id=TENANT, owner_id=OWNER, correlation_id=f"cal06r1-{uuid4().hex}",
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Series with exceptions",
            timezone="America/New_York", starts_at=anchor,
            ends_at=anchor + timedelta(hours=1), recurrence_rule="FREQ=DAILY;COUNT=4",
        ),
    )
    await repo.cancel_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key="20270407T130000Z",
        payload=OccurrenceCancel(
            idempotency_key=uuid4(), expected_series_revision=series.revision,
        ),
        correlation_id=f"cal06r1-{uuid4().hex}",
    )
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    moved = anchor + timedelta(days=2, hours=6)
    await repo.override_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key="20270408T130000Z",
        payload=OccurrenceOverride(
            idempotency_key=uuid4(), expected_series_revision=current.revision,
            starts_at=moved, ends_at=moved + timedelta(hours=1),
        ),
        correlation_id=f"cal06r1-{uuid4().hex}",
    )

    window_start = datetime(2027, 4, 6, 0, 0, tzinfo=NY)
    window_end = datetime(2027, 4, 10, 0, 0, tzinfo=NY)
    page = await _agenda().agenda(
        user=_principal(permissions=["calendar:read"]),
        window_start=window_start, window_end=window_end,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    )

    assert page.sources[0].complete is True
    keys = [item.occurrence_id for item in page.items]
    assert "20270407T130000Z" not in keys, "cancelled occurrence must stay excluded"
    assert keys == ["20270406T130000Z", "20270408T130000Z", "20270409T130000Z"]
    overridden = next(i for i in page.items if i.occurrence_id == "20270408T130000Z")
    assert overridden.starts_at == moved.astimezone(ZoneInfo("UTC"))


@pytest.mark.asyncio
async def test_advertised_actions_follow_real_write_authority():
    repo = CalendarEventRepository()
    anchor = datetime(2027, 5, 4, 8, 0, tzinfo=NY)
    await repo.create(
        tenant_id=TENANT, owner_id=OWNER, correlation_id=f"cal06r1-{uuid4().hex}",
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Single meeting",
            timezone="America/New_York", starts_at=anchor,
            ends_at=anchor + timedelta(hours=1),
        ),
    )
    window_start = datetime(2027, 5, 4, 0, 0, tzinfo=NY)
    window_end = datetime(2027, 5, 5, 0, 0, tzinfo=NY)
    principal = _principal(permissions=["calendar:read"])

    read_only = await _agenda(check=lambda user, permission: False).agenda(
        user=principal, window_start=window_start, window_end=window_end,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    )
    writable = await _agenda(check=lambda user, permission: True).agenda(
        user=principal, window_start=window_start, window_end=window_end,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
    )
    gated = await _agenda(check=lambda user, permission: True).agenda(
        user=principal, window_start=window_start, window_end=window_end,
        timezone="America/New_York", sources=[AgendaSourceType.CALENDAR],
        calendar_write_enabled=False,
    )

    target = next(i for i in read_only.items if i.title == "Single meeting")
    assert target.allowed_actions == ["open"]
    target = next(i for i in writable.items if i.title == "Single meeting")
    assert target.allowed_actions == ["open", "edit", "reschedule", "cancel"]
    target = next(i for i in gated.items if i.title == "Single meeting")
    assert target.allowed_actions == ["open"]
