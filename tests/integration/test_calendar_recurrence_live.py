"""CAL-04 live proof: durable recurrence, exceptions and split on PostgreSQL."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, text

from ai_karen_engine.core.calendar.contracts import (
    CalendarEventCreate,
    CalendarEventUpdate,
    OccurrenceCancel,
    OccurrenceOverride,
    SeriesSplit,
)
from ai_karen_engine.persistence.postgres.engine import get_postgres_engine
from ai_karen_engine.persistence.repositories.calendar_event_repository import (
    CalendarConflictError,
    CalendarEventRepository,
)

DATABASE_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="DATABASE_URL required for live recurrence proof",
)
SYNC_URL = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
TENANT = uuid4()
OTHER_TENANT = uuid4()
OWNER = uuid4()
OTHER_OWNER = uuid4()
NY = ZoneInfo("America/New_York")


def _engine():
    return create_engine(SYNC_URL, future=True)


@pytest.fixture(scope="module", autouse=True)
def provisioned():
    engine = _engine()
    try:
        with engine.begin() as conn:
            for tenant, slug in ((TENANT, "cal04-a"), (OTHER_TENANT, "cal04-b")):
                conn.execute(text("""
                    INSERT INTO public.tenants (id, name, slug, subscription_tier, settings, is_active)
                    VALUES (:id, :name, :slug, 'basic', '{}'::jsonb, true)
                """), {"id": tenant, "name": slug, "slug": f"{slug}-{uuid4().hex[:8]}"})
            for owner, tenant, label in ((OWNER, TENANT, "a"), (OTHER_OWNER, OTHER_TENANT, "b")):
                conn.execute(text("""
                    INSERT INTO public.auth_users (user_id, email, tenant_id, roles)
                    VALUES (:id, :email, :tenant, '["user"]'::jsonb)
                """), {
                    "id": owner, "email": f"cal04-{label}-{uuid4().hex[:8]}@example.test",
                    "tenant": tenant,
                })
    finally:
        engine.dispose()
    yield
    engine = _engine()
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM public.personal_calendar_events WHERE tenant_id = ANY(:t)"
            ), {"t": [TENANT, OTHER_TENANT]})
            conn.execute(text("DELETE FROM public.auth_users WHERE user_id = ANY(:o)"),
                         {"o": [OWNER, OTHER_OWNER]})
            conn.execute(text("DELETE FROM public.tenants WHERE id = ANY(:t)"),
                         {"t": [TENANT, OTHER_TENANT]})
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


async def _series(repo: CalendarEventRepository, *, rule: str,
                  anchor: datetime | None = None):
    start = anchor or datetime(2027, 3, 1, 9, 0, tzinfo=NY)
    return await repo.create(
        tenant_id=TENANT, owner_id=OWNER, correlation_id=f"cal04-{uuid4().hex}",
        payload=CalendarEventCreate(
            idempotency_key=uuid4(), title="Recurring fixture",
            timezone="America/New_York", starts_at=start,
            ends_at=start + timedelta(hours=1), recurrence_rule=rule,
        ),
    )


async def _list(repo: CalendarEventRepository, start: datetime, end: datetime,
                *, include_cancelled: bool = False):
    items, _, _ = await repo.list_owned(
        tenant_id=TENANT, owner_id=OWNER, window_start=start, window_end=end,
        viewer_timezone="America/New_York", include_cancelled=include_cancelled,
        limit=200, cursor=None,
    )
    return items


@pytest.mark.asyncio
async def test_weekly_series_expands_with_dst_stable_local_time():
    repo = CalendarEventRepository()
    series, _ = await _series(
        repo, rule="FREQ=WEEKLY;BYDAY=SU;COUNT=4",
        anchor=datetime(2026, 10, 25, 9, 0, tzinfo=NY),
    )
    items = await _list(
        repo, datetime(2026, 10, 20, tzinfo=timezone.utc),
        datetime(2026, 11, 20, tzinfo=timezone.utc),
    )
    mine = [i for i in items if i.series_id == series.id]
    assert [i.occurrence_key for i in mine] == [
        "20261025T130000Z", "20261101T140000Z",
        "20261108T140000Z", "20261115T140000Z",
    ]
    assert mine[1].starts_at == datetime(2026, 11, 1, 14, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_occurrence_cancel_is_hidden_replayable_and_revision_guarded():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=3")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 3, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]
    payload = OccurrenceCancel(
        idempotency_key=uuid4(), expected_series_revision=series.revision,
    )
    occurrence, receipt = await repo.cancel_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[1], payload=payload, correlation_id="cal04-cancel",
    )
    assert occurrence.status == "cancelled"
    replay, replay_receipt = await repo.cancel_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[1], payload=payload, correlation_id="cal04-cancel",
    )
    assert replay.occurrence_key == occurrence.occurrence_key
    assert replay_receipt.persisted_at == receipt.persisted_at

    hidden = await _list(repo, *window)
    assert keys[1] not in [i.occurrence_key for i in hidden if i.series_id == series.id]
    shown = await _list(repo, *window, include_cancelled=True)
    cancelled = [i for i in shown if i.occurrence_key == keys[1]]
    assert cancelled and cancelled[0].status == "cancelled"

    with pytest.raises(CalendarConflictError):
        await repo.cancel_occurrence(
            tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
            occurrence_key=keys[2], payload=OccurrenceCancel(
                idempotency_key=uuid4(), expected_series_revision=series.revision,
            ), correlation_id="cal04-stale",
        )


@pytest.mark.asyncio
async def test_override_changes_only_one_occurrence():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=3")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 3, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    _, receipt = await repo.override_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[1], correlation_id="cal04-override",
        payload=OccurrenceOverride(
            idempotency_key=uuid4(),
            expected_series_revision=current.revision,
            title="Moved occurrence", location="Room 4",
            starts_at=datetime(2027, 3, 2, 16, 0, tzinfo=NY),
            ends_at=datetime(2027, 3, 2, 17, 0, tzinfo=NY),
        ),
    )
    assert receipt.operation == "override"
    items = await _list(repo, *window)
    mine = {i.occurrence_key: i for i in items if i.series_id == series.id}
    assert mine[keys[1]].title == "Moved occurrence"
    assert mine[keys[1]].starts_at == datetime(2027, 3, 2, 21, tzinfo=timezone.utc)
    assert mine[keys[0]].title == "Recurring fixture"


@pytest.mark.asyncio
async def test_split_truncates_original_and_continues_with_receipt():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=5")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 4, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    split_payload = SeriesSplit(
        idempotency_key=uuid4(), expected_revision=current.revision,
        occurrence_key=keys[3], title="Continues differently",
    )
    original, new_event, receipt = await repo.split_series(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        payload=split_payload, correlation_id="cal04-split",
    )
    assert receipt.operation == "split"
    assert original.recurrence_rule == "FREQ=DAILY;COUNT=3"
    assert new_event.recurrence_rule == "FREQ=DAILY;COUNT=2"
    assert new_event.title == "Continues differently"
    assert new_event.starts_at == datetime(2027, 3, 4, 14, tzinfo=timezone.utc)

    replay_original, replay_new, _ = await repo.split_series(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        payload=split_payload, correlation_id="cal04-split",
    )
    assert replay_new.id == new_event.id == replay_new.id
    assert replay_original.revision == original.revision

    items = await _list(repo, *window)
    original_keys = [i.occurrence_key for i in items if i.series_id == series.id]
    continued_keys = [i.occurrence_key for i in items if i.series_id == new_event.id]
    assert original_keys == keys[:3]
    assert continued_keys == keys[3:]


@pytest.mark.asyncio
async def test_split_moves_future_exceptions_to_the_new_series():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=5")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 4, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    await repo.cancel_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[3], correlation_id="cal04-split-cancel",
        payload=OccurrenceCancel(
            idempotency_key=uuid4(), expected_series_revision=current.revision,
        ),
    )
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    await repo.override_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[4], correlation_id="cal04-split-override",
        payload=OccurrenceOverride(
            idempotency_key=uuid4(), expected_series_revision=current.revision,
            title="Future override",
        ),
    )
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    original, new_event, _ = await repo.split_series(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        correlation_id="cal04-split-exceptions",
        payload=SeriesSplit(
            idempotency_key=uuid4(), expected_revision=current.revision,
            occurrence_key=keys[2],
        ),
    )
    assert original.recurrence_rule == "FREQ=DAILY;COUNT=2"
    assert new_event.recurrence_rule == "FREQ=DAILY;COUNT=3"
    moved = await repo.list_occurrences(
        tenant_id=TENANT, owner_id=OWNER, series_id=new_event.id,
        window_start=datetime(2027, 3, 1, tzinfo=timezone.utc),
        window_end=datetime(2027, 4, 10, tzinfo=timezone.utc),
        viewer_timezone="America/New_York", include_cancelled=True,
    )
    by_key = {item.occurrence_key: item for item in moved}
    assert by_key[keys[3]].status == "cancelled"
    assert by_key[keys[4]].title == "Future override"
    assert keys[4] not in {
        item.occurrence_key for item in await _list(repo, *window)
        if item.series_id == original.id
    }


@pytest.mark.asyncio
async def test_series_rule_edit_leaves_stale_overrides_inert():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=2")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 3, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    await repo.override_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[0], correlation_id="cal04-edit-override",
        payload=OccurrenceOverride(
            idempotency_key=uuid4(), expected_series_revision=current.revision,
            title="Stale override",
        ),
    )
    current = await repo.get(tenant_id=TENANT, owner_id=OWNER, event_id=series.id)
    await repo.update(
        tenant_id=TENANT, owner_id=OWNER, event_id=series.id,
        correlation_id="cal04-edit-rule",
        payload=CalendarEventUpdate(
            idempotency_key=uuid4(), expected_revision=current.revision,
            recurrence_rule="FREQ=WEEKLY;BYDAY=TU;COUNT=2",
        ),
    )
    edited = await _list(repo, datetime(2027, 3, 1, tzinfo=timezone.utc),
                          datetime(2027, 3, 20, tzinfo=timezone.utc))
    mine = [item for item in edited if item.series_id == series.id]
    assert mine and all(item.title == "Recurring fixture" for item in mine)


async def test_cross_owner_and_cross_tenant_mutations_are_rejected():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=2")
    with pytest.raises(Exception):
        await repo.get(tenant_id=TENANT, owner_id=OTHER_OWNER, event_id=series.id)
    with pytest.raises(Exception):
        await repo.cancel_occurrence(
            tenant_id=TENANT, owner_id=OTHER_OWNER, series_id=series.id,
            occurrence_key="20990101T000000Z",
            correlation_id="cal04-isolation",
            payload=OccurrenceCancel(
                idempotency_key=uuid4(), expected_series_revision=series.revision,
            ),
        )


@pytest.mark.asyncio
async def test_pagination_has_no_missing_or_duplicate_occurrences():
    tenant, owner = uuid4(), uuid4()
    engine = _engine()
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO public.tenants (id, name, slug, subscription_tier, settings, is_active)
                VALUES (:id, :name, :slug, 'basic', '{}'::jsonb, true)
            """), {"id": tenant, "name": "cal04-page", "slug": f"cal04-page-{uuid4().hex[:8]}"})
            conn.execute(text("""
                INSERT INTO public.auth_users (user_id, email, tenant_id, roles)
                VALUES (:id, :email, :tenant, '["user"]'::jsonb)
            """), {
                "id": owner, "email": f"cal04-page-{uuid4().hex[:8]}@example.test",
                "tenant": tenant,
            })
        repo = CalendarEventRepository()
        series, _ = await repo.create(
            tenant_id=tenant, owner_id=owner, correlation_id="cal04-page-series",
            payload=CalendarEventCreate(
                idempotency_key=uuid4(), title="Paged series",
                timezone="America/New_York",
                starts_at=datetime(2027, 3, 1, 9, 0, tzinfo=NY),
                ends_at=datetime(2027, 3, 1, 10, 0, tzinfo=NY),
                recurrence_rule="FREQ=DAILY;COUNT=3",
            ),
        )
        for offset in (10, 12):
            start = datetime(2027, 3, offset, 15, 0, tzinfo=NY)
            await repo.create(
                tenant_id=tenant, owner_id=owner, correlation_id=f"cal04-page-{offset}",
                payload=CalendarEventCreate(
                    idempotency_key=uuid4(), title=f"Single {offset}",
                    timezone="America/New_York", starts_at=start,
                    ends_at=start + timedelta(hours=1),
                ),
            )
        window_start = datetime(2027, 3, 1, tzinfo=timezone.utc)
        window_end = datetime(2027, 3, 20, tzinfo=timezone.utc)
        seen: list[str] = []
        cursor = None
        while True:
            items, cursor, has_more = await repo.list_owned(
                tenant_id=tenant, owner_id=owner, window_start=window_start,
                window_end=window_end, viewer_timezone="America/New_York",
                include_cancelled=False, limit=2, cursor=cursor,
            )
            seen.extend(str(item.id) for item in items)
            if not has_more:
                break
        assert len(seen) == len(set(seen)) == 5
        full, _, _ = await repo.list_owned(
            tenant_id=tenant, owner_id=owner, window_start=window_start,
            window_end=window_end, viewer_timezone="America/New_York",
            include_cancelled=False, limit=200, cursor=None,
        )
        assert {str(item.id) for item in full} == set(seen)
        assert len({item.occurrence_key for item in full if item.series_id == series.id}) == 3
    finally:
        with engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM public.personal_calendar_events WHERE tenant_id = :t"
            ), {"t": tenant})
            conn.execute(text("DELETE FROM public.auth_users WHERE user_id = :o"), {"o": owner})
            conn.execute(text("DELETE FROM public.tenants WHERE id = :t"), {"t": tenant})
        engine.dispose()


@pytest.mark.asyncio
async def test_idempotency_key_reuse_with_a_different_payload_conflicts():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=2")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 3, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]
    key = uuid4()
    await repo.cancel_occurrence(
        tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
        occurrence_key=keys[1], correlation_id="cal04-conflict-a",
        payload=OccurrenceCancel(
            idempotency_key=key, expected_series_revision=series.revision,
        ),
    )
    with pytest.raises(CalendarConflictError):
        await repo.cancel_occurrence(
            tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
            occurrence_key=keys[0], correlation_id="cal04-conflict-b",
            payload=OccurrenceCancel(
                idempotency_key=key, expected_series_revision=series.revision,
            ),
        )


@pytest.mark.asyncio
async def test_occurrence_actions_have_one_winner_under_concurrency():
    repo = CalendarEventRepository()
    series, _ = await _series(repo, rule="FREQ=DAILY;COUNT=2")
    window = (datetime(2027, 3, 1, tzinfo=timezone.utc),
              datetime(2027, 3, 10, tzinfo=timezone.utc))
    items = await _list(repo, *window)
    keys = [i.occurrence_key for i in items if i.series_id == series.id]

    async def attempt() -> bool:
        try:
            await repo.cancel_occurrence(
                tenant_id=TENANT, owner_id=OWNER, series_id=series.id,
                occurrence_key=keys[1], correlation_id=f"cal04-race-{uuid4().hex}",
                payload=OccurrenceCancel(
                    idempotency_key=uuid4(),
                    expected_series_revision=series.revision,
                ),
            )
            return True
        except CalendarConflictError:
            return False

    results = await asyncio.gather(attempt(), attempt())
    assert results.count(True) == 1
