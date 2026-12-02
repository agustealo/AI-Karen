"""Repository proof for durable, tenant-bound, at-most-once provider dispatch."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from ai_karen_engine.extensions.channels.contracts import (
    ChannelDeliveryReceipt,
    ChannelDeliveryState,
    ChannelProviderStatusEvent,
    ChannelConnection,
    ChannelDeliveryRequest,
    InboundChannelEvent,
)
from ai_karen_engine.persistence.repositories import channel_repository as module
from ai_karen_engine.persistence.repositories.channel_repository import (
    ClaimedChannelDelivery, SqlChannelRepository,
)

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
DELIVERY = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
CLAIM = "cccccccc-cccc-cccc-cccc-cccccccccccc"


class RowResult:
    def __init__(self, row=None, scalar=None, rows=None):
        self.row = row
        self.scalar = scalar
        self.rows = [] if rows is None else rows

    def mappings(self):
        return self

    def one_or_none(self):
        return self.row

    def scalar_one_or_none(self):
        return self.scalar

    def scalars(self):
        return self

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.lock_calls = []

    async def execute(self, statement, params):
        sql = str(statement)
        if "pg_advisory_xact_lock" in sql:
            self.lock_calls.append((sql, dict(params)))
            return RowResult(scalar=None)
        self.calls.append((sql, dict(params)))
        return self.results.pop(0)


def install(monkeypatch, session):
    @asynccontextmanager
    async def scope(tenant_id):
        assert tenant_id == TENANT
        yield session
    monkeypatch.setattr(module, "async_transaction_scope", scope)


def whatsapp_claim(*, recipient="15551234567", tenant_id=TENANT):
    account = ChannelConnection(
        connection_id="conn-wa", installation_id="whatsapp-cloud",
        tenant_id=tenant_id, provider_account_id="10987654321",
        credential_handle="vault://meta", revision=4, enabled=True,
    )
    return ClaimedChannelDelivery(
        connection=account,
        delivery=ChannelDeliveryRequest(
            delivery_id=DELIVERY, connection_id=account.connection_id,
            destination_id=recipient, idempotency_key="wamid.customer",
            message_kind="text", text="Reply",
        ),
        user_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
        external_conversation_id=recipient,
        claim_token=CLAIM,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_whatsapp_window_sql_is_claim_and_identity_scoped(monkeypatch, allowed):
    session = FakeSession(RowResult(scalar=allowed))
    install(monkeypatch, session)
    claim = whatsapp_claim()
    assert await SqlChannelRepository().whatsapp_customer_window_open(
        tenant_id=TENANT, claimed=claim,
    ) is allowed
    sql, args = session.calls[0]
    for protection in (
        "o.claim_token = CAST(:claim AS uuid)",
        "o.claim_expires_at > clock_timestamp()",
        "o.attempt_count = 1",
        "o.destination_id = :recipient",
        "origin.user_id = CAST(:user AS uuid)",
        "c.revision = :revision",
        "c.installation_id = 'whatsapp-cloud'",
        "b.revoked_at IS NULL",
        "customer.binding_id = origin.binding_id",
        "customer.provider_event_at <= clock_timestamp()",
        "customer.provider_event_at >",
        "interval '24 hours'",
        "clock_timestamp()",
    ):
        assert protection in sql
    assert args["claim"] == CLAIM
    assert args["recipient"] == claim.delivery.destination_id
    assert args["tenant"] == TENANT
    assert args["revision"] == 4
    assert args["budget"] == 65


@pytest.mark.asyncio
async def test_whatsapp_window_rejects_cross_tenant_before_database(monkeypatch):
    session = FakeSession()
    install(monkeypatch, session)
    foreign = whatsapp_claim(tenant_id="eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")
    assert not await SqlChannelRepository().whatsapp_customer_window_open(
        tenant_id=TENANT, claimed=foreign,
    )
    assert session.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [0, 121, -2])
async def test_whatsapp_window_rejects_unsafe_network_budget(budget):
    with pytest.raises(ValueError, match="budget"):
        await SqlChannelRepository().whatsapp_customer_window_open(
            tenant_id=TENANT, claimed=whatsapp_claim(),
            send_budget_seconds=budget,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("old_row,accepted", [(True, True), (False, False)])
async def test_legacy_whatsapp_retry_preserves_dedupe_without_new_window(
    monkeypatch, old_row, accepted,
):
    from ai_karen_engine.persistence.repositories.channel_repository import (
        ChannelAdmissionConflict,
    )

    event = InboundChannelEvent(
        connection_id="conn-wa", external_event_id="wamid.legacy",
        external_sender_id="15551234567",
        external_conversation_id="15551234567",
        message_kind="text", text="Original",
        provider_timestamp=1770000000,
    )
    original_digest = module._event_digest(
        event.model_copy(update={"provider_timestamp": None})
    )
    session = FakeSession(
        RowResult(row=None),
        RowResult(row={
            "inbox_id": "11111111-1111-1111-1111-111111111111",
            "correlation_id": "22222222-2222-2222-2222-222222222222",
            "tenant_id": TENANT,
            "user_id": "dddddddd-dddd-dddd-dddd-dddddddddddd",
            "binding_id": "33333333-3333-3333-3333-333333333333",
            "event_digest": original_digest,
            "provider_event_at": None if old_row else "verified-present",
        }),
    )
    install(monkeypatch, session)
    if accepted:
        receipt = await SqlChannelRepository().admit_verified_inbound(
            connection=whatsapp_claim().connection, event=event,
        )
        assert receipt.inserted is False
    else:
        with pytest.raises(ChannelAdmissionConflict):
            await SqlChannelRepository().admit_verified_inbound(
                connection=whatsapp_claim().connection, event=event,
            )
    assert len(session.calls) == 2
    assert "i.provider_event_at" in session.calls[1][0]
    assert session.calls[0][1]["provider_ts"] == 1770000000


@pytest.mark.asyncio
async def test_outbound_claim_binds_current_revision_identity_and_user(monkeypatch):
    session = FakeSession(RowResult(row={
        "delivery_id": DELIVERY, "tenant_id": TENANT, "connection_id": "conn",
        "destination_id": "native-room", "idempotency_key": "inbox-1",
        "message_kind": "text", "message_text": "answer",
        "installation_id": "channel-plugin",
        "provider_account_id": "native-account",
        "credential_handle": "vault://credential", "revision": 3,
        "enabled": True,
        "user_id": "dddddddd-dddd-dddd-dddd-dddddddddddd",
        "external_conversation_id": "native-room",
    }))
    install(monkeypatch, session)
    claim = await SqlChannelRepository().claim_outbound(
        tenant_id=TENANT, delivery_id=DELIVERY, lease_seconds=90,
    )
    assert claim is not None
    assert claim.delivery.delivery_id == DELIVERY
    assert claim.connection.revision == 3
    assert claim.user_id == "dddddddd-dddd-dddd-dddd-dddddddddddd"
    assert claim.external_conversation_id == "native-room"
    sql, args = session.calls[0]
    for guard in (
        "o.status = 'accepted'",
        "o.claim_token IS NULL",
        "o.claim_expires_at IS NULL",
        "c.revision = i.connection_revision",
        "b.revoked_at IS NULL",
        "u.is_active = true",
        "i.status = 'completed'",
        "o.tenant_id = CAST(:tenant AS uuid)",
    ):
        assert guard in sql
    assert args["tenant"] == TENANT
    assert args["delivery"] == DELIVERY
    assert "credential_handle" not in args
    assert "user_id" not in args


@pytest.mark.asyncio
async def test_claim_when_not_eligible_returns_no_delivery(monkeypatch):
    session = FakeSession(RowResult(row=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().claim_outbound(
        tenant_id=TENANT, delivery_id=DELIVERY, lease_seconds=90,
    ) is None


@pytest.mark.asyncio
async def test_receipt_persists_only_with_unexpired_matching_token(monkeypatch):
    session = FakeSession(
        RowResult(scalar=DELIVERY),
        RowResult(row={
            "connection_id": "conn", "destination_id": "15551234567",
            "connection_revision": 3,
            "connection_enabled": True, "current_revision": 3,
        }),
        RowResult(scalar=None),
    )
    install(monkeypatch, session)
    success = await SqlChannelRepository().finalize_outbound_claim(
        tenant_id=TENANT, claim_token=CLAIM,
        receipt=ChannelDeliveryReceipt(
            delivery_id=DELIVERY, state=ChannelDeliveryState.SENT,
            provider_message_id="real-provider-id",
        ),
    )
    assert success
    sql, args = session.calls[0]
    assert "claim_token = CAST(:claim AS uuid)" in sql
    assert "claim_expires_at > clock_timestamp()" in sql
    assert "provider_message_id = :provider_message" in sql
    assert args["state"] == "sent"
    assert args["provider_message"] == "real-provider-id"
    assert len(session.calls) == 3
    assert "i.connection_revision" in session.calls[1][0]
    assert "channel_provider_status_events" in session.calls[2][0]
    assert session.calls[2][1]["revision"] == 3


@pytest.mark.asyncio
async def test_send_finalized_after_deactivation_reconciles_pending_signed_status(monkeypatch):
    session = FakeSession(
        RowResult(scalar=DELIVERY),
        RowResult(row={
            "connection_id": "conn", "destination_id": "15551234567",
            "connection_revision": 3,
            "connection_enabled": False, "current_revision": 4,
        }),
        RowResult(scalar=DELIVERY),
    )
    install(monkeypatch, session)
    assert await SqlChannelRepository().finalize_outbound_claim(
        tenant_id=TENANT, claim_token=CLAIM,
        receipt=ChannelDeliveryReceipt(
            delivery_id=DELIVERY, state=ChannelDeliveryState.SENT,
            provider_message_id="wamid.inflight-send",
        ),
    )
    sql, args = session.calls[2]
    assert "c.enabled = false" in sql
    assert "i.connection_revision = :revision" in sql
    assert args["revision"] == 3
    assert args["current_revision"] == 4
    assert args["historical"] is True


@pytest.mark.asyncio
async def test_unfenced_disabled_send_finalization_fails_closed(monkeypatch):
    session = FakeSession(
        RowResult(scalar=DELIVERY),
        RowResult(row={
            "connection_id": "conn", "destination_id": "15551234567",
            "connection_revision": 3,
            "connection_enabled": False, "current_revision": 3,
        }),
    )
    install(monkeypatch, session)
    with pytest.raises(module.ChannelAdmissionDenied, match="revision"):
        await SqlChannelRepository().finalize_outbound_claim(
            tenant_id=TENANT, claim_token=CLAIM,
            receipt=ChannelDeliveryReceipt(
                delivery_id=DELIVERY, state=ChannelDeliveryState.SENT,
                provider_message_id="wamid.inflight-send",
            ),
        )
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_internal_accepted_is_not_a_provider_receipt():
    with pytest.raises(ValueError, match="not a provider send receipt"):
        await SqlChannelRepository().finalize_outbound_claim(
            tenant_id=TENANT, claim_token=CLAIM,
            receipt=ChannelDeliveryReceipt(
                delivery_id=DELIVERY, state=ChannelDeliveryState.ACCEPTED,
            ),
        )


@pytest.mark.asyncio
async def test_ambiguous_expired_claim_is_quarantined_never_requeued(monkeypatch):
    session = FakeSession(RowResult(rows=[DELIVERY]))
    install(monkeypatch, session)
    results = await SqlChannelRepository().quarantine_expired_outbound_claims(
        tenant_id=TENANT,
    )
    assert results == [DELIVERY]
    sql, args = session.calls[0]
    assert "SET status = 'unknown'" in sql
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "claim_expires_at <= clock_timestamp()" in sql
    assert "'delivery_receipt_unknown'" in sql
    assert args["tenant"] == TENANT
    assert "SET status = 'accepted'" not in sql


@pytest.mark.asyncio
async def test_explicit_missing_delivery_never_contacts_provider_or_claims(monkeypatch):
    session = FakeSession(RowResult(row=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().get_delivery_preflight(
        tenant_id=TENANT, delivery_id=DELIVERY,
    ) is None
    assert "o.tenant_id = CAST(:tenant AS uuid)" in session.calls[0][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [0, 3601, -5])
async def test_outbound_lease_enforces_bounds_before_sql(bad):
    with pytest.raises(ValueError, match="lease"):
        await SqlChannelRepository().claim_outbound(
            tenant_id=TENANT, delivery_id=DELIVERY, lease_seconds=bad,
        )

@pytest.mark.asyncio
async def test_repository_rejects_unproven_success_without_sql():
    store = SqlChannelRepository()
    for state, mid, rid in [
        (ChannelDeliveryState.SENT, None, None),
        (ChannelDeliveryState.DELIVERED, "msg", None),
        (ChannelDeliveryState.READ, None, "receipt"),
    ]:
        with pytest.raises(ValueError, match="evidence"):
            await store.finalize_outbound_claim(
                tenant_id=TENANT, claim_token=CLAIM,
                receipt=ChannelDeliveryReceipt(
                    delivery_id=DELIVERY, state=state,
                    provider_message_id=mid, provider_receipt_id=rid,
                ),
            )


@pytest.mark.asyncio
async def test_preflight_refuses_already_attempted_accepted_delivery(monkeypatch):
    session = FakeSession(RowResult(row=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().get_delivery_preflight(
        tenant_id=TENANT, delivery_id=DELIVERY,
    ) is None
    sql, args = session.calls[0]
    assert "o.attempt_count = 0" in sql
    assert "o.claim_token IS NULL" in sql
    assert "o.claim_expires_at IS NULL" in sql
    assert "o.status = 'accepted'" in sql
    assert args["tenant"] == TENANT


@pytest.mark.asyncio
async def test_outbound_claim_rejects_every_prior_attempt_even_if_claim_cleared(monkeypatch):
    session = FakeSession(RowResult(row=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().claim_outbound(
        tenant_id=TENANT, delivery_id=DELIVERY, lease_seconds=90,
    ) is None
    sql, _ = session.calls[0]
    assert "o.attempt_count = 0" in sql
    assert "o.claim_expires_at IS NULL" in sql
    assert "u.is_verified = true" in sql


def provider_status(
    *, state=ChannelDeliveryState.DELIVERED, recipient="15551234567",
    message="wamid.live-provider", timestamp=1770000000,
):
    return ChannelProviderStatusEvent(
        connection_id="conn",
        provider_message_id=message,
        recipient_id=recipient,
        state=state,
        provider_timestamp=timestamp,
        provider_receipt_id=ChannelProviderStatusEvent.receipt_for(
            provider_message_id=message, recipient_id=recipient,
            state=state, provider_timestamp=timestamp,
        ),
        error_code="whatsapp_provider_failed" if state is ChannelDeliveryState.FAILED else None,
    )


@pytest.mark.asyncio
async def test_signed_status_insert_is_revision_bound_and_never_a_chat_or_new_send(monkeypatch):
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    connection = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://secret", revision=3, enabled=True,
    )
    session = FakeSession(RowResult(scalar="a" * 64), RowResult(scalar=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().record_provider_status(
        connection=connection, status=provider_status(),
    )
    sql, args = session.calls[0]
    assert "INSERT INTO public.channel_provider_status_events" in sql
    assert "c.enabled = true" in sql
    assert "c.revision = :revision" in sql
    assert args["tenant"] == TENANT
    assert args["revision"] == 3
    assert args["state"] == "delivered"
    assert "raw_body" not in args and "user_id" not in args
    update, params = session.calls[1]
    assert "UPDATE public.channel_outbox" in update
    assert "o.destination_id = :recipient" in update
    assert "i.connection_revision = c.revision" in update
    assert "o.claim_token IS NULL" in update
    assert "o.status = 'sent'" in update
    assert "o.status = 'delivered'" in update
    assert params["recipient"] == "15551234567"


@pytest.mark.asyncio
async def test_status_replay_checks_exact_persisted_digest_then_reconciles(monkeypatch):
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    connection = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://secret", revision=1, enabled=True,
    )
    session = FakeSession(RowResult(scalar="a" * 64), RowResult(scalar=None))
    install(monkeypatch, session)
    event = provider_status()
    assert await SqlChannelRepository().record_provider_status(
        connection=connection, status=event,
    )
    digest = session.calls[0][1]["digest"]
    session.results.extend([
        RowResult(scalar=None), RowResult(scalar=digest), RowResult(scalar=None),
    ])
    assert await SqlChannelRepository().record_provider_status(
        connection=connection, status=event,
    )
    assert "e.event_digest" in session.calls[3][0]
    assert session.calls[3][1]["digest"] == digest
    assert "UPDATE public.channel_outbox" in session.calls[4][0]


@pytest.mark.asyncio
async def test_status_replay_with_missing_connection_denied(monkeypatch):
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    connection = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://secret", revision=1, enabled=True,
    )
    session = FakeSession(
        RowResult(scalar=None), RowResult(scalar=None),
        RowResult(scalar=None),
    )
    install(monkeypatch, session)
    with pytest.raises(module.ChannelAdmissionDenied):
        await SqlChannelRepository().record_provider_status(
            connection=connection, status=provider_status(),
        )
    assert len(session.calls) == 3


@pytest.mark.asyncio
async def test_status_receipt_forgery_and_disabled_connection_denied_before_sql(monkeypatch):
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    connection = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://secret", revision=1, enabled=False,
    )
    session = FakeSession()
    install(monkeypatch, session)
    with pytest.raises(module.ChannelAdmissionDenied):
        await SqlChannelRepository().record_provider_status(
            connection=connection, status=provider_status(),
        )
    active = connection.model_copy(update={"enabled": True})
    spoofed = provider_status().model_copy(update={"provider_receipt_id": "0" * 64})
    with pytest.raises(ValueError, match="does not match"):
        await SqlChannelRepository().record_provider_status(
            connection=active, status=spoofed,
        )
    assert not session.calls


def disabled_whatsapp_connection():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    return ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://whatsapp", revision=4, enabled=False,
    )


@pytest.mark.asyncio
async def test_deactivated_status_matches_only_existing_finalized_send(monkeypatch):
    event = provider_status(state=ChannelDeliveryState.READ)
    session = FakeSession(
        RowResult(scalar=3),
        RowResult(scalar=DELIVERY),
    )
    install(monkeypatch, session)
    assert await SqlChannelRepository().record_deactivated_provider_status(
        connection=disabled_whatsapp_connection(), status=event,
    ) is True
    sql, args = session.calls[0]
    for guard in (
        "c.installation_id = 'whatsapp-cloud'",
        "c.enabled = false",
        "c.revision = :current_revision",
        "i.connection_revision < c.revision",
        "o.provider_message_id = :message",
        "o.destination_id = :recipient",
        "o.claim_token IS NULL",
        "o.attempt_count > 0",
        "o.status IN ('sent', 'delivered', 'read', 'failed')",
    ):
        assert guard in sql
    assert args["current_revision"] == 4
    assert args["recipient"] == event.recipient_id
    assert args["tenant"] == TENANT
    reconcile, params = session.calls[1]
    assert "UPDATE public.channel_outbox" in reconcile
    assert "c.enabled = false" in reconcile
    assert "i.connection_revision = :revision" in reconcile
    assert params["historical"] is True
    assert params["revision"] == 3
    assert params["current_revision"] == 4


@pytest.mark.asyncio
async def test_deactivated_status_unmatched_cannot_create_history(monkeypatch):
    session = FakeSession(RowResult(scalar=None), RowResult(row=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().record_deactivated_provider_status(
        connection=disabled_whatsapp_connection(), status=provider_status(),
    ) is False
    assert len(session.calls) == 2
    assert "o.provider_message_id = :message" in session.calls[0][0]


@pytest.mark.asyncio
async def test_deactivated_status_replay_must_match_canonical_digest(monkeypatch):
    event = provider_status()
    store = SqlChannelRepository()
    session = FakeSession(
        RowResult(scalar=None),
        RowResult(row={
            "event_digest": store._status_event_digest(event),
            "connection_revision": 2,
        }),
        RowResult(scalar=None),
    )
    install(monkeypatch, session)
    assert await store.record_deactivated_provider_status(
        connection=disabled_whatsapp_connection(), status=event,
    )
    assert session.calls[2][1]["revision"] == 2


@pytest.mark.asyncio
async def test_deactivated_status_digest_collision_denied_before_reconcile(monkeypatch):
    event = provider_status()
    session = FakeSession(
        RowResult(scalar=None),
        RowResult(row={"event_digest": "0" * 64, "connection_revision": 2}),
    )
    install(monkeypatch, session)
    with pytest.raises(module.ChannelAdmissionConflict, match="digest"):
        await SqlChannelRepository().record_deactivated_provider_status(
            connection=disabled_whatsapp_connection(), status=event,
        )
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_deactivated_status_does_not_widen_active_or_non_whatsapp_scope(monkeypatch):
    connection = disabled_whatsapp_connection()
    session = FakeSession()
    install(monkeypatch, session)
    for invalid in (
        connection.model_copy(update={"enabled": True}),
        connection.model_copy(update={"installation_id": "telegram-bot"}),
    ):
        with pytest.raises(module.ChannelAdmissionDenied):
            await SqlChannelRepository().record_deactivated_provider_status(
                connection=invalid, status=provider_status(),
            )
    with pytest.raises(ValueError, match="does not match"):
        await SqlChannelRepository().record_deactivated_provider_status(
            connection=connection,
            status=provider_status().model_copy(
                update={"provider_receipt_id": "0" * 64},
            ),
        )
    assert session.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_status_retention_prunes_only_tenant_scoped_unmatched_old_evidence(
    monkeypatch, dry_run,
):
    session = FakeSession(RowResult(scalar=2))
    install(monkeypatch, session)
    count = await SqlChannelRepository().prune_unmatched_provider_statuses(
        tenant_id=TENANT, connection_id="conn", expected_revision=7,
        retention_days=90, limit=100, dry_run=dry_run,
    )
    assert count == 2
    assert len(session.calls) == 1
    sql, args = session.calls[0]
    for required in (
        "e.tenant_id = CAST(:tenant AS uuid)",
        "e.connection_id = :connection",
        "c.installation_id = 'whatsapp-cloud'",
        "c.revision = :revision",
        "clock_timestamp() - make_interval(days => :retention_days)",
        "NOT EXISTS",
        "o.provider_message_id = e.provider_message_id",
        "o.destination_id = e.recipient_id",
        "active.claim_expires_at > clock_timestamp()",
        "channel_provider_status_tombstones",
        "LIMIT :limit",
    ):
        assert required in sql
    assert args == {
        "tenant": TENANT, "connection": "conn",
        "revision": 7, "retention_days": 90, "limit": 100,
    }
    if dry_run:
        assert session.lock_calls == []
        assert "DELETE FROM" not in sql
        assert "FOR UPDATE" not in sql
    else:
        assert len(session.lock_calls) == 1
        assert session.lock_calls[0][1]["scope"] == (
            f"karen:channel-status:{TENANT}:conn"
        )
        assert "FOR UPDATE OF e, c SKIP LOCKED" in sql
        assert "INSERT INTO public.channel_provider_status_tombstones" in sql
        assert "DELETE FROM public.channel_provider_status_events" in sql
        assert "USING archived" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("value,reason", [
    ({"retention_days": 0}, "30..3650"),
    ({"retention_days": 29}, "30..3650"),
    ({"retention_days": 3651}, "30..3650"),
    ({"retention_days": True}, "30..3650"),
    ({"limit": 0}, "1..1000"),
    ({"limit": 1001}, "1..1000"),
    ({"expected_revision": 0}, "revision"),
    ({"expected_revision": True}, "revision"),
    ({"dry_run": "false"}, "boolean"),
])
async def test_status_retention_invalid_bounds_fail_before_database(
    monkeypatch, value, reason,
):
    session = FakeSession()
    install(monkeypatch, session)
    args = {
        "tenant_id": TENANT, "connection_id": "conn",
        "expected_revision": 3, "retention_days": 90,
        "limit": 100, "dry_run": False,
        **value,
    }
    with pytest.raises(ValueError, match=reason):
        await SqlChannelRepository().prune_unmatched_provider_statuses(**args)
    assert session.calls == []


@pytest.mark.asyncio
async def test_archived_active_provider_status_replay_is_acknowledged_without_reinsertion(
    monkeypatch,
):
    event = provider_status()
    digest = SqlChannelRepository._status_event_digest(event)
    session = FakeSession(
        RowResult(scalar=None), RowResult(scalar=None),
        RowResult(scalar=digest),
    )
    install(monkeypatch, session)
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    account = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://whatsapp", revision=1, enabled=True,
    )
    assert await SqlChannelRepository().record_provider_status(
        connection=account, status=event,
    )
    assert len(session.calls) == 3
    assert len(session.lock_calls) == 1
    assert "NOT EXISTS" in session.calls[0][0]
    assert "channel_provider_status_tombstones" in session.calls[0][0]
    assert "channel_provider_status_tombstones" in session.calls[2][0]
    assert "UPDATE public.channel_outbox" not in "\n".join(sql for sql, _ in session.calls)


@pytest.mark.asyncio
async def test_archived_provider_status_digest_conflict_is_denied(monkeypatch):
    event = provider_status()
    session = FakeSession(
        RowResult(scalar=None), RowResult(scalar=None),
        RowResult(scalar="0" * 64),
    )
    install(monkeypatch, session)
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    account = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://whatsapp", revision=1, enabled=True,
    )
    with pytest.raises(module.ChannelAdmissionConflict, match="Archived"):
        await SqlChannelRepository().record_provider_status(
            connection=account, status=event,
        )
    assert len(session.calls) == 3

@pytest.mark.asyncio
async def test_telegram_registration_claim_is_single_insert_under_connection_row_lock(monkeypatch):
    claim_token = "22222222-2222-2222-2222-222222222222"
    session = FakeSession(
        RowResult(row={"claim_token": claim_token, "inserted": True}),
        RowResult(scalar=123456),
    )
    install(monkeypatch, session)
    token = await SqlChannelRepository().claim_telegram_webhook_registration(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2, provider_bot_id=123456,
        lease_seconds=120, credential_snapshot_version="vault-generation-1",
    )
    assert token
    assert len(session.calls) == 2
    sql, params = session.calls[0]
    assert "channel_telegram_webhook_claims" in sql
    assert "FOR UPDATE OF c" in sql
    assert "ON CONFLICT (tenant_id, connection_id) DO UPDATE" in sql
    assert "public.channel_telegram_webhook_claims.state = 'verified'" in sql
    assert "connection_revision\n                      < EXCLUDED.connection_revision" in sql
    assert "credential_snapshot_version" in sql
    assert "RETURNING claim_token, (xmax = 0) AS inserted" in sql
    assert "c.enabled = true" in sql
    assert "c.installation_id = 'telegram-bot'" in sql
    assert params["tenant"] == TENANT
    assert params["revision"] == 2
    assert params["snapshot_version"] == "vault-generation-1"
    assert "channel_telegram_bot_owners" in session.calls[1][0]
    assert session.calls[1][1]["bot_id"] == 123456


@pytest.mark.asyncio
async def test_telegram_registration_duplicate_or_uncertain_claim_refuses_reentry(monkeypatch):
    session = FakeSession(RowResult(row=None))
    install(monkeypatch, session)
    result = await SqlChannelRepository().claim_telegram_webhook_registration(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
        provider_bot_id=123456, credential_snapshot_version="vault-generation-1",
    )
    assert result is None
    assert len(session.calls) == 1
    sql = session.calls[0][0]
    assert "ON CONFLICT (tenant_id, connection_id) DO UPDATE" in sql
    assert "public.channel_telegram_webhook_claims.state = 'verified'" in sql
    assert "< EXCLUDED.connection_revision" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("state,verified,expected", [
    ("verified", True, True),
    ("uncertain", True, False),
    ("uncertain", False, False),
    (None, True, False),
])
async def test_telegram_registration_claim_completion_is_token_and_expiry_fenced(
    monkeypatch, state, verified, expected,
):
    session = FakeSession(RowResult(scalar=state))
    install(monkeypatch, session)
    result = await SqlChannelRepository().complete_telegram_webhook_registration(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
        claim_token="22222222-2222-2222-2222-222222222222",
        verified=verified, credential_snapshot_version="vault-generation-1",
    )
    assert result is expected
    sql, params = session.calls[0]
    assert "w.claim_token = CAST(:token AS uuid)" in sql
    assert "w.state = 'in_flight'" in sql
    assert "w.credential_snapshot_version = :snapshot_version" in sql
    assert "claim_expires_at > clock_timestamp()" in sql
    assert "c.enabled = true" in sql
    assert params["verified"] is verified
    assert params["snapshot_version"] == "vault-generation-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("revision,lease", [(0, 120), (2, 0), (2, 301), (True, 120)])
async def test_telegram_registration_rejects_invalid_claim_scope(monkeypatch, revision, lease):
    session = FakeSession()
    install(monkeypatch, session)
    with pytest.raises(ValueError):
        await SqlChannelRepository().claim_telegram_webhook_registration(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=revision, provider_bot_id=123456, lease_seconds=lease,
            credential_snapshot_version="vault-generation-1",
        )
    assert not session.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["", None, 7])
async def test_telegram_registration_rejects_unbound_credential_generation(monkeypatch, version):
    session = FakeSession()
    install(monkeypatch, session)
    with pytest.raises(ValueError):
        await SqlChannelRepository().claim_telegram_webhook_registration(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2, provider_bot_id=123456,
            credential_snapshot_version=version,
        )
    with pytest.raises(ValueError):
        await SqlChannelRepository().complete_telegram_webhook_registration(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2,
            claim_token="22222222-2222-2222-2222-222222222222",
            verified=True, credential_snapshot_version=version,
        )
    with pytest.raises(ValueError):
        await SqlChannelRepository().verify_uncertain_telegram_webhook_claim(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2, provider_bot_id=123456,
            credential_snapshot_version=version,
        )
    with pytest.raises(ValueError):
        await SqlChannelRepository().inspect_telegram_webhook_claim(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2, credential_snapshot_version=version,
        )
    assert session.calls == []


@pytest.mark.asyncio
async def test_telegram_reconciliation_claim_reader_is_tenant_scoped_and_redacted(monkeypatch):
    session = FakeSession(RowResult(row={
        "state": "uncertain", "connection_revision": 2, "expired": True,
        "credential_snapshot_version": "vault-generation-1",
    }))
    install(monkeypatch, session)
    evidence = await SqlChannelRepository().inspect_telegram_webhook_claim(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
        credential_snapshot_version="vault-generation-1",
    )
    assert evidence == {
        "claim_state": "uncertain",
        "claim_revision_matches": True,
        "claim_expired": True,
        "claim_credential_version_matches": True,
    }
    sql, params = session.calls[0]
    assert "channel_telegram_webhook_claims" in sql
    assert "w.tenant_id = CAST(:tenant AS uuid)" in sql
    assert "claim_token" not in sql
    assert params["tenant"] == TENANT
    assert params["connection"] == "telegram-connect"


@pytest.mark.asyncio
async def test_telegram_reconciliation_claim_reader_reports_stale_credential_generation(monkeypatch):
    session = FakeSession(RowResult(row={
        "state": "verified", "connection_revision": 2, "expired": False,
        "credential_snapshot_version": "vault-generation-1",
    }))
    install(monkeypatch, session)
    evidence = await SqlChannelRepository().inspect_telegram_webhook_claim(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
        credential_snapshot_version="vault-generation-2",
    )
    assert evidence == {
        "claim_state": "verified",
        "claim_revision_matches": True,
        "claim_expired": False,
        "claim_credential_version_matches": False,
    }


@pytest.mark.asyncio
async def test_telegram_reconciliation_claim_reader_reports_missing_without_releasing(monkeypatch):
    session = FakeSession(RowResult(row=None))
    install(monkeypatch, session)
    evidence = await SqlChannelRepository().inspect_telegram_webhook_claim(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
        credential_snapshot_version="vault-generation-1",
    )
    assert evidence == {
        "claim_state": "absent",
        "claim_revision_matches": False,
        "claim_expired": False,
        "claim_credential_version_matches": False,
    }
    assert len(session.calls) == 1

@pytest.mark.asyncio
async def test_whatsapp_status_batch_uses_one_tenant_transaction_and_retention_lock(monkeypatch):
    """The batch reuses unchanged status SQL but one scoped lock and SQL transaction."""
    account = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://whatsapp", revision=1, enabled=True,
    )
    statuses = tuple(
        provider_status(message=f"wamid.bulk-{index}")
        for index in range(2)
    )
    session = FakeSession(
        RowResult(scalar=statuses[0].provider_receipt_id), RowResult(scalar=None),
        RowResult(scalar=statuses[1].provider_receipt_id), RowResult(scalar=None),
    )
    entered = []
    @asynccontextmanager
    async def single_scope(tenant_id):
        entered.append(tenant_id)
        yield session
    monkeypatch.setattr(module, "async_transaction_scope", single_scope)
    accepted = await SqlChannelRepository().record_provider_status_batch(
        connection=account, statuses=statuses,
    )
    assert accepted == 2
    assert entered == [TENANT]
    assert len(session.lock_calls) == 1
    assert session.lock_calls[0][1]["scope"] == (
        f"karen:channel-status:{TENANT}:conn"
    )
    assert len(session.calls) == 4
    assert "INSERT INTO public.channel_provider_status_events" in session.calls[0][0]
    assert "UPDATE public.channel_outbox" in session.calls[1][0]
    assert "INSERT INTO public.channel_provider_status_events" in session.calls[2][0]
    assert "UPDATE public.channel_outbox" in session.calls[3][0]


@pytest.mark.asyncio
async def test_invalid_whatsapp_status_batch_rejected_before_sql(monkeypatch):
    account = ChannelConnection(
        tenant_id=TENANT, connection_id="conn",
        installation_id="whatsapp-cloud", provider_account_id="10987654321",
        credential_handle="vault://whatsapp", revision=1, enabled=True,
    )
    session = FakeSession()
    install(monkeypatch, session)
    store = SqlChannelRepository()
    for invalid in ((), (provider_status(),) * 101, [provider_status()]):
        with pytest.raises(module.ChannelAdmissionDenied, match="1..100"):
            await store.record_provider_status_batch(
                connection=account, statuses=invalid,
            )
    forged = provider_status().model_copy(update={"provider_receipt_id": "0" * 64})
    with pytest.raises(ValueError, match="does not match"):
        await store.record_provider_status_batch(
            connection=account, statuses=(provider_status(), forged),
        )
    disabled = account.model_copy(update={"enabled": False})
    with pytest.raises(module.ChannelAdmissionDenied, match="inactive"):
        await store.record_provider_status_batch(
            connection=disabled, statuses=(provider_status(),),
        )
    assert session.lock_calls == []
    assert session.calls == []


@pytest.mark.asyncio
async def test_telegram_global_bot_ownership_conflict_rolls_back_claim(monkeypatch):
    session = FakeSession(
        RowResult(row={"claim_token": "22222222-2222-2222-2222-222222222222", "inserted": True}),
        RowResult(scalar=None),
        RowResult(scalar=None),
    )
    install(monkeypatch, session)
    with pytest.raises(PermissionError, match="ownership verification denied"):
        await SqlChannelRepository().claim_telegram_webhook_registration(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2, provider_bot_id=123456,
            credential_snapshot_version="vault-generation-1",
        )
    assert len(session.calls) == 3
    assert "channel_telegram_bot_owners" in session.calls[1][0]
    assert "provider_bot_id" in session.calls[2][0]
    assert "tenant_id = CAST(:tenant AS uuid)" in session.calls[2][0]


@pytest.mark.asyncio
async def test_telegram_global_bot_ownership_same_connection_is_idempotent(monkeypatch):
    session = FakeSession(
        RowResult(row={"claim_token": "22222222-2222-2222-2222-222222222222", "inserted": True}),
        RowResult(scalar=None),
        RowResult(scalar=123456),
    )
    install(monkeypatch, session)
    assert await SqlChannelRepository().claim_telegram_webhook_registration(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=2, provider_bot_id=123456,
        credential_snapshot_version="vault-generation-1",
    )


@pytest.mark.asyncio
async def test_telegram_verified_claim_rolls_over_with_same_owner(monkeypatch):
    session = FakeSession(
        RowResult(row={"claim_token": "33333333-3333-3333-3333-333333333333", "inserted": False}),
        RowResult(scalar=123456),
    )
    install(monkeypatch, session)
    token = await SqlChannelRepository().claim_telegram_webhook_registration(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=3, provider_bot_id=123456,
        credential_snapshot_version="vault-generation-2",
    )
    assert token
    assert len(session.calls) == 2
    claim_sql, claim_params = session.calls[0]
    assert "ON CONFLICT (tenant_id, connection_id) DO UPDATE" in claim_sql
    assert "state = 'in_flight'" in claim_sql
    owner_sql, owner_params = session.calls[1]
    assert "UPDATE public.channel_telegram_bot_owners" in owner_sql
    assert "o.connection_revision < :revision" in owner_sql
    assert owner_params["bot_id"] == 123456
    assert owner_params["revision"] == 3


@pytest.mark.asyncio
async def test_telegram_rollover_denies_foreign_bot_and_aborts(monkeypatch):
    session = FakeSession(
        RowResult(row={"claim_token": "44444444-4444-4444-4444-444444444444", "inserted": False}),
        RowResult(scalar=None),
    )
    install(monkeypatch, session)
    with pytest.raises(PermissionError, match="ownership verification denied"):
        await SqlChannelRepository().claim_telegram_webhook_registration(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=3, provider_bot_id=999999,
            credential_snapshot_version="vault-generation-2",
        )
    assert len(session.calls) == 2
    assert "UPDATE public.channel_telegram_bot_owners" in session.calls[1][0]
    assert session.calls[1][1]["bot_id"] == 999999


@pytest.mark.asyncio
async def test_telegram_owner_preflight_requires_verified_tenant_connection_revision(monkeypatch):
    session = FakeSession(RowResult(scalar=True))
    install(monkeypatch, session)
    assert await SqlChannelRepository().inspect_telegram_bot_ownership(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=2, provider_bot_id=123456,
    ) is True
    sql, params = session.calls[0]
    assert "channel_telegram_bot_owners" in sql
    assert "o.tenant_id = CAST(:tenant AS uuid)" in sql
    assert "o.connection_id = :connection" in sql
    assert "o.connection_revision = :revision" in sql
    assert "c.enabled = true" in sql
    assert "c.installation_id = 'telegram-bot'" in sql
    assert params["bot_id"] == 123456
    assert "credential_handle" not in sql


@pytest.mark.asyncio
async def test_telegram_owner_preflight_never_discloses_foreign_owner(monkeypatch):
    session = FakeSession(RowResult(scalar=None))
    install(monkeypatch, session)
    assert await SqlChannelRepository().inspect_telegram_bot_ownership(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=2, provider_bot_id=123456,
    ) is False
    assert len(session.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_id", [0, -1, True, "123456", 2**63])
async def test_telegram_owner_preflight_rejects_invalid_bot_identity(monkeypatch, bot_id):
    session = FakeSession()
    install(monkeypatch, session)
    with pytest.raises(ValueError):
        await SqlChannelRepository().inspect_telegram_bot_ownership(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2, provider_bot_id=bot_id,
        )
    assert session.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_telegram_uncertain_claim_verified_only_with_atomic_tenant_owner_guard(
    monkeypatch, accepted,
):
    session = FakeSession(RowResult(scalar="telegram-connect" if accepted else None))
    install(monkeypatch, session)
    result = await SqlChannelRepository().verify_uncertain_telegram_webhook_claim(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=2, provider_bot_id=123456,
        credential_snapshot_version="vault-generation-1",
    )
    assert result is accepted
    assert len(session.calls) == 1
    sql, args = session.calls[0]
    assert "UPDATE public.channel_telegram_webhook_claims" in sql
    assert "SET state = 'verified'" in sql
    assert "w.state = 'uncertain'" in sql
    assert "w.claim_expires_at <= clock_timestamp()" in sql
    assert "w.credential_snapshot_version = :snapshot_version" in sql
    assert "channel_telegram_bot_owners" in sql
    assert "o.provider_bot_id = :bot_id" in sql
    assert "o.tenant_id = w.tenant_id" in sql
    assert "o.connection_revision = w.connection_revision" in sql
    assert "c.enabled = true" in sql
    assert "c.revision = o.connection_revision" in sql
    assert "DELETE" not in sql and "INSERT" not in sql
    assert args["bot_id"] == 123456
    assert args["tenant"] == TENANT


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_id", [None, True, 0, -1, "123456", 2**63])
async def test_telegram_uncertain_claim_recovery_rejects_invalid_provider_id(
    monkeypatch, bot_id,
):
    session = FakeSession()
    install(monkeypatch, session)
    with pytest.raises(ValueError):
        await SqlChannelRepository().verify_uncertain_telegram_webhook_claim(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=2, provider_bot_id=bot_id,
            credential_snapshot_version="vault-generation-1",
        )
    assert not session.calls


@pytest.mark.asyncio
async def test_telegram_bot_release_is_gated_and_reports_honest_flags(monkeypatch):
    session = FakeSession(
        RowResult(scalar=True),          # disabled-connection gate
        RowResult(scalar=123456),        # owner row deleted
        RowResult(scalar="telegram-connect"),  # claim row deleted
    )
    install(monkeypatch, session)
    released = await SqlChannelRepository().release_telegram_bot_ownership(
        tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
    )
    assert released == {
        "bot_ownership_released": True, "claim_released": True,
    }
    assert len(session.calls) == 3
    gate_sql, gate_params = session.calls[0]
    assert "FOR UPDATE OF c" in gate_sql
    assert "c.enabled = false" in gate_sql
    assert "c.installation_id = 'telegram-bot'" in gate_sql
    assert gate_params["revision"] == 2
    assert "DELETE FROM public.channel_telegram_bot_owners" in session.calls[1][0]
    assert "DELETE FROM public.channel_telegram_webhook_claims" in session.calls[2][0]


@pytest.mark.asyncio
async def test_telegram_bot_release_requires_exact_disabled_revision(monkeypatch):
    session = FakeSession(RowResult(scalar=None))
    install(monkeypatch, session)
    with pytest.raises(PermissionError, match="exact disabled"):
        await SqlChannelRepository().release_telegram_bot_ownership(
            tenant_id=TENANT, connection_id="telegram-connect", expected_revision=2,
        )
    assert len(session.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("connection_id,revision", [("", 2), (None, 2), ("conn", 0), ("conn", True)])
async def test_telegram_bot_release_rejects_invalid_scope(monkeypatch, connection_id, revision):
    session = FakeSession()
    install(monkeypatch, session)
    with pytest.raises(ValueError):
        await SqlChannelRepository().release_telegram_bot_ownership(
            tenant_id=TENANT, connection_id=connection_id, expected_revision=revision,
        )
    assert session.calls == []


@pytest.mark.asyncio
async def test_telegram_polling_lease_acquisition_is_fenced_and_reports_resume(monkeypatch):
    session = FakeSession(
        RowResult(scalar=True),      # enabled-connection gate
        RowResult(scalar=None),      # no verified webhook claim
        RowResult(scalar=123456),    # owner enrolled fresh
        RowResult(row={"resume_offset": -1, "fresh": True}),
    )
    install(monkeypatch, session)
    leased = await SqlChannelRepository().acquire_telegram_polling_lease(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=3, provider_bot_id=123456,
        poller_id="poller-abcdef123456", lease_seconds=90,
    )
    assert leased == {"resume_offset": -1, "fresh": True}
    gate_sql, gate_params = session.calls[0]
    assert "FOR UPDATE OF c" in gate_sql
    assert "c.enabled = true" in gate_sql
    assert gate_params["revision"] == 3
    claim_sql = session.calls[1][0]
    assert "state = 'verified'" in claim_sql
    enroll_sql, enroll_params = session.calls[2]
    assert "INSERT INTO public.channel_telegram_bot_owners" in enroll_sql
    assert enroll_params["bot_id"] == 123456
    lease_sql, lease_params = session.calls[3]
    assert "INSERT INTO public.channel_telegram_polling_leases" in lease_sql
    assert "lease_expires_at" in " ".join(lease_sql.split())
    assert "< clock_timestamp()" in " ".join(lease_sql.split())
    assert "poller_id" in lease_sql and "EXCLUDED.poller_id" in lease_sql
    assert lease_params["poller"] == "poller-abcdef123456"


@pytest.mark.asyncio
@pytest.mark.parametrize("results,match", [
    ((RowResult(scalar=None),), "exact enabled connection"),
    ((RowResult(scalar=True), RowResult(scalar=True),), "webhook transport is still registered"),
    ((
        RowResult(scalar=True), RowResult(scalar=None), RowResult(scalar=None),
        RowResult(scalar=None),
    ), "ownership verification denied"),
    ((
        RowResult(scalar=True), RowResult(scalar=None),
        RowResult(scalar=123456), RowResult(row=None),
    ), None),
])
async def test_telegram_polling_lease_denials(monkeypatch, results, match):
    session = FakeSession(*results)
    install(monkeypatch, session)
    if match is None:
        assert await SqlChannelRepository().acquire_telegram_polling_lease(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=3, provider_bot_id=123456,
            poller_id="poller-abcdef123456",
        ) is None
    else:
        with pytest.raises(PermissionError, match=match):
            await SqlChannelRepository().acquire_telegram_polling_lease(
                tenant_id=TENANT, connection_id="telegram-connect",
                expected_revision=3, provider_bot_id=123456,
                poller_id="poller-abcdef123456",
            )


@pytest.mark.asyncio
async def test_telegram_polling_offset_advance_and_release_are_poller_fenced(monkeypatch):
    session = FakeSession(RowResult(scalar=123456), RowResult(scalar=None))
    install(monkeypatch, session)
    repo = SqlChannelRepository()
    assert await repo.advance_telegram_polling_offset(
        tenant_id=TENANT, connection_id="telegram-connect",
        poller_id="poller-abcdef123456", expected_revision=3,
        offset=742, lease_seconds=90,
    ) is True
    advance_sql, advance_params = session.calls[0]
    assert "last_offset = :offset" in advance_sql
    assert "l.poller_id = :poller" in advance_sql
    assert "l.lease_expires_at > clock_timestamp()" in advance_sql
    assert "c.enabled = true" in advance_sql
    assert "c.revision = l.connection_revision" in advance_sql
    assert advance_params["offset"] == 742
    assert await repo.advance_telegram_polling_offset(
        tenant_id=TENANT, connection_id="telegram-connect",
        poller_id="poller-abcdef123456", expected_revision=3,
        offset=742,
    ) is False
    with pytest.raises(ValueError):
        await repo.advance_telegram_polling_offset(
            tenant_id=TENANT, connection_id="telegram-connect",
            poller_id="poller-abcdef123456", expected_revision=3,
            offset=-5,
        )
    session.results.append(RowResult(scalar=123456))
    assert await repo.release_telegram_polling_lease(
        tenant_id=TENANT, connection_id="telegram-connect",
        poller_id="poller-abcdef123456",
    ) is True
    release_sql, release_params = session.calls[2]
    assert "DELETE FROM public.channel_telegram_polling_leases" in release_sql
    assert release_params["poller"] == "poller-abcdef123456"


@pytest.mark.asyncio
async def test_telegram_polling_lease_inspection_and_webhook_transport_release(monkeypatch):
    session = FakeSession(
        RowResult(row={"active": True}),
        RowResult(scalar=True),
        RowResult(scalar="claim-row"),
    )
    install(monkeypatch, session)
    repo = SqlChannelRepository()
    assert await repo.inspect_telegram_polling_lease(
        tenant_id=TENANT, connection_id="telegram-connect",
    ) == {"active": True}
    inspect_sql = session.calls[0][0]
    assert "lease_expires_at > clock_timestamp()" in inspect_sql
    assert "poller_id" not in inspect_sql
    assert await repo.release_telegram_webhook_transport(
        tenant_id=TENANT, connection_id="telegram-connect",
        expected_revision=3,
    ) is True
    gate_sql = session.calls[1][0]
    assert "c.enabled = true" in gate_sql
    release_sql = session.calls[2][0]
    assert "DELETE FROM public.channel_telegram_webhook_claims" in release_sql
    assert "DELETE FROM public.channel_telegram_bot_owners" not in release_sql
    with pytest.raises(PermissionError, match="exact enabled connection"):
        session.results = [RowResult(scalar=None)]
        await repo.release_telegram_webhook_transport(
            tenant_id=TENANT, connection_id="telegram-connect",
            expected_revision=4,
        )
