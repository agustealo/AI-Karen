"""CAL-02 live proof on real PostgreSQL.

Runs only when DATABASE_URL points at a disposable/local database with the
calendar migration applied. Exercises persistence, temporal representations,
revisions, idempotency, pagination, concurrency, restart read-back and RLS
isolation as a non-superuser role.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text

from ai_karen_engine.core.calendar.contracts import (
    CalendarEventCancel,
    CalendarEventCreate,
    CalendarEventUpdate,
)
from ai_karen_engine.persistence.postgres.engine import (
    get_postgres_engine,
    refresh_postgres_engine,
)
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarConflictError,
    CalendarEventRepository,
    CalendarNotFoundError,
)

DATABASE_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="DATABASE_URL required for live calendar proof",
)

SYNC_URL = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
TENANT_A = uuid4()
TENANT_B = uuid4()
OWNER_A = uuid4()
OWNER_B = uuid4()


def _admin():
    return create_engine(SYNC_URL, future=True)


@pytest.fixture(scope="module", autouse=True)
def provisioned():
    engine = _admin()
    try:
        with engine.begin() as conn:
            for tenant, label in ((TENANT_A, "cal-a"), (TENANT_B, "cal-b")):
                conn.execute(text("""
                    INSERT INTO public.tenants (id, name, slug, subscription_tier, settings, is_active)
                    VALUES (:id, :name, :slug, 'basic', '{}'::jsonb, true)
                """), {"id": tenant, "name": f"Calendar {label}", "slug": f"cal-{label}-{uuid4().hex[:8]}"})
            for owner, tenant, label in ((OWNER_A, TENANT_A, "a"), (OWNER_B, TENANT_A, "b")):
                conn.execute(text("""
                    INSERT INTO public.auth_users (user_id, email, tenant_id, roles)
                    VALUES (:id, :email, :tenant, '["user"]'::jsonb)
                """), {"id": owner, "email": f"cal-{label}-{uuid4().hex[:8]}@example.test", "tenant": tenant})
    finally:
        engine.dispose()
    yield
    engine = _admin()
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM public.personal_calendar_events WHERE tenant_id = ANY(:tenants)"
            ), {"tenants": [TENANT_A, TENANT_B]})
            conn.execute(text("DELETE FROM public.auth_users WHERE user_id = ANY(:owners)"),
                         {"owners": [OWNER_A, OWNER_B]})
            conn.execute(text("DELETE FROM public.tenants WHERE id = ANY(:tenants)"),
                         {"tenants": [TENANT_A, TENANT_B]})
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
async def _cleanup_engine_between_loops():
    """pytest-asyncio uses a fresh loop per test; never reuse pooled sockets."""
    yield
    try:
        await get_postgres_engine().cleanup()
    except Exception:  # pragma: no cover - best-effort disposal across loops
        pass


def _timed(delta_minutes: int = 0, *, key=None) -> CalendarEventCreate:
    base = datetime(2027, 2, 10, 9, 0, tzinfo=timezone.utc) + timedelta(minutes=delta_minutes)
    return CalendarEventCreate(
        idempotency_key=key or uuid4(), title=f"Event {delta_minutes}",
        timezone="UTC", starts_at=base, ends_at=base + timedelta(minutes=30),
    )


@pytest.mark.asyncio
async def test_create_replay_receipt_and_duplicate_submission():
    repo = CalendarEventRepository()
    payload = _timed(0)
    event, receipt = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A, payload=payload, correlation_id="it-create",
    )
    again, again_receipt = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A, payload=payload, correlation_id="it-create",
    )
    assert again.id == event.id
    assert again_receipt.revision == receipt.revision == 1
    assert again_receipt.idempotency_key == payload.idempotency_key
    loaded = await repo.get(tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id)
    assert loaded.title == event.title and loaded.revision == 1
    with _admin().connect() as conn:
        count = conn.execute(text("""
            SELECT count(*) FROM public.personal_calendar_mutation_receipts
            WHERE tenant_id = :t AND owner_id = :o AND idempotency_key = :k
        """), {"t": TENANT_A, "o": OWNER_A, "k": payload.idempotency_key}).scalar_one()
    assert count == 1


@pytest.mark.asyncio
async def test_idempotency_conflict_on_changed_payload():
    repo = CalendarEventRepository()
    payload = _timed(60)
    await repo.create(tenant_id=TENANT_A, owner_id=OWNER_A, payload=payload,
                      correlation_id="it-key")
    changed = payload.model_copy(update={"title": "Different"})
    with pytest.raises(CalendarConflictError):
        await repo.create(tenant_id=TENANT_A, owner_id=OWNER_A, payload=changed,
                          correlation_id="it-key")


@pytest.mark.asyncio
async def test_patch_semantics_stale_revision_and_terminal_cancel():
    repo = CalendarEventRepository()
    event, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A, payload=_timed(120), correlation_id="it-patch",
    )
    updated, receipt = await repo.update(
        tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id,
        payload=CalendarEventUpdate(
            idempotency_key=uuid4(), expected_revision=1,
            title="Renamed", description=None,
        ),
        correlation_id="it-patch",
    )
    assert updated.title == "Renamed" and updated.revision == 2
    assert updated.description == ""
    # Same change, different key, stale revision: conflict, never 422.
    with pytest.raises(CalendarConflictError):
        await repo.update(
            tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id,
            payload=CalendarEventUpdate(
                idempotency_key=uuid4(), expected_revision=1, title="Renamed",
            ),
            correlation_id="it-patch",
        )
    with pytest.raises(CalendarConflictError):
        await repo.update(
            tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id,
            payload=CalendarEventUpdate(
                idempotency_key=uuid4(), expected_revision=1, title="Stale",
            ),
            correlation_id="it-patch",
        )
    cancelled, cancel_receipt = await repo.cancel(
        tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id,
        payload=CalendarEventCancel(idempotency_key=uuid4(), expected_revision=2),
        correlation_id="it-cancel",
    )
    assert cancelled.status == "cancelled" and cancel_receipt.revision == 3
    with pytest.raises(CalendarConflictError):
        await repo.update(
            tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id,
            payload=CalendarEventUpdate(
                idempotency_key=uuid4(), expected_revision=3, title="Late",
            ),
            correlation_id="it-cancel",
        )


@pytest.mark.asyncio
async def test_all_day_cross_midnight_and_window_membership():
    repo = CalendarEventRepository()
    all_day, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Vacation", timezone="America/Los_Angeles",
            start_date=date(2027, 3, 1), end_date=date(2027, 3, 4),
        ),
        correlation_id="it-tz",
    )
    overnight, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Night shift", timezone="Europe/Berlin",
            starts_at=datetime(2027, 3, 10, 23, 0, tzinfo=timezone.utc),
            ends_at=datetime(2027, 3, 11, 1, 0, tzinfo=timezone.utc),
        ),
        correlation_id="it-tz",
    )
    inside, cursor, has_more = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=datetime(2027, 3, 2, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 3, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=10, cursor=None,
    )
    assert {item.id for item in inside} == {all_day.id}
    assert has_more is False and cursor is None
    overnight_window, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=datetime(2027, 3, 11, 0, 30, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 11, 0, 45, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=10, cursor=None,
    )
    assert [item.id for item in overnight_window] == [overnight.id]
    outside, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=datetime(2027, 3, 5, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 6, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=10, cursor=None,
    )
    assert all_day.id not in {item.id for item in outside}


@pytest.mark.asyncio
async def test_all_day_event_visible_across_dateline_in_viewers_civil_day():
    """A Jan 1 Honolulu birthday must appear on Jan 1 as seen from Kiritimati."""
    repo = CalendarEventRepository()
    birthday, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Birthday",
            timezone="Pacific/Honolulu",
            start_date=date(2027, 1, 1), end_date=date(2027, 1, 2),
        ),
        correlation_id="it-dateline",
    )
    # Jan 1 in Kiritimati (UTC+14) spans 2026-12-31T10:00Z..2027-01-01T10:00Z.
    window_start = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
    window_end = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
    visible, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=window_start, window_end=window_end,
        viewer_timezone="Pacific/Kiritimati",
        include_cancelled=False, limit=10, cursor=None,
    )
    assert birthday.id in {item.id for item in visible}
    # The same instants are Dec 31 in Honolulu: a Jan 1 civil-day event is not
    # part of that window when the viewer's zone differs.
    honolulu_view, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=window_start, window_end=window_end,
        viewer_timezone="Pacific/Honolulu",
        include_cancelled=False, limit=10, cursor=None,
    )
    assert birthday.id not in {item.id for item in honolulu_view}


@pytest.mark.asyncio
async def test_all_day_event_visible_for_intraday_window_end():
    """A window ending mid-day in the viewer zone still touches that civil day."""
    repo = CalendarEventRepository()
    event, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Conference day",
            timezone="UTC",
            start_date=date(2027, 3, 2), end_date=date(2027, 3, 3),
        ),
        correlation_id="it-intraday",
    )
    intraday, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=datetime(2027, 3, 2, 9, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 2, 17, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=10, cursor=None,
    )
    assert event.id in {item.id for item in intraday}
    prior_day, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_A,
        window_start=datetime(2027, 3, 1, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 3, 2, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=10, cursor=None,
    )
    assert event.id not in {item.id for item in prior_day}


@pytest.mark.asyncio
async def test_cursor_pagination_never_silently_truncates():
    repo = CalendarEventRepository()
    created = []
    for offset in (600, 620, 640):
        event, _ = await repo.create(
            tenant_id=TENANT_B, owner_id=OWNER_A, payload=_timed(offset),
            correlation_id="it-page",
        )
        created.append(event.id)
    first, cursor, has_more = await repo.list_owned(
        tenant_id=TENANT_B, owner_id=OWNER_A,
        window_start=datetime(2027, 2, 10, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 2, 11, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=2, cursor=None,
    )
    assert len(first) == 2 and has_more is True and cursor
    second, cursor2, has_more2 = await repo.list_owned(
        tenant_id=TENANT_B, owner_id=OWNER_A,
        window_start=datetime(2027, 2, 10, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 2, 11, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=2, cursor=cursor,
    )
    assert len(second) == 1 and has_more2 is False and cursor2 is None
    assert [item.id for item in first + second] == created


@pytest.mark.asyncio
async def test_all_day_pagination_cursor_matches_sql_ordering():
    """Ambiguous local midnight must not repeat an event across cursor pages."""
    repo = CalendarEventRepository()
    all_day, _ = await repo.create(
        tenant_id=TENANT_B, owner_id=OWNER_B,
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Havana holiday",
            timezone="America/Havana",
            start_date=date(2026, 11, 1), end_date=date(2026, 11, 2),
        ),
        correlation_id="it-ambig",
    )
    later = CalendarEventCreate(
        idempotency_key=uuid4(), title="Later meeting", timezone="UTC",
        starts_at=datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 11, 1, 13, 0, tzinfo=timezone.utc),
    )
    meeting, _ = await repo.create(
        tenant_id=TENANT_B, owner_id=OWNER_B, payload=later,
        correlation_id="it-ambig",
    )
    first, cursor, has_more = await repo.list_owned(
        tenant_id=TENANT_B, owner_id=OWNER_B,
        window_start=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=1, cursor=None,
    )
    assert len(first) == 1 and has_more is True and cursor
    second, cursor2, has_more2 = await repo.list_owned(
        tenant_id=TENANT_B, owner_id=OWNER_B,
        window_start=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=False, limit=1, cursor=cursor,
    )
    assert len(second) == 1 and has_more2 is False and cursor2 is None
    assert [item.id for item in first + second] == [all_day.id, meeting.id]


@pytest.mark.asyncio
async def test_concurrent_updates_produce_exactly_one_winner():
    repo = CalendarEventRepository()
    event, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A, payload=_timed(300), correlation_id="it-race",
    )

    async def attempt(title: str):
        try:
            saved, _ = await repo.update(
                tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id,
                payload=CalendarEventUpdate(
                    idempotency_key=uuid4(), expected_revision=1, title=title,
                ),
                correlation_id="it-race",
            )
            return saved.title
        except CalendarConflictError:
            return None

    results = await asyncio.gather(attempt("Winner A"), attempt("Winner B"))
    assert sum(result is not None for result in results) == 1
    final = await repo.get(tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id)
    assert final.revision == 2
    assert final.title in {"Winner A", "Winner B"}


@pytest.mark.asyncio
async def test_restart_read_back_from_new_engine():
    repo = CalendarEventRepository()
    event, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A, payload=_timed(900), correlation_id="it-restart",
    )
    await get_postgres_engine().cleanup()
    refresh_postgres_engine()
    reloaded = await repo.get(tenant_id=TENANT_A, owner_id=OWNER_A, event_id=event.id)
    assert reloaded.id == event.id and reloaded.title == event.title


@pytest.mark.asyncio
async def test_cross_owner_and_cross_tenant_are_not_found():
    repo = CalendarEventRepository()
    event, _ = await repo.create(
        tenant_id=TENANT_A, owner_id=OWNER_A, payload=_timed(1200), correlation_id="it-scope",
    )
    with pytest.raises(CalendarNotFoundError):
        await repo.get(tenant_id=TENANT_A, owner_id=OWNER_B, event_id=event.id)
    with pytest.raises(CalendarNotFoundError):
        await repo.get(tenant_id=TENANT_B, owner_id=OWNER_A, event_id=event.id)
    scoped, _, _ = await repo.list_owned(
        tenant_id=TENANT_A, owner_id=OWNER_B,
        window_start=datetime(2027, 2, 10, 0, 0, tzinfo=timezone.utc),
        window_end=datetime(2027, 2, 11, 0, 0, tzinfo=timezone.utc),
        viewer_timezone="UTC", include_cancelled=True, limit=10, cursor=None,
    )
    assert scoped == []


def test_rls_hides_rows_from_an_unnamed_tenant_under_a_restricted_role():
    """Non-superuser, NOBYPASSRLS role: tenant context decides visibility."""
    engine = _admin()
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                DO $$ BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'karen_rls_tester') THEN
                        CREATE ROLE karen_rls_tester LOGIN;
                    END IF;
                END $$;
            """))
            conn.execute(text("GRANT USAGE ON SCHEMA public TO karen_rls_tester"))
            # The local postgres role owns this test role but is not a superuser;
            # membership is what makes SET ROLE legal here.
            conn.execute(text("GRANT karen_rls_tester TO postgres"))
            conn.execute(text(
                "GRANT SELECT ON public.personal_calendar_events TO karen_rls_tester"
            ))
            conn.execute(text(
                "GRANT SELECT ON public.personal_calendar_mutation_receipts TO karen_rls_tester"
            ))
        with engine.connect() as conn:
            conn.execute(text("SET ROLE karen_rls_tester"))
            conn.execute(text(
                "SELECT set_config('app.current_tenant_id', :t, false)"
            ), {"t": str(TENANT_B)})
            hidden = conn.execute(text(
                "SELECT count(*) FROM public.personal_calendar_events WHERE tenant_id = :t"
            ), {"t": TENANT_A}).scalar_one()
            assert hidden == 0, "RLS must hide another tenant's calendar rows"
            conn.execute(text(
                "SELECT set_config('app.current_tenant_id', :t, false)"
            ), {"t": str(TENANT_A)})
            visible = conn.execute(text(
                "SELECT count(*) FROM public.personal_calendar_events WHERE tenant_id = :t"
            ), {"t": TENANT_A}).scalar_one()
            assert visible >= 1, "own-tenant rows remain visible under RLS"
            conn.execute(text("RESET ROLE"))
    finally:
        engine.dispose()
