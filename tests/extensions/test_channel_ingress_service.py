"""Channel admission verifies provider evidence without granting AI runtime access."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.extensions.channels.contracts import (
    ChannelConnection,
    ChannelDeliveryState, ChannelProviderStatusEvent, ChannelWebhookBatch,
    InboundChannelEvent,
)
from ai_karen_engine.extensions.contracts import ExtensionLifecycleState
from ai_karen_engine.persistence.repositories.channel_repository import (
    ChannelAdmissionDenied,
    InboundAdmission,
)
from ai_karen_engine.services.channels.ingress import (
    ChannelIngressService, ChannelNativeBodyTooLarge,
)

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def components(*, enabled=True, verified=True, kind="text"):
    connection = ChannelConnection(
        connection_id="connection-a",
        installation_id="plugin-a",
        tenant_id=TENANT,
        provider_account_id="account-a",
        credential_handle="vault://key-a",
        revision=1,
        enabled=enabled,
    )
    event = InboundChannelEvent(
        connection_id="connection-a",
        external_event_id="event-1",
        external_sender_id="sender-1",
        external_conversation_id="chat-1",
        message_kind=kind,
        text="hi",
    )
    adapter = SimpleNamespace(
        verify_event=AsyncMock(return_value=verified),
        normalize_event=AsyncMock(return_value=event),
    )
    admission = InboundAdmission(
        inbox_id="inbox-1",
        correlation_id="corr-1",
        tenant_id=TENANT,
        user_id="user-1",
        binding_id="binding-1",
        inserted=True,
    )
    repository = SimpleNamespace(
        get_enabled_connection=AsyncMock(return_value=connection if enabled else None),
        admit_verified_inbound=AsyncMock(return_value=admission),
        record_provider_status_batch=AsyncMock(return_value=1),
    )
    registration = SimpleNamespace(
        state=ExtensionLifecycleState.DISABLED,
        manual_disabled=False,
        manifest=SimpleNamespace(
            capabilities=[SimpleNamespace(id="communication_channel")],
            metadata={"communication_channel": {"inbound": ["text"]}},
        ),
    )
    kernel = SimpleNamespace(
        is_canonical_channel_adapter=lambda plugin_id, given: given is adapter,
        get_channel_activation_manifest=lambda _: (
            SimpleNamespace(capabilities=SimpleNamespace(
                communication_channel=SimpleNamespace(
                    inbound=["text"],
                    outbound=["text"],
                    model_dump=lambda **kw: {
                        "outbound": ["text"],
                        "supports_delivery_receipts": False,
                    },
                ),
            ))
            if registration.state is ExtensionLifecycleState.DISABLED
            and not registration.manual_disabled
            else None
        ),
    )
    service = ChannelIngressService(
        kernel=kernel, repository=repository, max_native_body_bytes=4096
    )
    return service, adapter, repository, registration


@pytest.mark.asyncio
async def test_verified_event_reaches_host_bound_repository_once():
    service, adapter, repo, _ = components()
    result = await service.verify_and_admit(
        tenant_id=TENANT, connection_id="connection-a",
        adapter=adapter, headers={"X-Signature": "signed"}, body=b"native",
    )
    assert result.user_id == "user-1"
    assert result.inserted is True
    adapter.verify_event.assert_awaited_once()
    adapter.normalize_event.assert_awaited_once()
    repo.admit_verified_inbound.assert_awaited_once()
    assert repo.admit_verified_inbound.await_args.kwargs["event"].external_sender_id == "sender-1"


@pytest.mark.asyncio
async def test_invalid_signature_never_normalizes_or_persists():
    service, adapter, repo, _ = components(verified=False)
    with pytest.raises(ChannelAdmissionDenied, match="verification"):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=adapter, headers={}, body=b"bad",
        )
    adapter.normalize_event.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_disabled_plugin_never_calls_provider_adapter():
    service, adapter, repo, registration = components()
    registration.manual_disabled = True
    with pytest.raises(ChannelAdmissionDenied, match="not available"):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=adapter, headers={}, body=b"payload",
        )
    adapter.verify_event.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_disabled_connection_rejected_before_adapter_call():
    service, adapter, repo, _ = components(enabled=False)
    with pytest.raises(ChannelAdmissionDenied, match="inactive"):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=adapter, headers={}, body=b"payload",
        )
    adapter.verify_event.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_undeclared_message_kind_does_not_enter_inbox():
    service, adapter, repo, _ = components(kind="command")
    with pytest.raises(ChannelAdmissionDenied, match="Unsupported"):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=adapter, headers={}, body=b"payload",
        )
    adapter.verify_event.assert_awaited_once()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_external_tenant_is_not_accepted_as_host_connection_tenant():
    service, adapter, repo, _ = components()
    with pytest.raises(ChannelAdmissionDenied, match="outside tenant"):
        await service.verify_and_admit(
            tenant_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            connection_id="connection-a", adapter=adapter, headers={}, body=b"payload",
        )
    adapter.verify_event.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_body_limit_checked_before_any_io():
    service, adapter, repo, _ = components()
    with pytest.raises(ValueError, match="budget"):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=adapter, headers={}, body=b"x" * 4097,
        )
    repo.get_enabled_connection.assert_not_awaited()
    adapter.verify_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_unregistered_adapter_cannot_bypass_host_native_signature_gate():
    service, canonical, repo, _ = components()
    impostor = SimpleNamespace(
        verify_event=AsyncMock(return_value=True),
        normalize_event=AsyncMock(return_value=canonical.normalize_event.return_value),
    )
    with pytest.raises(ChannelAdmissionDenied, match="does not match"):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=impostor, headers={}, body=b"forged",
        )
    impostor.verify_event.assert_not_awaited()
    canonical.verify_event.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_admission_schedules_persisted_receipt_not_native_payload():
    service, adapter, repo, _ = components()
    schedule = AsyncMock(return_value=True)
    service._on_admitted = schedule
    result = await service.verify_and_admit(
        tenant_id=TENANT, connection_id="connection-a",
        adapter=adapter, headers={"X-Signature": "signed"}, body=b"native",
    )
    repo.admit_verified_inbound.assert_awaited_once()
    schedule.assert_awaited_once_with(result)


@pytest.mark.asyncio
async def test_invalid_signature_cannot_schedule_worker():
    service, adapter, repo, _ = components(verified=False)
    schedule = AsyncMock(return_value=True)
    service._on_admitted = schedule
    with pytest.raises(ChannelAdmissionDenied):
        await service.verify_and_admit(
            tenant_id=TENANT, connection_id="connection-a",
            adapter=adapter, headers={}, body=b"forged",
        )
    schedule.assert_not_awaited()


@pytest.mark.asyncio
async def test_schedule_failure_preserves_committed_inbox_receipt():
    service, adapter, repo, _ = components()
    service._on_admitted = AsyncMock(side_effect=RuntimeError("worker unavailable"))
    result = await service.verify_and_admit(
        tenant_id=TENANT, connection_id="connection-a",
        adapter=adapter, headers={}, body=b"native",
    )
    assert result is repo.admit_verified_inbound.return_value
    repo.admit_verified_inbound.assert_awaited_once()


@pytest.mark.asyncio
async def test_replayed_receipt_is_scheduled_for_claim_revalidation():
    service, adapter, repo, _ = components()
    original = repo.admit_verified_inbound.return_value
    repo.admit_verified_inbound.return_value = InboundAdmission(
        inbox_id=original.inbox_id, correlation_id=original.correlation_id,
        tenant_id=original.tenant_id, user_id=original.user_id,
        binding_id=original.binding_id, inserted=False,
    )
    schedule = AsyncMock(return_value=True)
    service._on_admitted = schedule
    result = await service.verify_and_admit(
        tenant_id=TENANT, connection_id="connection-a",
        adapter=adapter, headers={}, body=b"native",
    )
    assert result.inserted is False
    schedule.assert_awaited_once_with(result)


@pytest.mark.asyncio
async def test_worker_saturation_is_logged_as_deferred_not_processed(caplog):
    service, adapter, repo, _ = components()
    callback = AsyncMock(return_value=False)
    service._on_admitted = callback
    result = await service.verify_and_admit(
        tenant_id=TENANT, connection_id="connection-a",
        adapter=adapter, headers={}, body=b"native",
    )
    assert result is repo.admit_verified_inbound.return_value
    callback.assert_awaited_once_with(result)
    assert "channel.ingress.worker_deferred" in caplog.text



def batch_status():
    return ChannelProviderStatusEvent(
        connection_id="connection-a",
        provider_message_id="wamid.status-1",
        recipient_id="15551234567",
        state=ChannelDeliveryState.DELIVERED,
        provider_timestamp=1770000000,
        provider_receipt_id=ChannelProviderStatusEvent.receipt_for(
            provider_message_id="wamid.status-1",
            recipient_id="15551234567",
            state=ChannelDeliveryState.DELIVERED,
            provider_timestamp=1770000000,
        ),
    )


@pytest.mark.asyncio
async def test_host_batch_verifies_once_routes_status_without_chat():
    service, adapter, repo, _ = components()
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        statuses=(batch_status(),),
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda name: adapter)
    repo.record_provider_status_batch = AsyncMock(return_value=1)
    result = await service.verify_and_route_installed(
        tenant_id=TENANT, connection_id="connection-a",
        headers={"X-Signature": "signed"}, body=b"native-status",
    )
    assert result == "status_recorded"
    adapter.verify_event.assert_awaited_once()
    adapter.normalize_events.assert_awaited_once()
    adapter.normalize_event.assert_not_awaited()
    repo.record_provider_status_batch.assert_awaited_once()
    assert repo.record_provider_status_batch.await_args.kwargs["statuses"][0].state is ChannelDeliveryState.DELIVERED
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_host_batch_admits_each_text_once_and_preserves_signed_status_evidence():
    service, adapter, repo, _ = components()
    msg = adapter.normalize_event.return_value
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        messages=(msg, msg.model_copy(update={"external_event_id": "event-2"})),
        statuses=(batch_status(),),
        ignored_count=1,
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda name: adapter)
    repo.record_provider_status_batch = AsyncMock(return_value=1)
    result = await service.verify_and_route_installed(
        tenant_id=TENANT, connection_id="connection-a",
        headers={"X-Signature": "signed"}, body=b"native-batch",
    )
    assert result == "admitted"
    assert adapter.verify_event.await_count == 1
    assert repo.admit_verified_inbound.await_count == 2
    repo.record_provider_status_batch.assert_awaited_once()


@pytest.mark.asyncio
async def test_mixed_link_proof_in_batch_denied_before_sql():
    service, adapter, repo, _ = components()
    link = adapter.normalize_event.return_value.model_copy(
        update={"text": "/link " + "a" * 43},
    )
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        messages=(link,), statuses=(batch_status(),),
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda name: adapter)
    repo.record_provider_status_batch = AsyncMock(return_value=1)
    with pytest.raises(ChannelAdmissionDenied, match="cannot share"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={"X-Signature": "signed"}, body=b"mixed-link",
        )
    repo.admit_verified_inbound.assert_not_awaited()
    repo.record_provider_status_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_batch_status_cross_connection_denied_before_db_mutation():
    service, adapter, repo, _ = components()
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        statuses=(batch_status().model_copy(update={"connection_id": "foreign"}),),
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda name: adapter)
    repo.record_provider_status_batch = AsyncMock(return_value=1)
    with pytest.raises(ChannelAdmissionDenied, match="status connection mismatch"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={}, body=b"native-status",
        )
    repo.record_provider_status_batch.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_signature_rejects_native_batch_before_normalization():
    service, adapter, repo, _ = components(verified=False)
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        statuses=(batch_status(),),
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda name: adapter)
    repo.record_provider_status_batch = AsyncMock(return_value=1)
    with pytest.raises(ChannelAdmissionDenied, match="verification"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={}, body=b"unsigned",
        )
    adapter.normalize_events.assert_not_awaited()
    repo.record_provider_status_batch.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


def disabled_whatsapp_ingress(*, matched=True):
    service, adapter, repo, registration = components()
    connection = ChannelConnection(
        connection_id="connection-a", installation_id="whatsapp-cloud",
        tenant_id=TENANT, provider_account_id="10987654321",
        credential_handle="vault://meta", revision=4, enabled=False,
    )
    repo.get_enabled_connection.return_value = None
    repo.get_connection = AsyncMock(return_value=connection)
    repo.record_deactivated_provider_status = AsyncMock(return_value=matched)
    adapter.normalize_deactivated_statuses = AsyncMock(
        return_value=(batch_status(),),
    )
    service._kernel.loader = SimpleNamespace(load_extension=lambda _: adapter)
    return service, adapter, repo, registration


@pytest.mark.asyncio
async def test_deactivated_whatsapp_status_only_route_has_no_chat_or_send_authority():
    service, adapter, repo, _ = disabled_whatsapp_ingress()
    result = await service.verify_and_route_installed(
        tenant_id=TENANT, connection_id="connection-a",
        headers={"X-Hub-Signature-256": "signed"}, body=b"status-only",
    )
    assert result == "status_recorded"
    adapter.normalize_deactivated_statuses.assert_awaited_once()
    repo.record_deactivated_provider_status.assert_awaited_once()
    assert repo.record_deactivated_provider_status.await_args.kwargs["connection"].enabled is False
    adapter.verify_event.assert_not_awaited()
    adapter.normalize_event.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_unmatched_deactivated_status_never_fabricates_delivery():
    service, adapter, repo, _ = disabled_whatsapp_ingress(matched=False)
    result = await service.verify_and_route_installed(
        tenant_id=TENANT, connection_id="connection-a",
        headers={}, body=b"signed-status",
    )
    assert result == "ignored"
    repo.record_deactivated_provider_status.assert_awaited_once()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_historical_status_cannot_bypass_signature_or_mix_with_inbound():
    service, adapter, repo, _ = disabled_whatsapp_ingress()
    adapter.normalize_deactivated_statuses.side_effect = ValueError(
        "Historical WhatsApp callback must contain statuses only"
    )
    with pytest.raises(ChannelAdmissionDenied, match="Historical native status"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={}, body=b"untrusted",
        )
    repo.record_deactivated_provider_status.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_historical_status_refuses_non_whatsapp_and_reenabled_connection():
    service, adapter, repo, _ = disabled_whatsapp_ingress()
    disabled = await repo.get_connection()
    for invalid in (
        disabled.model_copy(update={"installation_id": "telegram-bot"}),
        disabled.model_copy(update={"enabled": True}),
        disabled.model_copy(update={"tenant_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"}),
    ):
        repo.get_connection.return_value = invalid
        with pytest.raises(ChannelAdmissionDenied):
            await service.verify_and_route_installed(
                tenant_id=TENANT, connection_id="connection-a",
                headers={}, body=b"status",
            )
    adapter.normalize_deactivated_statuses.assert_not_awaited()
    repo.record_deactivated_provider_status.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_batch_failure_propagates_and_retries_one_atomic_sql_admission():
    """The shared route never acknowledges an incomplete SQL batch."""
    service, adapter, repo, _ = components()
    first = batch_status()
    second_id = "wamid.status-2"
    second = first.model_copy(update={
        "provider_message_id": second_id,
        "provider_receipt_id": ChannelProviderStatusEvent.receipt_for(
            provider_message_id=second_id,
            recipient_id=first.recipient_id,
            state=first.state,
            provider_timestamp=first.provider_timestamp,
        ),
    })
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        statuses=(first, second),
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda _: adapter)
    repo.record_provider_status_batch = AsyncMock(side_effect=[
        OSError("database transient failure"), 2,
    ])
    service._on_admitted = AsyncMock(return_value=True)

    with pytest.raises(OSError, match="database transient failure"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={"X-Signature": "signed"}, body=b"valid-signed-batch",
        )
    assert repo.record_provider_status_batch.await_count == 1
    assert repo.record_provider_status_batch.await_args.kwargs["statuses"] == (first, second)

    result = await service.verify_and_route_installed(
        tenant_id=TENANT, connection_id="connection-a",
        headers={"X-Signature": "signed"}, body=b"valid-signed-batch",
    )
    assert result == "status_recorded"
    assert adapter.verify_event.await_count == 2
    assert repo.record_provider_status_batch.await_count == 2
    assert repo.record_provider_status_batch.await_args.kwargs["statuses"] == (first, second)
    repo.admit_verified_inbound.assert_not_awaited()
    service._on_admitted.assert_not_awaited()

@pytest.mark.asyncio
async def test_disabled_whatsapp_status_respects_declared_transport_bytes():
    service, adapter, repo, _ = disabled_whatsapp_ingress()
    service._max_native_body_bytes = 131_072
    original_catalog = service._kernel.get_channel_activation_manifest
    def scoped_catalog(installation_id):
        manifest = original_catalog(installation_id)
        if manifest is None:
            return None
        manifest.capabilities.communication_channel.max_native_body_bytes = 65_536
        return manifest
    service._kernel.get_channel_activation_manifest = scoped_catalog
    with pytest.raises(ChannelNativeBodyTooLarge):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={"X-Hub-Signature-256": "signed"},
            body=b"x" * 65_537,
        )
    adapter.normalize_deactivated_statuses.assert_not_awaited()
    repo.record_deactivated_provider_status.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_disabled_whatsapp_missing_transport_catalog_fails_before_signature():
    service, adapter, repo, _ = disabled_whatsapp_ingress()
    service._kernel.get_channel_activation_manifest = lambda _: None
    with pytest.raises(ChannelAdmissionDenied, match="capability unavailable"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={"X-Hub-Signature-256": "signed"},
            body=b"status-only",
        )
    adapter.normalize_deactivated_statuses.assert_not_awaited()
    repo.record_deactivated_provider_status.assert_not_awaited()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", [0, None, True, 2])
async def test_status_batch_requires_complete_integer_repository_ack(reported):
    service, adapter, repo, _ = components()
    adapter.normalize_events = AsyncMock(return_value=ChannelWebhookBatch(
        statuses=(batch_status(),),
    ))
    service._kernel.loader = SimpleNamespace(load_extension=lambda _: adapter)
    repo.record_provider_status_batch.return_value = reported
    with pytest.raises(RuntimeError, match="persistence incomplete"):
        await service.verify_and_route_installed(
            tenant_id=TENANT, connection_id="connection-a",
            headers={"X-Signature": "signed"}, body=b"native-status",
        )
    repo.record_provider_status_batch.assert_awaited_once()
    repo.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_polled_updates_admit_through_the_same_durable_inbox():
    service, adapter, repository, _ = components()
    adapter.poll_updates = AsyncMock(return_value=[])
    outcomes = await service.route_polled_updates(
        tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
        updates=[(741, b"{}"), (742, b"{}")],
    )
    assert outcomes == [(741, "admitted"), (742, "admitted")]
    assert repository.admit_verified_inbound.await_count == 2
    admitted = repository.admit_verified_inbound.await_args_list
    assert all(
        call.kwargs["event"].connection_id == "connection-a"
        for call in admitted
    )
    # The canonical polling adapter capability is structurally required.
    del adapter.poll_updates
    with pytest.raises(ChannelAdmissionDenied, match="polling capability"):
        await service.route_polled_updates(
            tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
            updates=[(741, b"{}")],
        )


@pytest.mark.asyncio
async def test_polled_updates_skip_deterministic_rejections_and_stop_on_failures():
    service, adapter, repository, _ = components()
    adapter.poll_updates = AsyncMock(return_value=[])
    # A deterministic format rejection is skipped so the offset can pass it.
    adapter.normalize_event = AsyncMock(side_effect=ValueError("malformed"))
    outcomes = await service.route_polled_updates(
        tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
        updates=[(741, b"not-json"), (742, b"also-bad")],
    )
    assert outcomes == [(741, "skipped"), (742, "skipped")]
    repository.admit_verified_inbound.assert_not_awaited()

    # Oversized polled bodies are deterministically non-storable.
    adapter.normalize_event = AsyncMock(return_value=None)
    outcomes = await service.route_polled_updates(
        tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
        updates=[(743, b"x" * 5000)],
    )
    assert outcomes == [(743, "skipped")]

    # A nondeterministic admission failure stops the prefix at that update.
    repository.admit_verified_inbound = AsyncMock(
        side_effect=RuntimeError("database unavailable"),
    )
    adapter.normalize_event = AsyncMock(side_effect=ValueError("malformed"))
    adapter.normalize_event.side_effect = None
    from ai_karen_engine.extensions.channels.contracts import InboundChannelEvent as _Event
    adapter.normalize_event = AsyncMock(return_value=_Event(
        connection_id="connection-a", external_event_id="744",
        external_sender_id="1", external_conversation_id="1",
        message_kind="text", text="hi",
    ))
    repository.admit_verified_inbound = AsyncMock(
        side_effect=RuntimeError("database unavailable"),
    )
    outcomes = await service.route_polled_updates(
        tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
        updates=[(744, b"{}"), (745, b"{}")],
    )
    assert outcomes == [(744, "denied")]
    repository.admit_verified_inbound.assert_awaited_once()


@pytest.mark.asyncio
async def test_polled_updates_route_link_proofs_without_chat_admission():
    service, adapter, repository, _ = components()
    adapter.poll_updates = AsyncMock(return_value=[])
    repository.consume_verified_link = AsyncMock(return_value=SimpleNamespace(
        tenant_id=TENANT, user_id="user-9", connection_id="connection-a",
        binding_id="binding-9",
    ))
    proof = "/link " + "A" * 43
    from ai_karen_engine.extensions.channels.contracts import InboundChannelEvent as _Event
    adapter.normalize_event = AsyncMock(return_value=_Event(
        connection_id="connection-a", external_event_id="746",
        external_sender_id="9", external_conversation_id="9",
        message_kind="text", text=proof,
    ))
    outcomes = await service.route_polled_updates(
        tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
        updates=[(746, b"{}")],
    )
    assert outcomes == [(746, "linked")]
    repository.consume_verified_link.assert_awaited_once()
    repository.admit_verified_inbound.assert_not_awaited()


@pytest.mark.asyncio
async def test_polled_updates_refuse_foreign_or_inactive_connections():
    service, adapter, repository, _ = components(enabled=False)
    with pytest.raises(ChannelAdmissionDenied, match="inactive or outside"):
        await service.route_polled_updates(
            tenant_id=TENANT, connection_id="connection-a", adapter=adapter,
            updates=[(741, b"{}")],
        )
    adapter.normalize_event.assert_not_awaited()
    service2, adapter2, _, _ = components()
    service2._kernel.is_canonical_channel_adapter = lambda _, given: False
    with pytest.raises(ChannelAdmissionDenied, match="installed host code"):
        await service2.route_polled_updates(
            tenant_id=TENANT, connection_id="connection-a", adapter=adapter2,
            updates=[(741, b"{}")],
        )
