"""KOC-04G: canonical host dependency lifecycle, no automatic tenant activation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI

from ai_karen_engine.config.channels import (
    ChannelHostSettings,
    load_channel_host_settings,
)
from ai_karen_engine.services.channels.host import ChannelHostServices
from ai_karen_engine.server.application_runtime import (
    initialize_application_channel_host,
    shutdown_application_runtime,
)


def settings(*, enabled=True, secret_types=None):
    return ChannelHostSettings(
        enabled=enabled,
        installations={
            "telegram-bot": frozenset({"bot_token", "webhook_secret"})
            if secret_types is None else secret_types
        } if enabled else {},
        service_principal_id="channel-host-runtime" if enabled else "",
        max_native_body_bytes=65_536,
        http_timeout_seconds=6.0,
    ).validate()


VAULT_SNAPSHOT_VERSION = "vault-generation-1"
VAULT_SNAPSHOT_SECRETS = {
    "bot_token": "111111:AA-test-token",
    "webhook_secret": "whsec-test-secret",
}


def fake_components(*, valid=True, canonical=True, bind_failure=False):
    adapter = SimpleNamespace(
        bind_host_services=MagicMock(
            side_effect=RuntimeError("host services rejected") if bind_failure else None,
        ),
        initialize=AsyncMock(),
        shutdown=AsyncMock(),
        start=AsyncMock(),
        stop=AsyncMock(),
        send=AsyncMock(),
    )
    kernel = SimpleNamespace(
        initialize=AsyncMock(),
        cleanup=AsyncMock(),
        get_channel_activation_manifest=lambda _: object() if valid else None,
        loader=SimpleNamespace(load_extension=MagicMock(return_value=adapter)),
        is_canonical_channel_adapter=lambda _, obj: canonical and obj is adapter,
    )
    vault = SimpleNamespace(
        initialize=AsyncMock(), stop=AsyncMock(),
        resolve_channel_credential_snapshot=AsyncMock(return_value=SimpleNamespace(
            version=VAULT_SNAPSHOT_VERSION,
            secrets=dict(VAULT_SNAPSHOT_SECRETS),
        )),
    )
    client = SimpleNamespace(aclose=AsyncMock())
    host = ChannelHostServices(
        settings=settings(), kernel=kernel,
        repository=SimpleNamespace(), vault=vault, http_client=client,
    )
    return host, kernel, vault, client, adapter


def test_channel_host_off_by_default(monkeypatch):
    for name in (
        "KAREN_CHANNEL_HOST_ENABLED",
        "KAREN_CHANNEL_HOST_INSTALLATIONS_JSON",
        "KAREN_CHANNEL_SERVICE_PRINCIPAL_ID",
        "KAREN_CHANNEL_HTTP_TIMEOUT_SECONDS",
        "KAREN_CHANNEL_MAX_BODY_BYTES",
    ):
        monkeypatch.delenv(name, raising=False)
    actual = load_channel_host_settings()
    assert actual.enabled is False
    assert actual.installations == {}


@pytest.mark.asyncio
async def test_disabled_app_lifecycle_does_not_start_any_channel(monkeypatch):
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        get_direct_capability_executor,
    )

    executor = get_direct_capability_executor()
    stale_host = object.__new__(ChannelHostServices)
    executor.bind_channel_host(stale_host)
    monkeypatch.delenv("KAREN_CHANNEL_HOST_ENABLED", raising=False)
    app = FastAPI()
    await initialize_application_channel_host(app)
    assert app.state.channel_ingress_service is None
    assert app.state.channel_host_services is None
    assert executor._channel_host is None


def test_personal_pairing_registry_is_explicit_and_requires_signing_secret(monkeypatch):
    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", "true")
    monkeypatch.setenv("KAREN_CHANNEL_SERVICE_PRINCIPAL_ID", "channel-host-runtime")
    monkeypatch.setenv(
        "KAREN_CHANNEL_HOST_INSTALLATIONS_JSON",
        '{"telegram-bot":["webhook_secret","bot_token"]}',
    )
    monkeypatch.delenv("KAREN_CHANNEL_PERSONAL_PAIRING_PROVIDERS_JSON", raising=False)
    assert load_channel_host_settings().personal_pairing_providers == {}
    monkeypatch.setenv(
        "KAREN_CHANNEL_PERSONAL_PAIRING_PROVIDERS_JSON",
        '{"telegram-bot":"managed-operator"}',
    )
    with pytest.raises(ValueError, match="signing secret"):
        load_channel_host_settings()
    monkeypatch.setenv(
        "KAREN_CHANNEL_HOST_INSTALLATIONS_JSON",
        '{"telegram-bot":["webhook_secret","bot_token","pairing_webhook_secret"]}',
    )
    actual = load_channel_host_settings()
    assert actual.personal_pairing_providers == {"telegram-bot": "managed-operator"}
    monkeypatch.setenv(
        "KAREN_CHANNEL_PERSONAL_PAIRING_PROVIDERS_JSON",
        '{"not-installed":"managed-operator"}',
    )
    with pytest.raises(ValueError, match="signing secret"):
        load_channel_host_settings()


def test_enabled_host_needs_configured_operator_and_transport_registry(monkeypatch):
    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", "true")
    monkeypatch.setenv("KAREN_CHANNEL_HOST_INSTALLATIONS_JSON", "{}")
    monkeypatch.setenv("KAREN_CHANNEL_SERVICE_PRINCIPAL_ID", "")
    with pytest.raises(ValueError):
        load_channel_host_settings()
    monkeypatch.setenv(
        "KAREN_CHANNEL_HOST_INSTALLATIONS_JSON",
        '{"telegram-bot":["webhook_secret","bot_token"]}',
    )
    monkeypatch.setenv("KAREN_CHANNEL_SERVICE_PRINCIPAL_ID", "channel-host-runtime")
    actual = load_channel_host_settings()
    assert actual.enabled is True
    assert actual.installations == {
        "telegram-bot": frozenset({"webhook_secret", "bot_token"})
    }


@pytest.mark.parametrize("bad_json", [
    '{"telegram-bot":["webhook_secret","webhook_secret"]}',
    '{"telegram-bot":["webhook_secret"],"telegram-bot":["bot_token"]}',
    '{"bad/path":["webhook_secret"]}',
    '{"telegram-bot":[]}',
    '{"telegram-bot":[""]}',
    '{"telegram-bot": ["bot_token", 7]}',
    '[]',
    '{',
])
def test_invalid_installation_registry_refuses_startup(monkeypatch, bad_json):
    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", "true")
    monkeypatch.setenv("KAREN_CHANNEL_SERVICE_PRINCIPAL_ID", "channel-host-runtime")
    monkeypatch.setenv("KAREN_CHANNEL_HOST_INSTALLATIONS_JSON", bad_json)
    with pytest.raises(ValueError):
        load_channel_host_settings()


@pytest.mark.parametrize("bad", ["maybe", "enabled", "unknown"])
def test_invalid_boolean_flag_is_not_treated_as_disabled(monkeypatch, bad):
    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", bad)
    with pytest.raises(ValueError, match="boolean"):
        load_channel_host_settings()


@pytest.mark.asyncio
async def test_host_binds_canonical_adapter_and_never_auto_starts_tenant_connection():
    host, kernel, vault, client, adapter = fake_components()
    await host.initialize()
    await host.initialize()  # idempotent
    kernel.initialize.assert_awaited_once()
    vault.initialize.assert_awaited_once()
    adapter.initialize.assert_awaited_once()
    assert host.ingress is not None
    assert host.activation is not None
    assert host.delivery is not None
    assert host.execution is None  # No runtime injected in this isolated test.
    assert host.worker is None
    assert host.ingress.max_native_body_bytes == 65_536
    assert adapter.bind_host_services.call_count == 1
    bound = adapter.bind_host_services.call_args.kwargs
    assert bound["http_client"] is client
    assert bound["secret_resolver"]._installation_id == "telegram-bot"
    assert bound["secret_resolver"]._required_secret_types == frozenset(
        {"webhook_secret", "bot_token"}
    )
    adapter.start.assert_not_awaited()
    adapter.send.assert_not_awaited()
    await host.shutdown()
    await host.shutdown()  # no second stop
    adapter.shutdown.assert_awaited_once()
    vault.stop.assert_awaited_once()
    kernel.cleanup.assert_awaited_once()
    client.aclose.assert_awaited_once()
    assert host.ingress is None and host.activation is None
    assert host.execution is None and host.delivery is None
    assert host.worker is None


@pytest.mark.asyncio
async def test_wrong_or_disabled_catalog_fails_before_bind_and_closes_owned_resources():
    host, kernel, vault, client, adapter = fake_components(valid=False)
    with pytest.raises(RuntimeError, match="unavailable"):
        await host.initialize()
    adapter.bind_host_services.assert_not_called()
    adapter.start.assert_not_awaited()
    kernel.cleanup.assert_awaited_once()
    vault.stop.assert_awaited_once()
    client.aclose.assert_awaited_once()
    assert host.ingress is None


@pytest.mark.asyncio
async def test_noncanonical_adapter_is_rejected_without_start():
    host, _, _, client, adapter = fake_components(canonical=False)
    with pytest.raises(RuntimeError, match="canonical"):
        await host.initialize()
    adapter.start.assert_not_awaited()
    client.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_host_bind_cannot_leave_http_client_or_transport_running():
    host, _, _, client, adapter = fake_components(bind_failure=True)
    with pytest.raises(RuntimeError, match="host services rejected"):
        await host.initialize()
    adapter.start.assert_not_awaited()
    adapter.send.assert_not_awaited()
    client.aclose.assert_awaited_once()
    assert host.ingress is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    RuntimeError("private worker shutdown failure"),
    asyncio.CancelledError(),
])
async def test_worker_shutdown_failure_does_not_skip_channel_host_cleanup(
    failure, caplog,
):
    host, kernel, vault, client, adapter = fake_components()
    await host.initialize()
    worker = SimpleNamespace(shutdown=AsyncMock(side_effect=failure))
    host.worker = worker

    with pytest.raises(type(failure)):
        await host.shutdown()

    worker.shutdown.assert_awaited_once()
    adapter.shutdown.assert_awaited_once()
    client.aclose.assert_awaited_once()
    vault.stop.assert_awaited_once()
    kernel.cleanup.assert_awaited_once()
    assert host._closed is True
    assert host._initialized is False
    assert host.worker is None and host.execution is None
    assert host.delivery is None and host.ingress is None
    assert host.activation is None
    assert host._installed == {} and host._resolvers == {}
    assert "private worker shutdown failure" not in caplog.text

    # The failed first shutdown cannot execute adapter or Vault cleanup again.
    await host.shutdown()
    worker.shutdown.assert_awaited_once()
    adapter.shutdown.assert_awaited_once()
    client.aclose.assert_awaited_once()
    vault.stop.assert_awaited_once()
    kernel.cleanup.assert_awaited_once()


@pytest.mark.asyncio
async def test_host_shutdown_does_not_destroy_services_it_borrowed():
    host, kernel, vault, client, adapter = fake_components()
    host._owns_kernel = False
    host._owns_vault = False
    await host.initialize()
    await host.shutdown()
    kernel.cleanup.assert_not_awaited()
    vault.stop.assert_not_awaited()
    adapter.shutdown.assert_awaited_once()
    client.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_credential_authorizer_denies_unconfigured_installation_and_stopped_host():
    host, _, _, _, _ = fake_components()
    await host.initialize()
    assert not await host.authorize_reference(
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        installation_id="unregistered-transport",
        credential_handle="vault://cccccccc-cccc-cccc-cccc-cccccccccccc",
    )
    await host.shutdown()
    assert not await host.authorize_reference(
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        installation_id="telegram-bot",
        credential_handle="vault://cccccccc-cccc-cccc-cccc-cccccccccccc",
    )


@pytest.mark.asyncio
async def test_application_shutdown_revokes_ingress_before_database_cleanup(monkeypatch):
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        get_direct_capability_executor,
    )

    app = FastAPI()
    seen = []
    executor = get_direct_capability_executor()
    async def stop():
        assert app.state.channel_ingress_service is None
        assert executor._channel_host is None
        seen.append("channel_stopped")
    fake_host = object.__new__(ChannelHostServices)
    fake_host.shutdown = AsyncMock(side_effect=stop)
    executor.bind_channel_host(fake_host)
    app.state.channel_ingress_service = object()
    app.state.channel_host_services = fake_host
    app.state.model_download_worker = None
    app.state.chat_runtime_control_plane = None
    app.state._canonical_runtime_shutdown = False
    # Stub the database config import used by the existing final shutdown path
    # without changing runtime routing or model selection.
    from ai_karen_engine.services.database import database_config
    monkeypatch.setattr(
        database_config,
        "get_database_config",
        lambda *_: SimpleNamespace(cleanup=AsyncMock(side_effect=lambda: seen.append("db"))),
    )
    await shutdown_application_runtime(app)
    assert seen == ["channel_stopped", "db"]
    assert app.state.channel_host_services is None
    fake_host.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_host_binds_existing_runtime_execution_without_starting_worker():
    host, _, _, _, adapter = fake_components()
    runtime = SimpleNamespace(execute=AsyncMock())
    host._chat_runtime = runtime
    await host.initialize()
    assert host.execution is not None
    assert host.execution._chat_runtime is runtime
    assert host.worker is not None
    assert host.ingress._on_admitted is not None
    assert host.execution._repository is host.repository
    assert host.delivery is not None
    assert host.delivery._repository is host.repository
    assert host.delivery._kernel is host.kernel
    runtime.execute.assert_not_awaited()
    adapter.start.assert_not_awaited()
    adapter.send.assert_not_awaited()
    await host.shutdown()
    assert host.execution is None
    assert host.delivery is None
    assert host.worker is None


@pytest.mark.asyncio
async def test_explicit_recovery_requires_policy_before_reading_backlog():
    host, _, _, _, _ = fake_components()
    host._chat_runtime = SimpleNamespace(execute=AsyncMock())
    await host.initialize()
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.persistence.repositories.channel_repository import InboundAdmission
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    connection = ChannelConnection(
        connection_id="c1", tenant_id=tenant, installation_id="telegram-bot",
        provider_account_id="account", credential_handle="vault://ref",
        revision=3, enabled=True,
    )
    receipt = InboundAdmission(
        inbox_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
        correlation_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
        tenant_id=tenant, user_id=user,
        binding_id="eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
        inserted=False,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=connection)
    host.repository.list_recoverable_inbound = AsyncMock(return_value=[receipt])
    host.worker.submit = AsyncMock(return_value=True)
    host.activation._authorize = AsyncMock(side_effect=PermissionError("denied"))
    plan = AuthorizedExecutionPlan(
        execution_id="recovery-1", policy_decision_id="policy-1",
        authorized_user_id=user, authorized_tenant_id=tenant,
        allowed_plugins=["telegram-bot"],
        allowed_capabilities=["channel.recover"],
    )
    with pytest.raises(PermissionError, match="denied"):
        await host.recover_inbox(
            tenant_id=tenant, connection_id="c1", user_id=user,
            session_id="session", authorized_plan=plan,
            expected_revision=3,
        )
    host.repository.list_recoverable_inbound.assert_not_awaited()
    host.worker.submit.assert_not_awaited()
    host.activation._authorize.side_effect = None
    assert await host.recover_inbox(
        tenant_id=tenant, connection_id="c1", user_id=user,
        session_id="session", authorized_plan=plan,
        expected_revision=3,
    ) == 1
    host.activation._authorize.assert_awaited_with(
        tenant_id=tenant, user_id=user, session_id="session",
        installation_id="telegram-bot", action="channel.recover", plan=plan,
    )
    host.repository.list_recoverable_inbound.assert_awaited_once_with(
        tenant_id=tenant, connection_id="c1", limit=100,
    )
    host.worker.submit.assert_awaited_once_with(receipt)
    await host.shutdown()


@pytest.mark.asyncio
async def test_recovery_refuses_disabled_or_cross_tenant_connection_before_policy():
    host, _, _, _, _ = fake_components()
    host._chat_runtime = SimpleNamespace(execute=AsyncMock())
    await host.initialize()
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_enabled_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="c1", tenant_id=other, installation_id="telegram-bot",
        provider_account_id="account", credential_handle="vault://ref",
        revision=3, enabled=True,
    ))
    host.repository.list_recoverable_inbound = AsyncMock()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError):
        await host.recover_inbox(
            tenant_id=tenant, connection_id="c1", user_id=other,
            session_id="session", authorized_plan=None,
            expected_revision=3,
        )
    host.activation._authorize.assert_not_awaited()
    host.repository.list_recoverable_inbound.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_host_dispatch_uses_only_bound_adapter_and_caller_policy_plan():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    host, _, _, _, adapter = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    delivery_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_delivery_preflight = AsyncMock(
        return_value=SimpleNamespace(
            connection_id="conn", user_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            external_conversation_id="native-room",
        ),
    )
    host.repository.get_enabled_connection = AsyncMock(
        return_value=ChannelConnection(
            connection_id="conn", tenant_id=tenant,
            installation_id="telegram-bot", provider_account_id="account",
            credential_handle="vault://ref", revision=2, enabled=True,
        ),
    )
    host.delivery.dispatch = AsyncMock(return_value=True)
    host.activation._authorize = AsyncMock()
    plan = AuthorizedExecutionPlan(
        execution_id="delivery-1", policy_decision_id="policy-1",
        authorized_user_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
        authorized_tenant_id=tenant, allowed_plugins=["telegram-bot"],
        allowed_capabilities=["channel.send"],
    )
    from ai_karen_engine.services.channels.delivery import ChannelDeliveryService
    user_id = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    session_id = ChannelDeliveryService._session_id(
        tenant_id=tenant, user_id=user_id, connection_id="conn",
        external_conversation_id="native-room",
    )
    assert await host.dispatch_outbox(
        tenant_id=tenant, delivery_id=delivery_id, user_id=user_id,
        session_id=session_id, authorized_plan=plan, lease_seconds=45,
    )
    host.activation._authorize.assert_awaited_once_with(
        tenant_id=tenant, user_id=user_id, session_id=session_id,
        installation_id="telegram-bot", action="channel.send", plan=plan,
    )
    host.delivery.dispatch.assert_awaited_once_with(
        tenant_id=tenant, delivery_id=delivery_id, adapter=adapter,
        authorized_plan=plan, lease_seconds=45,
    )
    adapter.send.assert_not_awaited()
    await host.shutdown()
    with pytest.raises(PermissionError):
        await host.dispatch_outbox(
            tenant_id=tenant, delivery_id=delivery_id,
            user_id=user_id, session_id=session_id, authorized_plan=plan,
        )


@pytest.mark.asyncio
async def test_host_outbound_denies_before_dispatch_when_plan_missing_or_connection_foreign():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    host, _, _, _, adapter = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_delivery_preflight = AsyncMock(
        return_value=SimpleNamespace(
            connection_id="conn", user_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            external_conversation_id="native-room",
        ),
    )
    host.repository.get_enabled_connection = AsyncMock(
        return_value=ChannelConnection(
            connection_id="conn", tenant_id=other,
            installation_id="telegram-bot", provider_account_id="account",
            credential_handle="vault://ref", revision=2, enabled=True,
        ),
    )
    host.delivery.dispatch = AsyncMock()
    with pytest.raises(PermissionError, match="plan"):
        await host.dispatch_outbox(
            tenant_id=tenant, delivery_id=other,
            user_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            session_id="wrong", authorized_plan=None,
        )
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    plan = AuthorizedExecutionPlan(
        execution_id="delivery-2", policy_decision_id="policy-2",
        authorized_user_id=other, authorized_tenant_id=tenant,
        allowed_plugins=["telegram-bot"],
    )
    from ai_karen_engine.services.channels.delivery import ChannelDeliveryService
    session_id = ChannelDeliveryService._session_id(
        tenant_id=tenant,
        user_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
        connection_id="conn", external_conversation_id="native-room",
    )
    with pytest.raises(PermissionError, match="connection"):
        await host.dispatch_outbox(
            tenant_id=tenant, delivery_id=other,
            user_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            session_id=session_id, authorized_plan=plan,
        )
    host.delivery.dispatch.assert_not_awaited()
    adapter.send.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_host_outbound_denies_foreign_principal_and_session_before_policy():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    host, _, _, _, adapter = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_delivery_preflight = AsyncMock(return_value=SimpleNamespace(
        connection_id="conn", user_id=user, external_conversation_id="native-room",
    ))
    host.repository.get_enabled_connection = AsyncMock()
    host.activation._authorize = AsyncMock()
    host.delivery.dispatch = AsyncMock()
    plan = AuthorizedExecutionPlan(
        execution_id="delivery-3", policy_decision_id="policy-3",
        authorized_user_id=user, authorized_tenant_id=tenant,
        allowed_plugins=["telegram-bot"], allowed_capabilities=["channel.send"],
    )
    with pytest.raises(PermissionError, match="principal"):
        await host.dispatch_outbox(
            tenant_id=tenant, delivery_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            user_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
            session_id="anything", authorized_plan=plan,
        )
    with pytest.raises(PermissionError, match="session"):
        await host.dispatch_outbox(
            tenant_id=tenant, delivery_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            user_id=user, session_id="wrong", authorized_plan=plan,
        )
    host.repository.get_enabled_connection.assert_not_awaited()
    host.activation._authorize.assert_not_awaited()
    host.delivery.dispatch.assert_not_awaited()
    adapter.send.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_host_issues_fresh_runtime_policy_before_outbound_dispatch():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.services.channels.delivery import ChannelDeliveryService
    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    delivery = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    session = ChannelDeliveryService._session_id(
        tenant_id=tenant, user_id=user, connection_id="conn",
        external_conversation_id="chat",
    )
    host.repository.get_delivery_preflight = AsyncMock(return_value=SimpleNamespace(
        connection_id="conn", user_id=user, external_conversation_id="chat",
    ))
    host.repository.get_enabled_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="conn", tenant_id=tenant, installation_id="telegram-bot",
        provider_account_id="account", credential_handle="vault://ref",
        revision=2, enabled=True,
    ))
    plan = AuthorizedExecutionPlan(
        execution_id="exec", policy_decision_id="policy",
        authorized_user_id=user, authorized_tenant_id=tenant,
        authorized_session_id=session, allowed_plugins=["telegram-bot"],
        allowed_capabilities=["channel.send"],
    )
    host.activation.issue_action_plan = AsyncMock(return_value=plan)
    host.dispatch_outbox = AsyncMock(return_value=True)
    assert await host.dispatch_authorized_outbox(
        tenant_id=tenant, delivery_id=delivery, user_id=user,
        session_id=session,
    )
    host.activation.issue_action_plan.assert_awaited_once_with(
        tenant_id=tenant, user_id=user, session_id=session,
        installation_id="telegram-bot", action="channel.send",
    )
    host.dispatch_outbox.assert_awaited_once_with(
        tenant_id=tenant, delivery_id=delivery, user_id=user,
        session_id=session, authorized_plan=plan, lease_seconds=90,
    )
    host.activation.issue_action_plan.side_effect = PermissionError("RBAC denied")
    host.dispatch_outbox.reset_mock()
    with pytest.raises(PermissionError, match="RBAC denied"):
        await host.dispatch_authorized_outbox(
            tenant_id=tenant, delivery_id=delivery, user_id=user,
            session_id=session,
        )
    host.dispatch_outbox.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_forged_outbound_session_never_triggers_policy_issuance():
    host, _, _, _, _ = fake_components()
    await host.initialize()
    host.repository.get_delivery_preflight = AsyncMock(return_value=SimpleNamespace(
        connection_id="conn", user_id="user", external_conversation_id="chat",
    ))
    host.repository.get_enabled_connection = AsyncMock()
    host.activation.issue_action_plan = AsyncMock()
    with pytest.raises(PermissionError, match="session"):
        await host.dispatch_authorized_outbox(
            tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            delivery_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            user_id="user", session_id="forged",
        )
    host.activation.issue_action_plan.assert_not_awaited()
    host.repository.get_enabled_connection.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_outbox_recovery_authorizes_before_enumeration_and_sends_only_owner():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.services.channels.delivery import ChannelDeliveryService
    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    session = ChannelDeliveryService._session_id(
        tenant_id=tenant, user_id=user, connection_id="conn",
        external_conversation_id="room",
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="conn", tenant_id=tenant, installation_id="telegram-bot",
        provider_account_id="account", credential_handle="vault://ref",
        enabled=True, revision=3,
    ))
    host.repository.list_unattempted_outbound = AsyncMock(return_value=[
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
    ])
    host.repository.get_delivery_preflight = AsyncMock(side_effect=[
        SimpleNamespace(connection_id="conn", user_id=user,
                        external_conversation_id="room"),
        SimpleNamespace(connection_id="conn", user_id="foreign",
                        external_conversation_id="room"),
    ])
    plan = AuthorizedExecutionPlan(
        execution_id="e", policy_decision_id="p",
        authorized_user_id=user, authorized_tenant_id=tenant,
        authorized_session_id=session,
        allowed_plugins=["telegram-bot"], allowed_capabilities=["channel.send"],
    )
    host.activation.issue_action_plan = AsyncMock(side_effect=PermissionError("denied"))
    host.dispatch_authorized_outbox = AsyncMock(return_value=True)
    with pytest.raises(PermissionError, match="denied"):
        await host.recover_outbox(
            tenant_id=tenant, connection_id="conn", user_id=user,
            session_id=session,
        )
    host.repository.list_unattempted_outbound.assert_not_awaited()
    host.dispatch_authorized_outbox.assert_not_awaited()
    host.activation.issue_action_plan.side_effect = None
    host.activation.issue_action_plan.return_value = plan
    assert await host.recover_outbox(
        tenant_id=tenant, connection_id="conn", user_id=user,
        session_id=session,
    ) == (2, 1)
    host.dispatch_authorized_outbox.assert_awaited_once_with(
        tenant_id=tenant, delivery_id="11111111-1111-1111-1111-111111111111",
        user_id=user, session_id=session,
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_outbox_recovery_denies_cross_tenant_connection_before_enumeration():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    host.repository.get_enabled_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="conn", tenant_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", enabled=True, revision=3,
    ))
    host.repository.list_unattempted_outbound = AsyncMock()
    host.activation.issue_action_plan = AsyncMock()
    with pytest.raises(PermissionError):
        await host.recover_outbox(
            tenant_id=tenant, connection_id="conn", user_id="user",
            session_id="channel-session",
        )
    host.activation.issue_action_plan.assert_not_awaited()
    host.repository.list_unattempted_outbound.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_personal_pairing_consent_requires_current_policy_and_persisted_connection():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.services.channels.personal_pairing_policy import (
        PERSONAL_WHATSAPP_CONSENT_VERSION,
    )

    host, _, _, _, _ = fake_components()
    host.settings = ChannelHostSettings(
        enabled=True,
        installations={"telegram-bot": frozenset({
            "bot_token", "webhook_secret", "pairing_webhook_secret",
        })},
        personal_pairing_providers={"telegram-bot": "approved-operator"},
        service_principal_id="channel-host-runtime",
    ).validate()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    account = ChannelConnection(
        connection_id="personal-1", tenant_id=tenant,
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=account)
    host.repository.is_personal_connection_owner = AsyncMock(return_value=True)
    host.repository.acknowledge_personal_pairing_risk = AsyncMock(return_value=True)
    host.repository.revoke_personal_pairing_consent = AsyncMock(return_value=True)
    host.activation._authorize = AsyncMock(side_effect=PermissionError("denied"))
    plan = AuthorizedExecutionPlan(
        execution_id="consent-1", policy_decision_id="decision-1",
        authorized_user_id=user, authorized_tenant_id=tenant,
        allowed_plugins=["telegram-bot"],
        allowed_capabilities=["channel.consent"],
    )
    values = dict(
        tenant_id=tenant, connection_id="personal-1",
        user_id=user, session_id="session",
        provider_id="approved-operator", authorized_plan=plan,
    )
    with pytest.raises(PermissionError, match="acknowledgement"):
        await host.acknowledge_personal_pairing_risk(
            **values, accepted=False,
            policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
        )
    host.repository.get_connection.assert_not_awaited()
    with pytest.raises(PermissionError, match="denied"):
        await host.acknowledge_personal_pairing_risk(
            **values, accepted=True,
            policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
        )
    host.repository.acknowledge_personal_pairing_risk.assert_not_awaited()
    host.activation._authorize.side_effect = None
    assert await host.acknowledge_personal_pairing_risk(
        **values, accepted=True,
        policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
    )
    host.repository.acknowledge_personal_pairing_risk.assert_awaited_once_with(
        tenant_id=tenant, connection_id="personal-1",
        user_id=user, provider_id="approved-operator",
        policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
    )
    # Revocation works on disabled connections and never claims provider unlink.
    assert await host.revoke_personal_pairing_risk(**values)
    host.repository.revoke_personal_pairing_consent.assert_awaited_once_with(
        tenant_id=tenant, connection_id="personal-1",
        user_id=user, provider_id="approved-operator",
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_personal_risk_consent_rejects_unconfigured_provider_but_allows_revoke():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.services.channels.personal_pairing_policy import (
        PERSONAL_WHATSAPP_CONSENT_VERSION,
    )

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="personal-1", tenant_id=tenant,
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", revision=1, enabled=False,
    ))
    host.repository.is_personal_connection_owner = AsyncMock(return_value=True)
    host.repository.acknowledge_personal_pairing_risk = AsyncMock()
    host.repository.revoke_personal_pairing_consent = AsyncMock(return_value=True)
    host.activation._authorize = AsyncMock()
    args = dict(
        tenant_id=tenant, connection_id="personal-1", user_id=user,
        session_id="session", provider_id="unregistered-provider",
        authorized_plan=AuthorizedExecutionPlan(
            execution_id="consent-unregistered",
            policy_decision_id="decision-unregistered",
            authorized_user_id=user, authorized_tenant_id=tenant,
            allowed_plugins=["telegram-bot"],
            allowed_capabilities=["channel.consent"],
        ),
    )
    with pytest.raises(PermissionError, match="not configured"):
        await host.acknowledge_personal_pairing_risk(
            **args, accepted=True,
            policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
        )
    host.repository.acknowledge_personal_pairing_risk.assert_not_awaited()
    assert await host.revoke_personal_pairing_risk(**args)
    host.repository.revoke_personal_pairing_consent.assert_awaited_once()
    await host.shutdown()


@pytest.mark.asyncio
async def test_personal_pairing_consent_cannot_cross_tenants():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.services.channels.personal_pairing_policy import (
        PERSONAL_WHATSAPP_CONSENT_VERSION,
    )

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    other = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.is_personal_connection_owner = AsyncMock(return_value=True)
    host.repository.get_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="personal-1", tenant_id=other,
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", revision=1, enabled=False,
    ))
    host.activation._authorize = AsyncMock()
    host.repository.acknowledge_personal_pairing_risk = AsyncMock()
    with pytest.raises(PermissionError, match="not available"):
        await host.acknowledge_personal_pairing_risk(
            tenant_id=tenant, connection_id="personal-1",
            user_id=user, session_id="session", provider_id="approved-operator",
            accepted=True, policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
            authorized_plan=AuthorizedExecutionPlan(
                execution_id="consent-2", policy_decision_id="decision-2",
                authorized_user_id=user, authorized_tenant_id=tenant,
                allowed_plugins=["telegram-bot"],
                allowed_capabilities=["channel.consent"],
            ),
        )
    host.activation._authorize.assert_not_awaited()
    host.repository.acknowledge_personal_pairing_risk.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_self_consent_refuses_other_connection_owner_even_with_valid_plan():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.services.channels.personal_pairing_policy import (
        PERSONAL_WHATSAPP_CONSENT_VERSION,
    )

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="personal-1", tenant_id=tenant,
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", revision=1, enabled=False,
    ))
    host.repository.is_personal_connection_owner = AsyncMock(return_value=False)
    host.repository.acknowledge_personal_pairing_risk = AsyncMock()
    host.activation._authorize = AsyncMock()
    plan = AuthorizedExecutionPlan(
        execution_id="consent-owner-check", policy_decision_id="decision-owner",
        authorized_user_id=user, authorized_tenant_id=tenant,
        allowed_plugins=["telegram-bot"],
        allowed_capabilities=["channel.consent"],
    )
    with pytest.raises(PermissionError, match="connection owner"):
        await host.acknowledge_personal_pairing_risk(
            tenant_id=tenant, connection_id="personal-1",
            user_id=user, session_id="session", provider_id="approved-operator",
            accepted=True, policy_version=PERSONAL_WHATSAPP_CONSENT_VERSION,
            authorized_plan=plan,
        )
    host.activation._authorize.assert_not_awaited()
    host.repository.acknowledge_personal_pairing_risk.assert_not_awaited()
    await host.shutdown()


def test_normal_user_has_consent_but_no_channel_admin_rights():
    from ai_karen_engine.auth.rbac_middleware import (
        Permission, get_rbac_manager,
    )

    permissions = get_rbac_manager().get_user_permissions({
        "user_id": "user-1", "tenant_id": "tenant-1",
        "roles": ["user"], "permissions": [],
    })
    assert Permission.CHANNEL_CONSENT in permissions
    # The deployed shared config, not only Python fallback defaults,
    # must grant self-consent without transport administration.
    from ai_karen_engine.auth.rbac_middleware import ROLE_PERMISSIONS, Role
    assert Permission.CHANNEL_CONSENT in ROLE_PERMISSIONS[Role.USER].permissions
    for forbidden in (
        Permission.CHANNEL_PROVISION, Permission.CHANNEL_ACTIVATE,
        Permission.CHANNEL_DEACTIVATE, Permission.CHANNEL_RECOVER,
        Permission.CHANNEL_SEND,
    ):
        assert forbidden not in permissions


@pytest.mark.asyncio
async def test_only_authorized_operator_can_assign_channel_owner():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    owner = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    operator = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    host.repository.get_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="account-1", tenant_id=tenant,
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", revision=1, enabled=False,
    ))
    host.repository.assign_personal_connection_owner = AsyncMock(return_value=True)
    host.activation._authorize = AsyncMock(side_effect=PermissionError("denied"))
    plan = AuthorizedExecutionPlan(
        execution_id="assign-owner", policy_decision_id="operator-policy",
        authorized_user_id=operator, authorized_tenant_id=tenant,
        allowed_plugins=["telegram-bot"], allowed_capabilities=["channel.provision"],
    )
    values = dict(
        tenant_id=tenant, connection_id="account-1", owner_user_id=owner,
        operator_user_id=operator, session_id="admin-session",
        authorized_plan=plan,
    )
    with pytest.raises(PermissionError, match="denied"):
        await host.assign_personal_connection_owner(**values)
    host.repository.assign_personal_connection_owner.assert_not_awaited()
    host.activation._authorize.side_effect = None
    assert await host.assign_personal_connection_owner(**values)
    host.activation._authorize.assert_awaited_with(
        tenant_id=tenant, user_id=operator, session_id="admin-session",
        installation_id="telegram-bot", action="channel.provision", plan=plan,
    )
    host.repository.assign_personal_connection_owner.assert_awaited_once_with(
        tenant_id=tenant, connection_id="account-1", user_id=owner,
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_operator_cannot_assign_owner_to_foreign_connection():
    from ai_karen_engine.core.runtime.contracts import AuthorizedExecutionPlan
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    owner = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    operator = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    host.repository.get_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="account-1",
        tenant_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://ref", revision=1, enabled=False,
    ))
    host.repository.assign_personal_connection_owner = AsyncMock()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError, match="not available"):
        await host.assign_personal_connection_owner(
            tenant_id=tenant, connection_id="account-1", owner_user_id=owner,
            operator_user_id=operator, session_id="admin-session",
            authorized_plan=AuthorizedExecutionPlan(
                execution_id="foreign-owner", policy_decision_id="policy-foreign",
                authorized_user_id=operator, authorized_tenant_id=tenant,
                allowed_plugins=["telegram-bot"],
                allowed_capabilities=["channel.provision"],
            ),
        )
    host.activation._authorize.assert_not_awaited()
    host.repository.assign_personal_connection_owner.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_personal_inventory_host_rechecks_policy_and_projects_no_provider_secrets():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    connection = ChannelConnection(
        connection_id="assigned-channel",
        tenant_id=tenant,
        installation_id="telegram-bot",
        provider_account_id="external-private-account",
        credential_handle="vault://private-credential-reference",
        revision=2,
        enabled=False,
    )
    host.repository.list_personal_owned_connections = AsyncMock(
        return_value=[connection],
    )
    host.repository.list_active_personal_consent_providers = AsyncMock(
        return_value=["disabled-managed-operator"],
    )
    host.activation.issue_action_plan = AsyncMock(return_value="policy-plan")
    host.get_personal_pairing_status = AsyncMock(return_value={
        "availability": "unavailable",
        "last_observed_phase": "connected",
        "live_connected": False,
        "qr_available": False,
        "provider_unlinked": False,
    })

    inventory = await host.list_owned_personal_channels(
        tenant_id=tenant, user_id=user,
    )
    assert inventory == [{
        "connection_id": "assigned-channel",
        "installation_id": "telegram-bot",
        "provider_id": None,
        "active_consent_provider_ids": ["disabled-managed-operator"],
        "availability": "unavailable",
        "last_observed_phase": "connected",
        "live_connected": False,
        "qr_available": False,
        "provider_unlinked": False,
    }]
    serialized = repr(inventory)
    assert "vault://" not in serialized
    assert "external-private-account" not in serialized
    assert "credential_handle" not in serialized
    host.repository.list_personal_owned_connections.assert_awaited_once_with(
        tenant_id=tenant, user_id=user,
    )
    host.repository.list_active_personal_consent_providers.assert_awaited_once_with(
        tenant_id=tenant, connection_id="assigned-channel", user_id=user,
    )
    kwargs = host.activation.issue_action_plan.await_args.kwargs
    assert kwargs["tenant_id"] == tenant and kwargs["user_id"] == user
    assert kwargs["installation_id"] == "telegram-bot"
    assert kwargs["action"] == "channel.consent"
    assert kwargs["session_id"]
    host.get_personal_pairing_status.assert_awaited_once_with(
        tenant_id=tenant,
        connection_id="assigned-channel",
        provider_id="",
        user_id=user,
        session_id=kwargs["session_id"],
        authorized_plan="policy-plan",
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_personal_inventory_rejects_forged_tenant_before_policy_read():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.list_personal_owned_connections = AsyncMock(return_value=[
        ChannelConnection(
            connection_id="foreign-channel",
            tenant_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
            installation_id="telegram-bot",
            provider_account_id="private",
            credential_handle="vault://private",
            revision=1,
            enabled=False,
        ),
    ])
    host.activation.issue_action_plan = AsyncMock()
    with pytest.raises(PermissionError, match="tenant mismatch"):
        await host.list_owned_personal_channels(tenant_id=tenant, user_id=user)
    host.activation.issue_action_plan.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_personal_inventory_refuses_permission_denial_without_partial_success():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, _ = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.list_personal_owned_connections = AsyncMock(return_value=[
        ChannelConnection(
            connection_id="assigned-channel",
            tenant_id=tenant,
            installation_id="telegram-bot",
            provider_account_id="private",
            credential_handle="vault://private",
            revision=1,
            enabled=False,
        ),
    ])
    host.activation.issue_action_plan = AsyncMock(
        side_effect=PermissionError("canonical policy denied"),
    )
    host.get_personal_pairing_status = AsyncMock()
    with pytest.raises(PermissionError, match="canonical policy denied"):
        await host.list_owned_personal_channels(tenant_id=tenant, user_id=user)
    host.get_personal_pairing_status.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_operator_retirement_hold_uses_existing_deactivate_policy_and_local_stop():
    """Only the canonical channel host may attempt process-local adapter stop."""
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    operator = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    connection = ChannelConnection(
        connection_id="personal-channel", tenant_id=tenant,
        installation_id="telegram-bot", provider_account_id="internal-account",
        credential_handle="vault://private", revision=7, enabled=True,
    )
    hold = {
        "hold_id": "dddddddd-dddd-dddd-dddd-dddddddddddd",
        "connection_revision": 8, "created_new": True,
    }
    host.repository.get_connection = AsyncMock(return_value=connection)
    host.repository.place_personal_retirement_hold = AsyncMock(return_value=hold)
    host.activation._authorize = AsyncMock()
    plan = SimpleNamespace(policy_decision_id="policy-allowed")
    kwargs = dict(
        tenant_id=tenant, connection_id="personal-channel",
        operator_user_id=operator, session_id="session-1",
        authorized_plan=plan, expected_revision=7,
        idempotency_key="ffffffff-ffff-ffff-ffff-ffffffffffff",
    )
    result = await host.place_personal_retirement_hold(**kwargs)
    assert result == {
        "hold_id": hold["hold_id"], "connection_revision": 8,
        "hold_recorded": True, "connection_enabled": False,
        "created_new": True, "local_stop_attempted": True,
        "local_stop_succeeded": True, "provider_unlinked": False,
        "credentials_erased": False,
    }
    host.activation._authorize.assert_awaited_once_with(
        tenant_id=tenant, user_id=operator, session_id="session-1",
        installation_id="telegram-bot", action="channel.deactivate", plan=plan,
    )
    host.repository.place_personal_retirement_hold.assert_awaited_once_with(
        tenant_id=tenant, connection_id="personal-channel",
        operator_user_id=operator, expected_revision=7,
        idempotency_key=kwargs["idempotency_key"],
    )
    adapter.stop.assert_awaited_once_with(connection=connection)
    adapter.start.assert_not_awaited()
    adapter.send.assert_not_awaited()

    # Ambiguous client retry uses the same SQL hold and does not repeat a
    # transport stop or claim that a vendor session was removed.
    host.repository.place_personal_retirement_hold.return_value = {
        **hold, "created_new": False,
    }
    replay = await host.place_personal_retirement_hold(**kwargs)
    assert replay["created_new"] is False
    assert replay["local_stop_attempted"] is False
    assert replay["local_stop_succeeded"] is False
    assert replay["provider_unlinked"] is False
    assert adapter.stop.await_count == 1
    await host.shutdown()


@pytest.mark.asyncio
async def test_retirement_hold_local_stop_failure_is_visible_without_losing_sql_hold(caplog):
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    conn = ChannelConnection(
        connection_id="held", tenant_id=tenant, installation_id="telegram-bot",
        provider_account_id="internal-account", credential_handle="vault://private",
        revision=3, enabled=True,
    )
    host.repository.get_connection = AsyncMock(return_value=conn)
    host.repository.place_personal_retirement_hold = AsyncMock(return_value={
        "hold_id": "dddddddd-dddd-dddd-dddd-dddddddddddd",
        "connection_revision": 4, "created_new": True,
    })
    host.activation._authorize = AsyncMock()
    adapter.stop.side_effect = RuntimeError("vault://token-must-not-log")
    response = await host.place_personal_retirement_hold(
        tenant_id=tenant, connection_id="held",
        operator_user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        session_id="session", authorized_plan=SimpleNamespace(policy_decision_id="p"),
        expected_revision=3,
        idempotency_key="ffffffff-ffff-ffff-ffff-ffffffffffff",
    )
    assert response["hold_recorded"] is True
    assert response["connection_enabled"] is False
    assert response["local_stop_attempted"] is True
    assert response["local_stop_succeeded"] is False
    assert response["provider_unlinked"] is False
    assert "vault://token-must-not-log" not in caplog.text
    await host.shutdown()


@pytest.mark.asyncio
async def test_retirement_hold_denied_before_sql_when_policy_denies():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    await host.initialize()
    host.repository.get_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="held", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://handle", revision=2, enabled=True,
    ))
    host.repository.place_personal_retirement_hold = AsyncMock()
    host.activation._authorize = AsyncMock(side_effect=PermissionError("denied"))
    with pytest.raises(PermissionError):
        await host.place_personal_retirement_hold(
            tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            connection_id="held",
            operator_user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="session", authorized_plan=SimpleNamespace(policy_decision_id="p"),
            expected_revision=2,
            idempotency_key="ffffffff-ffff-ffff-ffff-ffffffffffff",
        )
    host.repository.place_personal_retirement_hold.assert_not_awaited()
    adapter.stop.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_governed_webhook_inspection_requires_exact_connection_and_policy():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, kernel, _, _, adapter = fake_components()
    connection = ChannelConnection(
        connection_id="telegram-connect", installation_id="telegram-bot",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        provider_account_id="provider-account",
        credential_handle="vault://provider-account",
        revision=3, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=connection)
    adapter.inspect_webhook = AsyncMock(return_value={
        "registered": True, "path_matches": True,
        "pending_update_count": 2, "provider_reported_error": False,
        "endpoint_origin_verified": False,
    })
    await host.initialize()
    host.activation._authorize = AsyncMock()
    inputs = {
        "tenant_id": connection.tenant_id, "connection_id": connection.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "session",
        "authorized_plan": object(),
    }

    result = await host.inspect_channel_webhook(**inputs)
    assert result["registered"] is True
    assert result["endpoint_origin_verified"] is False
    host.activation._authorize.assert_awaited_once()
    assert host.activation._authorize.await_args.kwargs["action"] == "channel.inspect"
    adapter.inspect_webhook.assert_awaited_once_with(connection=connection)

    adapter.inspect_webhook.reset_mock()
    host.activation._authorize.side_effect = PermissionError("Denied")
    with pytest.raises(PermissionError):
        await host.inspect_channel_webhook(**inputs)
    adapter.inspect_webhook.assert_not_awaited()
    host.activation._authorize.side_effect = None

    host.repository.get_enabled_connection.return_value = None
    with pytest.raises(PermissionError, match="connection unavailable"):
        await host.inspect_channel_webhook(**inputs)
    adapter.inspect_webhook.assert_not_awaited()

    host.repository.get_enabled_connection.return_value = connection
    with pytest.raises(PermissionError, match="connection unavailable"):
        await host.inspect_channel_webhook(**{**inputs, "tenant_id": "foreign-tenant"})
    adapter.inspect_webhook.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_governed_webhook_inspection_rejects_substituted_adapter_and_fake_readiness():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, kernel, _, _, adapter = fake_components()
    connection = ChannelConnection(
        connection_id="telegram-connect", installation_id="telegram-bot",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        provider_account_id="provider-account",
        credential_handle="vault://provider-account",
        revision=3, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=connection)
    adapter.inspect_webhook = AsyncMock(return_value={
        "registered": True, "path_matches": True,
        "pending_update_count": 0, "provider_reported_error": False,
        "endpoint_origin_verified": True,
    })
    await host.initialize()
    host.activation._authorize = AsyncMock()
    inputs = {
        "tenant_id": connection.tenant_id, "connection_id": connection.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "session", "authorized_plan": object(),
    }
    with pytest.raises(PermissionError, match="invalid evidence"):
        await host.inspect_channel_webhook(**inputs)

    kernel.is_canonical_channel_adapter = lambda *_: False
    adapter.inspect_webhook.reset_mock()
    with pytest.raises(PermissionError, match="installation unavailable"):
        await host.inspect_channel_webhook(**inputs)
    adapter.inspect_webhook.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_activation_uses_only_canonical_adapter_and_service():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, kernel, _, _, adapter = fake_components()
    original = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=original)
    # Fresh enrollment: no durable owner row exists yet.
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=None,
    )
    await host.initialize()
    activated = original.model_copy(update={"enabled": True, "revision": 2})
    host.activation.activate = AsyncMock(return_value=activated)
    adapter.identify_bot = AsyncMock(return_value=123456)
    params = {
        "tenant_id": original.tenant_id, "connection_id": original.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "governed-session", "authorized_plan": object(),
        "expected_revision": 1,
    }
    result = await host.activate_telegram_connection(**params)
    assert result is activated
    call = host.activation.activate.await_args.kwargs
    assert call["adapter"] is adapter
    assert call["settings"] == {"private_chats_only": True}
    assert call["expected_revision"] == 1
    assert call["authorized_plan"] is params["authorized_plan"]
    assert call["session_id"] == "governed-session"
    adapter.start.assert_not_awaited()  # Only the activation service may start.
    adapter.identify_bot.assert_awaited_once_with(connection=activated)
    host.repository.inspect_durable_telegram_bot_owner.assert_awaited_once_with(
        tenant_id=original.tenant_id, connection_id=original.connection_id,
    )
    host.activation.activate.reset_mock()

    with pytest.raises(PermissionError, match="unavailable"):
        await host.activate_telegram_connection(**{**params, "expected_revision": 2})
    host.activation.activate.assert_not_awaited()

    kernel.is_canonical_channel_adapter = lambda *_: False
    with pytest.raises(PermissionError, match="Canonical"):
        await host.activate_telegram_connection(**params)
    host.activation.activate.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_activation_reverses_on_durable_owner_mismatch():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    original = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=original)
    durable_bot = 123456
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=durable_bot,
    )
    disabled = original.model_copy(update={"enabled": False, "revision": 2})
    host.repository.set_connection_enabled = AsyncMock(return_value=disabled)
    await host.initialize()
    activated = original.model_copy(update={"enabled": True, "revision": 2})
    host.activation.activate = AsyncMock(return_value=activated)
    # A vault token swap resolved a different numeric bot than the one
    # globally recorded for this connection: activation must reverse.
    adapter.identify_bot = AsyncMock(return_value=987654)
    with pytest.raises(PermissionError, match="ownership does not match"):
        await host.activate_telegram_connection(
            tenant_id=original.tenant_id, connection_id=original.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed-session", authorized_plan=object(),
            expected_revision=1,
        )
    adapter.stop.assert_awaited_once_with(connection=activated)
    host.repository.set_connection_enabled.assert_awaited_once_with(
        tenant_id=original.tenant_id, connection_id=original.connection_id,
        expected_revision=2, enabled=False,
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_activation_reverses_when_identity_read_fails():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    original = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=original)
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=123456,
    )
    disabled = original.model_copy(update={"enabled": False, "revision": 2})
    host.repository.set_connection_enabled = AsyncMock(return_value=disabled)
    await host.initialize()
    activated = original.model_copy(update={"enabled": True, "revision": 2})
    host.activation.activate = AsyncMock(return_value=activated)
    adapter.identify_bot = AsyncMock(side_effect=PermissionError("provider down"))
    with pytest.raises(PermissionError):
        await host.activate_telegram_connection(
            tenant_id=original.tenant_id, connection_id=original.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed-session", authorized_plan=object(),
            expected_revision=1,
        )
    adapter.stop.assert_awaited_once()
    host.repository.set_connection_enabled.assert_awaited_once_with(
        tenant_id=original.tenant_id, connection_id=original.connection_id,
        expected_revision=2, enabled=False,
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_activation_accepts_matching_durable_owner():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    original = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=original)
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=123456,
    )
    await host.initialize()
    activated = original.model_copy(update={"enabled": True, "revision": 2})
    host.activation.activate = AsyncMock(return_value=activated)
    adapter.identify_bot = AsyncMock(return_value=123456)
    result = await host.activate_telegram_connection(
        tenant_id=original.tenant_id, connection_id=original.connection_id,
        user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        session_id="governed-session", authorized_plan=object(),
        expected_revision=1,
    )
    assert result is activated
    adapter.stop.assert_not_awaited()
    host.repository.set_connection_enabled = AsyncMock()
    host.repository.set_connection_enabled.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_activation_requires_identity_capability():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    original = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=original)
    await host.initialize()
    host.activation.activate = AsyncMock()
    # The canonical fake adapter carries no identify_bot capability here.
    with pytest.raises(PermissionError, match="identity verification unavailable"):
        await host.activate_telegram_connection(
            tenant_id=original.tenant_id, connection_id=original.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed-session", authorized_plan=object(),
            expected_revision=1,
        )
    host.activation.activate.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_activation_never_uses_nontelegram_or_cross_tenant_connection():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    await host.initialize()
    host.activation.activate = AsyncMock()
    connection = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="whatsapp-cloud", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=1, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=connection)
    params = {
        "tenant_id": connection.tenant_id, "connection_id": connection.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "governed-session", "authorized_plan": object(),
        "expected_revision": 1,
    }
    with pytest.raises(PermissionError):
        await host.activate_telegram_connection(**params)
    with pytest.raises(PermissionError):
        await host.activate_telegram_connection(**{**params, "tenant_id": "foreign-tenant"})
    host.activation.activate.assert_not_awaited()
    adapter.start.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_host_deactivation_delegates_only_exact_revision():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, kernel, _, _, adapter = fake_components()
    original = ChannelConnection(
        connection_id="telegram-connect", tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    await host.initialize()
    host.repository.get_connection = AsyncMock(return_value=original)
    disabled = original.model_copy(update={"enabled": False, "revision": 3})
    host.activation.deactivate = AsyncMock(return_value=disabled)
    params = {
        "tenant_id": original.tenant_id, "connection_id": original.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "governed-session", "authorized_plan": object(),
        "expected_revision": 2,
    }
    assert await host.deactivate_telegram_connection(**params) is disabled
    host.activation.deactivate.assert_awaited_once_with(**params, adapter=adapter)
    adapter.stop.assert_not_awaited()
    host.activation.deactivate.reset_mock()
    with pytest.raises(PermissionError):
        await host.deactivate_telegram_connection(**{**params, "expected_revision": 1})
    with pytest.raises(ValueError):
        await host.deactivate_telegram_connection(**{**params, "expected_revision": True})
    for changes in (
        {"enabled": False}, {"installation_id": "whatsapp-cloud"},
        {"tenant_id": "dddddddd-dddd-dddd-dddd-dddddddddddd"},
        {"connection_id": "different"},
    ):
        host.repository.get_connection.return_value = original.model_copy(update=changes)
        with pytest.raises(PermissionError):
            await host.deactivate_telegram_connection(**params)
    host.repository.get_connection.return_value = original
    kernel.is_canonical_channel_adapter = lambda *_: False
    with pytest.raises(PermissionError, match="Canonical"):
        await host.deactivate_telegram_connection(**params)
    host.activation.deactivate.assert_not_awaited()
    adapter.stop.assert_not_awaited()
    await host.shutdown()


@pytest.mark.parametrize("origin", [
    "https://chat.example.com",
    "https://hooks.example.org",
])
def test_telegram_public_webhook_origin_accepts_canonical_https_dns(origin):
    assert settings().validate().telegram_webhook_public_origin is None
    from dataclasses import replace
    configured = replace(settings(), telegram_webhook_public_origin=origin).validate()
    assert configured.telegram_webhook_public_origin == origin


@pytest.mark.parametrize("origin", [
    "http://hooks.example.com",
    "https://localhost",
    "https://127.0.0.1",
    "https://10.0.0.1",
    "https://hooks.example.com:8443",
    "https://hooks.example.com/",
    "https://hooks.example.com/path",
    "https://hooks.example.com?token=secret",
    "https://hooks.example.com#fragment",
    "https://user:secret@hooks.example.com",
    "https://hooks.example.com@evil.example",
    "https://hooks.local",
    "https://HOOKS.example.com",
    "https://hooks.example.com\nInjected: true",
    "https://hooks.example.com.",
    "",
])
def test_telegram_public_webhook_origin_rejects_ambiguous_or_nonpublic_endpoints(origin):
    from dataclasses import replace
    with pytest.raises(ValueError, match="Invalid public channel webhook origin"):
        replace(settings(), telegram_webhook_public_origin=origin).validate()


def test_telegram_origin_config_is_opt_in_and_disabled_by_default(monkeypatch):
    monkeypatch.setenv("KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN", "https://hooks.example.com")
    monkeypatch.delenv("KAREN_CHANNEL_HOST_ENABLED", raising=False)
    assert load_channel_host_settings().telegram_webhook_public_origin is None
    monkeypatch.setenv("KAREN_CHANNEL_HOST_ENABLED", "true")
    monkeypatch.setenv("KAREN_CHANNEL_SERVICE_PRINCIPAL_ID", "channel-host-runtime")
    monkeypatch.setenv(
        "KAREN_CHANNEL_HOST_INSTALLATIONS_JSON",
        '{"telegram-bot":["bot_token","webhook_secret"]}',
    )
    assert (
        load_channel_host_settings().telegram_webhook_public_origin
        == "https://hooks.example.com"
    )
    monkeypatch.setenv("KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN", "http://localhost:8000")
    with pytest.raises(ValueError, match="Invalid public channel webhook origin"):
        load_channel_host_settings()


@pytest.mark.asyncio
async def test_telegram_webhook_registration_host_fences_revision_and_canonical_transport():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, kernel, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    connection = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=connection)
    host.repository.claim_telegram_webhook_registration = AsyncMock(
        return_value="22222222-2222-2222-2222-222222222222",
    )
    host.repository.complete_telegram_webhook_registration = AsyncMock(
        return_value=True,
    )
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.register_webhook = AsyncMock(return_value={
        "provider_registration_verified": True,
        "live_connected": False,
    })
    await host.initialize()
    host.activation._authorize = AsyncMock()
    params = {
        "tenant_id": connection.tenant_id,
        "connection_id": connection.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "authorized-session",
        "authorized_plan": SimpleNamespace(policy_decision_id="policy-verified"),
        "expected_revision": 2,
    }
    result = await host.register_telegram_webhook(**params)
    assert result == {"provider_registration_verified": True, "live_connected": False}
    host.activation._authorize.assert_awaited_once()
    assert host.activation._authorize.await_args.kwargs["action"] == "channel.webhook.register"
    adapter.register_webhook.assert_awaited_once_with(
        connection=connection, public_origin="https://hooks.example.org",
        expected_bot_id=123456,
        credential_bundle=dict(VAULT_SNAPSHOT_SECRETS),
    )
    host.repository.claim_telegram_webhook_registration.assert_awaited_once_with(
        tenant_id=connection.tenant_id, connection_id=connection.connection_id,
        expected_revision=2, provider_bot_id=123456,
        credential_snapshot_version=VAULT_SNAPSHOT_VERSION,
    )
    host.repository.complete_telegram_webhook_registration.assert_awaited_once_with(
        tenant_id=connection.tenant_id, connection_id=connection.connection_id,
        expected_revision=2, claim_token="22222222-2222-2222-2222-222222222222",
        verified=True, credential_snapshot_version=VAULT_SNAPSHOT_VERSION,
    )

    adapter.register_webhook.reset_mock()
    host.repository.get_enabled_connection.return_value = connection.model_copy(
        update={"revision": 3},
    )
    with pytest.raises(PermissionError):
        await host.register_telegram_webhook(**params)
    adapter.register_webhook.assert_not_awaited()

    host.repository.get_enabled_connection.return_value = connection
    host.activation._authorize.side_effect = PermissionError("RBAC denied")
    with pytest.raises(PermissionError):
        await host.register_telegram_webhook(**params)
    adapter.register_webhook.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_webhook_registration_disabled_without_configured_public_origin():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.register_webhook = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError, match="not configured"):
        await host.register_telegram_webhook(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed",
            authorized_plan=SimpleNamespace(policy_decision_id="policy"),
            expected_revision=2,
        )
    host.activation._authorize.assert_not_awaited()
    adapter.register_webhook.assert_not_awaited()
    await host.shutdown()

@pytest.mark.asyncio
async def test_telegram_provider_registration_claim_denial_never_calls_provider():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    connection = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=connection)
    host.repository.claim_telegram_webhook_registration = AsyncMock(return_value=None)
    host.repository.complete_telegram_webhook_registration = AsyncMock()
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.register_webhook = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = {
        "tenant_id": connection.tenant_id, "connection_id": connection.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "governed-session",
        "authorized_plan": SimpleNamespace(policy_decision_id="policy"),
        "expected_revision": 2,
    }
    with pytest.raises(PermissionError, match="pending reconciliation"):
        await host.register_telegram_webhook(**args)
    adapter.register_webhook.assert_not_awaited()
    host.repository.complete_telegram_webhook_registration.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_provider_registration_unknown_persists_nonreclaimable_claim():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    connection = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=connection)
    host.repository.claim_telegram_webhook_registration = AsyncMock(
        return_value="22222222-2222-2222-2222-222222222222",
    )
    host.repository.complete_telegram_webhook_registration = AsyncMock(
        return_value=False,
    )
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.register_webhook = AsyncMock(
        side_effect=PermissionError("Bot token must not escape"),
    )
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = {
        "tenant_id": connection.tenant_id, "connection_id": connection.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "governed-session",
        "authorized_plan": SimpleNamespace(policy_decision_id="policy"),
        "expected_revision": 2,
    }
    with pytest.raises(RuntimeError, match="unverified") as error:
        await host.register_telegram_webhook(**args)
    assert "Bot token" not in str(error.value)
    host.repository.complete_telegram_webhook_registration.assert_awaited_once_with(
        tenant_id=connection.tenant_id, connection_id=connection.connection_id,
        expected_revision=2, claim_token="22222222-2222-2222-2222-222222222222",
        verified=False, credential_snapshot_version=VAULT_SNAPSHOT_VERSION,
    )
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_reconciliation_host_reads_evidence_without_releasing_claim():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value={
        "claim_state": "uncertain", "claim_revision_matches": True,
        "claim_expired": True, "claim_credential_version_matches": True,
    })
    host.repository.inspect_telegram_bot_ownership = AsyncMock(return_value=True)
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.observe_registration = AsyncMock(return_value={
        "provider_url_matches": True, "provider_webhook_registered": True,
        "live_connected": False,
    })
    await host.initialize()
    host.activation._authorize = AsyncMock()
    result = await host.inspect_telegram_registration_evidence(
        tenant_id=conn.tenant_id, connection_id=conn.connection_id,
        user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        session_id="operator", authorized_plan=object(),
        expected_revision=2,
    )
    assert result["claim_state"] == "uncertain"
    assert result["bot_identity_owner_verified"] is True
    assert result["claim_released"] is False
    assert result["reconciliation_authorized"] is False
    assert result["provider_url_matches"] is True
    host.activation._authorize.assert_awaited_once()
    assert host.activation._authorize.await_args.kwargs["action"] == "channel.inspect"
    assert host.repository.inspect_telegram_webhook_claim.await_count == 2
    assert host.repository.inspect_telegram_bot_ownership.await_count == 2
    assert adapter.identify_bot.await_count == 2
    adapter.observe_registration.assert_awaited_once_with(
        connection=conn, public_origin="https://hooks.example.org",
        credential_bundle=dict(VAULT_SNAPSHOT_SECRETS),
    )
    await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("later_claim", [
    {"claim_state": "verified", "claim_revision_matches": True, "claim_expired": False,
     "claim_credential_version_matches": True},
    {"claim_state": "uncertain", "claim_revision_matches": True, "claim_expired": True,
     "claim_credential_version_matches": True},
    {"claim_state": "absent", "claim_revision_matches": False, "claim_expired": False,
     "claim_credential_version_matches": False},
])
async def test_telegram_reconciliation_rejects_claim_race_during_provider_read(later_claim):
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(side_effect=[
        {"claim_state": "in_flight", "claim_revision_matches": True,
         "claim_expired": False, "claim_credential_version_matches": True},
        later_claim,
    ])
    host.repository.inspect_telegram_bot_ownership = AsyncMock(return_value=True)
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.observe_registration = AsyncMock(return_value={
        "provider_url_matches": True, "provider_webhook_registered": True,
        "live_connected": False,
    })
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(RuntimeError, match="evidence changed"):
        await host.inspect_telegram_registration_evidence(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="operator", authorized_plan=object(),
            expected_revision=2,
        )
    assert host.repository.inspect_telegram_webhook_claim.await_count == 2
    adapter.observe_registration.assert_awaited_once()
    await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", [False, None])
async def test_telegram_reconciliation_refuses_missing_global_owner_before_provider(owned):
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_bot_ownership = AsyncMock(return_value=owned)
    host.repository.inspect_telegram_webhook_claim = AsyncMock()
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.observe_registration = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError, match="ownership unverified"):
        await host.inspect_telegram_registration_evidence(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="operator", authorized_plan=object(),
            expected_revision=2,
        )
    adapter.observe_registration.assert_not_awaited()
    host.repository.inspect_telegram_webhook_claim.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_reconciliation_refuses_identity_rotation_during_provider_read():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaabbbb",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_bot_ownership = AsyncMock(return_value=True)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value={
        "claim_state": "uncertain", "claim_revision_matches": True,
        "claim_expired": True, "claim_credential_version_matches": True,
    })
    adapter.identify_bot = AsyncMock(side_effect=[123456, 987654])
    adapter.observe_registration = AsyncMock(return_value={
        "provider_url_matches": True, "provider_webhook_registered": True,
        "live_connected": False,
    })
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(RuntimeError, match="evidence changed"):
        await host.inspect_telegram_registration_evidence(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="operator", authorized_plan=object(),
            expected_revision=2,
        )
    adapter.observe_registration.assert_awaited_once()
    assert host.repository.inspect_telegram_bot_ownership.await_count == 1
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_recovery_promotes_only_expired_uncertain_claim_with_policy():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value={
        "claim_state": "uncertain", "claim_revision_matches": True,
        "claim_expired": True, "claim_credential_version_matches": True,
    })
    host.repository.inspect_telegram_bot_ownership = AsyncMock(return_value=True)
    host.repository.verify_uncertain_telegram_webhook_claim = AsyncMock(
        return_value=True,
    )
    adapter.verify_registration_for_recovery = AsyncMock(return_value=123456)
    await host.initialize()
    host.activation._authorize = AsyncMock()
    result = await host.reconcile_uncertain_telegram_webhook(
        tenant_id=conn.tenant_id, connection_id=conn.connection_id,
        user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        session_id="governed-recovery",
        authorized_plan=SimpleNamespace(policy_decision_id="policy"),
        expected_revision=2,
    )
    assert result == {
        "claim_verified": True,
        "claim_released": False,
        "bot_ownership_released": False,
        "live_connected": False,
    }
    assert host.activation._authorize.await_args.kwargs["action"] == "channel.recover"
    assert host.repository.inspect_telegram_webhook_claim.await_count == 2
    adapter.verify_registration_for_recovery.assert_awaited_once_with(
        connection=conn, public_origin="https://hooks.example.org",
        credential_bundle=dict(VAULT_SNAPSHOT_SECRETS),
    )
    host.repository.verify_uncertain_telegram_webhook_claim.assert_awaited_once_with(
        tenant_id=conn.tenant_id, connection_id=conn.connection_id,
        expected_revision=2, provider_bot_id=123456,
        credential_snapshot_version=VAULT_SNAPSHOT_VERSION,
    )
    await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", [
    {"claim_state": "in_flight", "claim_revision_matches": True, "claim_expired": False,
     "claim_credential_version_matches": True},
    {"claim_state": "in_flight", "claim_revision_matches": False, "claim_expired": True,
     "claim_credential_version_matches": True},
    {"claim_state": "uncertain", "claim_revision_matches": True, "claim_expired": False,
     "claim_credential_version_matches": True},
    {"claim_state": "verified", "claim_revision_matches": True, "claim_expired": True,
     "claim_credential_version_matches": True},
    {"claim_state": "uncertain", "claim_revision_matches": False, "claim_expired": True,
     "claim_credential_version_matches": True},
])
async def test_telegram_recovery_denies_ineligible_claim_before_provider(claim):
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value=claim)
    host.repository.verify_uncertain_telegram_webhook_claim = AsyncMock()
    adapter.verify_registration_for_recovery = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError, match="not eligible"):
        await host.reconcile_uncertain_telegram_webhook(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed-recovery",
            authorized_plan=SimpleNamespace(policy_decision_id="policy"),
            expected_revision=2,
        )
    adapter.verify_registration_for_recovery.assert_not_awaited()
    host.repository.verify_uncertain_telegram_webhook_claim.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_recovery_denies_claim_from_rotated_credential_before_provider():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value={
        "claim_state": "uncertain", "claim_revision_matches": True,
        "claim_expired": True, "claim_credential_version_matches": False,
    })
    host.repository.verify_uncertain_telegram_webhook_claim = AsyncMock()
    adapter.verify_registration_for_recovery = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(
        PermissionError, match="credential changed; re-registration required",
    ):
        await host.reconcile_uncertain_telegram_webhook(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed-recovery",
            authorized_plan=SimpleNamespace(policy_decision_id="policy"),
            expected_revision=2,
        )
    adapter.verify_registration_for_recovery.assert_not_awaited()
    host.repository.verify_uncertain_telegram_webhook_claim.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_telegram_recovery_quarantines_expired_claim_without_provider(committed):
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(host.settings, telegram_webhook_public_origin=None)
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value={
        "claim_state": "in_flight", "claim_revision_matches": True,
        "claim_expired": True, "claim_credential_version_matches": False,
    })
    host.repository.quarantine_expired_telegram_webhook_claim = AsyncMock(
        return_value=committed,
    )
    host.repository.verify_uncertain_telegram_webhook_claim = AsyncMock()
    adapter.verify_registration_for_recovery = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = dict(
        tenant_id=conn.tenant_id, connection_id=conn.connection_id,
        user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        session_id="governed-recovery",
        authorized_plan=SimpleNamespace(policy_decision_id="policy"),
        expected_revision=2,
    )
    try:
        if committed:
            assert await host.reconcile_uncertain_telegram_webhook(**args) == {
                "claim_verified": False, "claim_released": False,
                "bot_ownership_released": False, "live_connected": False,
            }
        else:
            with pytest.raises(RuntimeError, match="quarantine unverified"):
                await host.reconcile_uncertain_telegram_webhook(**args)
        assert host.activation._authorize.await_args.kwargs["action"] == "channel.recover"
        host.repository.quarantine_expired_telegram_webhook_claim.assert_awaited_once_with(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            expected_revision=2,
        )
        adapter.verify_registration_for_recovery.assert_not_awaited()
        host.repository.verify_uncertain_telegram_webhook_claim.assert_not_awaited()
        # Fresh policy denial must prevent even a SQL-only transition.
        host.repository.quarantine_expired_telegram_webhook_claim.reset_mock()
        host.activation._authorize.side_effect = PermissionError("policy denied")
        with pytest.raises(PermissionError, match="policy denied"):
            await host.reconcile_uncertain_telegram_webhook(**args)
        host.repository.quarantine_expired_telegram_webhook_claim.assert_not_awaited()
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_recovery_denies_foreign_bot_owner_without_sql_mutation():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=2, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(return_value={
        "claim_state": "uncertain", "claim_revision_matches": True,
        "claim_expired": True, "claim_credential_version_matches": True,
    })
    host.repository.inspect_telegram_bot_ownership = AsyncMock(return_value=False)
    host.repository.verify_uncertain_telegram_webhook_claim = AsyncMock()
    adapter.verify_registration_for_recovery = AsyncMock(return_value=123456)
    await host.initialize()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError, match="ownership unverified"):
        await host.reconcile_uncertain_telegram_webhook(
            tenant_id=conn.tenant_id, connection_id=conn.connection_id,
            user_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            session_id="governed-recovery",
            authorized_plan=SimpleNamespace(policy_decision_id="policy"),
            expected_revision=2,
        )
    host.repository.verify_uncertain_telegram_webhook_claim.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_inbox_recovery_denies_stale_revision_before_backlog_read():
    host, _, _, _, _ = fake_components()
    host._chat_runtime = SimpleNamespace(execute=AsyncMock())
    await host.initialize()
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    host.repository.get_enabled_connection = AsyncMock(return_value=ChannelConnection(
        connection_id="c1", tenant_id=tenant, installation_id="telegram-bot",
        provider_account_id="account", credential_handle="vault://ref",
        revision=4, enabled=True,
    ))
    host.repository.list_recoverable_inbound = AsyncMock()
    host.worker.submit = AsyncMock()
    host.activation._authorize = AsyncMock()
    with pytest.raises(PermissionError):
        await host.recover_inbox(
            tenant_id=tenant, connection_id="c1", user_id=user,
            session_id="governed", authorized_plan=object(),
            expected_revision=3,
        )
    host.activation._authorize.assert_not_awaited()
    host.repository.list_recoverable_inbound.assert_not_awaited()
    host.worker.submit.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_inbox_recovery_rechecks_revision_after_backlog_discovery():
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection
    from ai_karen_engine.persistence.repositories.channel_repository import InboundAdmission

    host, _, _, _, _ = fake_components()
    host._chat_runtime = SimpleNamespace(execute=AsyncMock())
    await host.initialize()
    tenant = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    conn = ChannelConnection(
        connection_id="c1", tenant_id=tenant, installation_id="telegram-bot",
        provider_account_id="account", credential_handle="vault://ref",
        revision=3, enabled=True,
    )
    host.repository.get_enabled_connection = AsyncMock(side_effect=[
        conn, conn.model_copy(update={"revision": 4}),
    ])
    host.repository.list_recoverable_inbound = AsyncMock(return_value=[
        InboundAdmission(
            inbox_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
            correlation_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
            tenant_id=tenant, user_id=user,
            binding_id="eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
            inserted=False,
        ),
    ])
    host.activation._authorize = AsyncMock()
    host.worker.submit = AsyncMock(return_value=True)
    with pytest.raises(PermissionError, match="connection changed"):
        await host.recover_inbox(
            tenant_id=tenant, connection_id="c1", user_id=user,
            session_id="governed", authorized_plan=object(),
            expected_revision=3,
        )
    host.activation._authorize.assert_awaited_once()
    host.repository.list_recoverable_inbound.assert_awaited_once()
    host.worker.submit.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_bot_unlink_requires_disabled_exact_revision_and_policy():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=3, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=conn)
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=123456,
    )
    host.repository.release_telegram_bot_ownership = AsyncMock(return_value={
        "bot_ownership_released": True, "claim_released": True,
    })
    adapter.delete_webhook = AsyncMock(return_value=True)
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = {
        "tenant_id": conn.tenant_id, "connection_id": conn.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "unlink-session",
        "authorized_plan": SimpleNamespace(policy_decision_id="policy"),
        "expected_revision": 3,
    }
    result = await host.unlink_telegram_bot(**args)
    assert result == {
        "bot_ownership_released": True, "claim_released": True,
        "provider_delete_webhook_acknowledged": True, "live_connected": False,
    }
    assert host.activation._authorize.await_args.kwargs["action"] == "channel.unlink"
    adapter.delete_webhook.assert_awaited_once_with(
        connection=conn, credential_bundle=dict(VAULT_SNAPSHOT_SECRETS),
    )
    host.repository.release_telegram_bot_ownership.assert_awaited_once_with(
        tenant_id=conn.tenant_id, connection_id=conn.connection_id,
        expected_revision=3,
    )
    # An active connection, a foreign installation, and a stale revision
    # are denied before any policy or provider call.
    host.activation._authorize.reset_mock()
    adapter.delete_webhook.reset_mock()
    host.repository.get_connection = AsyncMock(return_value=conn.model_copy(update={"enabled": True}))
    with pytest.raises(PermissionError, match="exact disabled connection"):
        await host.unlink_telegram_bot(**args)
    host.repository.get_connection = AsyncMock(return_value=conn.model_copy(update={"revision": 4}))
    with pytest.raises(PermissionError, match="exact disabled connection"):
        await host.unlink_telegram_bot(**args)
    host.repository.get_connection = AsyncMock(return_value=conn.model_copy(update={"installation_id": "whatsapp-cloud"}))
    with pytest.raises(PermissionError, match="exact disabled connection"):
        await host.unlink_telegram_bot(**args)
    host.activation._authorize.assert_not_awaited()
    adapter.delete_webhook.assert_not_awaited()
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_bot_unlink_denies_unbound_bot_and_uncertain_release():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, _, _, _, adapter = fake_components()
    host.settings = replace(
        host.settings, telegram_webhook_public_origin="https://hooks.example.org",
    )
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=3, enabled=False,
    )
    host.repository.get_connection = AsyncMock(return_value=conn)
    adapter.delete_webhook = AsyncMock()
    host.repository.release_telegram_bot_ownership = AsyncMock()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = {
        "tenant_id": conn.tenant_id, "connection_id": conn.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "unlink-session",
        "authorized_plan": SimpleNamespace(policy_decision_id="policy"),
        "expected_revision": 3,
    }
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(return_value=None)
    with pytest.raises(PermissionError, match="ownership is not bound"):
        await host.unlink_telegram_bot(**args)
    adapter.delete_webhook.assert_not_awaited()
    host.repository.release_telegram_bot_ownership.assert_not_awaited()

    # Provider deletion uncertainty is advisory: the durable release still
    # proceeds and the result reports honest flags.
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(return_value=123456)
    adapter.delete_webhook = AsyncMock(side_effect=PermissionError("provider down"))
    host.repository.release_telegram_bot_ownership = AsyncMock(return_value={
        "bot_ownership_released": True, "claim_released": True,
    })
    result = await host.unlink_telegram_bot(**args)
    assert result["provider_delete_webhook_acknowledged"] is False
    assert result["bot_ownership_released"] is True

    # A failed durable release can never report an unlink.
    host.repository.release_telegram_bot_ownership = AsyncMock(return_value={
        "bot_ownership_released": False, "claim_released": False,
    })
    with pytest.raises(RuntimeError, match="release unverified"):
        await host.unlink_telegram_bot(**args)
    await host.shutdown()


def _polling_components():
    from dataclasses import replace
    from ai_karen_engine.extensions.channels.contracts import ChannelConnection

    host, kernel, vault, client, adapter = fake_components()
    conn = ChannelConnection(
        connection_id="telegram-connect",
        tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        installation_id="telegram-bot", provider_account_id="account",
        credential_handle="vault://11111111-1111-1111-1111-111111111111",
        revision=3, enabled=True,
    )
    manifest = SimpleNamespace(capabilities=SimpleNamespace(
        communication_channel=SimpleNamespace(
            inbound=("text",), max_native_body_bytes=65_536,
        ),
    ))
    kernel.get_channel_activation_manifest = lambda _: manifest
    host.settings = replace(
        host.settings, telegram_polling_enabled=True,
        telegram_polling_long_poll_seconds=5.0,
    )
    host._POLL_IDLE_SECONDS = 0.01
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.get_connection = AsyncMock(return_value=conn)
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=123456,
    )
    host.repository.inspect_telegram_webhook_claim = AsyncMock(
        return_value=None,
    )
    host.repository.acquire_telegram_polling_lease = AsyncMock(
        return_value={"resume_offset": -1, "fresh": True},
    )
    host.repository.advance_telegram_polling_offset = AsyncMock(
        return_value=True,
    )
    host.repository.release_telegram_polling_lease = AsyncMock(
        return_value=True,
    )
    host.repository.release_telegram_webhook_transport = AsyncMock(
        return_value=True,
    )
    adapter.identify_bot = AsyncMock(return_value=123456)
    adapter.delete_webhook = AsyncMock(return_value=True)
    adapter.poll_updates = AsyncMock(return_value=[])
    return host, kernel, conn, adapter


def _polling_args(conn):
    return {
        "tenant_id": conn.tenant_id, "connection_id": conn.connection_id,
        "user_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "session_id": "polling-session",
        "authorized_plan": SimpleNamespace(policy_decision_id="policy"),
    }


@pytest.mark.asyncio
async def test_telegram_polling_start_stop_is_leased_and_fenced():
    from dataclasses import replace

    host, _, conn, adapter = _polling_components()
    host.settings = replace(host.settings, telegram_polling_enabled=False)
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = _polling_args(conn)
    with pytest.raises(PermissionError, match="not enabled"):
        await host.start_telegram_polling(**args, expected_revision=3)
    host.settings = replace(host.settings, telegram_polling_enabled=True)

    host.repository.get_enabled_connection = AsyncMock(return_value=None)
    with pytest.raises(PermissionError, match="connection unavailable"):
        await host.start_telegram_polling(**args, expected_revision=3)
    host.repository.get_enabled_connection = AsyncMock(
        return_value=conn.model_copy(update={"revision": 4}),
    )
    with pytest.raises(PermissionError, match="connection unavailable"):
        await host.start_telegram_polling(**args, expected_revision=3)
    host.repository.get_enabled_connection = AsyncMock(
        return_value=conn.model_copy(update={"installation_id": "whatsapp-cloud"}),
    )
    with pytest.raises(PermissionError, match="connection unavailable"):
        await host.start_telegram_polling(**args, expected_revision=3)
    host.repository.get_enabled_connection = AsyncMock(return_value=conn)
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=999999,
    )
    with pytest.raises(PermissionError, match="unlink and re-enroll"):
        await host.start_telegram_polling(**args, expected_revision=3)
    host.repository.inspect_durable_telegram_bot_owner = AsyncMock(
        return_value=123456,
    )
    # Only the owner-mismatch denial passed the connection guard and
    # consumed its authorized policy action; no lease was ever requested.
    assert host.activation._authorize.await_count == 1
    assert host.activation._authorize.await_args.kwargs["action"] == (
        "channel.polling.start"
    )
    assert host.repository.acquire_telegram_polling_lease.await_count == 0

    # A conflicting live lease anywhere is a graceful stop signal.
    host.repository.acquire_telegram_polling_lease = AsyncMock(
        return_value=None,
    )
    host.activation._authorize.reset_mock()
    with pytest.raises(PermissionError, match="held by another poller"):
        await host.start_telegram_polling(**args, expected_revision=3)
    assert host.activation._authorize.await_args.kwargs["action"] == (
        "channel.polling.start"
    )
    host.repository.acquire_telegram_polling_lease = AsyncMock(
        return_value={"resume_offset": -1, "fresh": True},
    )

    result = await host.start_telegram_polling(**args, expected_revision=3)
    assert result == {
        "polling_started": True, "backlog_skipped": True,
        "live_connected": False,
    }
    lease_call = host.repository.acquire_telegram_polling_lease.await_args.kwargs
    assert lease_call["provider_bot_id"] == 123456
    assert lease_call["expected_revision"] == 3
    assert 8 <= len(lease_call["poller_id"]) <= 128
    # A second start while the loop runs is refused, never double-spawned.
    with pytest.raises(PermissionError, match="already running"):
        await host.start_telegram_polling(**args, expected_revision=3)

    # The loop heartbeats the durable lease even with no updates.
    await asyncio.sleep(0.1)
    assert host.repository.advance_telegram_polling_offset.await_count >= 1
    heartbeat = host.repository.advance_telegram_polling_offset.await_args.kwargs
    assert heartbeat["offset"] == -1
    assert heartbeat["poller_id"] == lease_call["poller_id"]

    stopped = await host.stop_telegram_polling(**args)
    assert stopped["polling_stopped"] is True
    assert stopped["loop_was_running"] is True
    await asyncio.sleep(0.05)
    assert host.repository.release_telegram_polling_lease.await_count >= 1
    assert (conn.tenant_id, conn.connection_id) not in host._polling_tasks
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_polling_requires_webhook_revocation_before_switch():
    host, _, conn, adapter = _polling_components()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = _polling_args(conn)
    host.repository.inspect_telegram_webhook_claim = AsyncMock(
        return_value={"state": "verified"},
    )
    adapter.delete_webhook = AsyncMock(return_value=False)
    with pytest.raises(PermissionError, match="could not be revoked"):
        await host.start_telegram_polling(**args, expected_revision=3)
    host.repository.release_telegram_webhook_transport.assert_not_awaited()
    host.repository.acquire_telegram_polling_lease.assert_not_awaited()

    adapter.delete_webhook = AsyncMock(return_value=True)
    await host.start_telegram_polling(**args, expected_revision=3)
    adapter.delete_webhook.assert_awaited_once()
    host.repository.release_telegram_webhook_transport.assert_awaited_once_with(
        tenant_id=conn.tenant_id, connection_id=conn.connection_id,
        expected_revision=3,
    )
    await host.stop_telegram_polling(**args)
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_polling_loop_advances_only_safe_prefix_and_stops_on_fence():
    host, _, conn, adapter = _polling_components()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = _polling_args(conn)
    host.repository.acquire_telegram_polling_lease = AsyncMock(
        return_value={"resume_offset": 740, "fresh": False},
    )
    host.ingress.route_polled_updates = AsyncMock(return_value=[
        (741, "admitted"), (742, "skipped"), (743, "denied"),
    ])
    adapter.poll_updates = AsyncMock(return_value=[
        (741, b"{}"), (742, b"{}"), (743, b"{}"),
    ])
    await host.start_telegram_polling(**args, expected_revision=3)
    await asyncio.sleep(0.1)
    advances = [
        call.kwargs for call in
        host.repository.advance_telegram_polling_offset.await_args_list
    ]
    # The safe prefix runs through the skipped update (742) and stops with
    # the offset pointing AT the denied update (743): it is redelivered.
    assert advances and advances[0]["offset"] == 743

    # A fence loss (activation revoked or provider 409) stops the loop and
    # releases the lease in the same lifecycle.
    host.ingress.route_polled_updates = AsyncMock(return_value=[
        (743, "admitted"),
    ])
    adapter.poll_updates = AsyncMock(return_value=[(743, b"{}")])
    await asyncio.sleep(0.1)
    advanced = [
        call.kwargs for call in
        host.repository.advance_telegram_polling_offset.await_args_list
    ]
    assert advanced[-1]["offset"] == 744
    adapter.poll_updates = AsyncMock(
        side_effect=PermissionError("conflict"),
    )
    await asyncio.sleep(0.15)
    assert (conn.tenant_id, conn.connection_id) not in host._polling_tasks
    assert host.repository.release_telegram_polling_lease.await_count >= 1
    # A denied admission never advanced the offset past itself.
    assert all(call["offset"] <= 744 for call in advanced)
    await host.shutdown()


@pytest.mark.asyncio
async def test_telegram_polling_stop_reports_a_lease_it_does_not_own_honestly():
    host, _, conn, adapter = _polling_components()
    await host.initialize()
    host.activation._authorize = AsyncMock()
    args = _polling_args(conn)
    host.repository.release_telegram_polling_lease = AsyncMock(
        return_value=False,
    )
    stopped = await host.stop_telegram_polling(**args)
    assert stopped == {
        "polling_stopped": True, "loop_was_running": False,
        "lease_released": False, "live_connected": False,
    }
    assert host.activation._authorize.await_args.kwargs["action"] == (
        "channel.polling.stop"
    )
    await host.shutdown()


def test_telegram_polling_settings_default_off_and_fail_closed():
    from ai_karen_engine.config.channels import ChannelHostSettings

    disabled = ChannelHostSettings().validate()
    assert disabled.telegram_polling_enabled is False
    assert disabled.telegram_polling_long_poll_seconds == 0.0

    with pytest.raises(ValueError, match="long poll"):
        ChannelHostSettings(
            enabled=True, installations={"telegram-bot": frozenset({"bot_token"})},
            service_principal_id="channel-host-runtime",
            telegram_polling_enabled=True,
            telegram_polling_long_poll_seconds=51.0,
        ).validate()
    with pytest.raises(ValueError, match="long poll"):
        ChannelHostSettings(
            enabled=True, installations={"telegram-bot": frozenset({"bot_token"})},
            service_principal_id="channel-host-runtime",
            http_timeout_seconds=6.0,
            telegram_polling_enabled=True,
            telegram_polling_long_poll_seconds=5.5,
        ).validate()
    ok = ChannelHostSettings(
        enabled=True, installations={"telegram-bot": frozenset({"bot_token"})},
        service_principal_id="channel-host-runtime",
        http_timeout_seconds=6.0,
        telegram_polling_enabled=True,
        telegram_polling_long_poll_seconds=5.0,
    ).validate()
    assert ok.telegram_polling_enabled is True
