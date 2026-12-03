"""Governed Telegram operator inventory and consumer self-link API contracts."""
from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from ai_karen_engine.api_routes.channels.identity import telegram_router
from ai_karen_engine.api_routes.channels.personal_consent import (
    router as personal_consent_router,
)
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.persistence.repositories import channel_repository as repo_module
from ai_karen_engine.persistence.repositories.channel_repository import (
    ChannelAdmissionDenied,
    SqlChannelRepository,
)
from ai_karen_engine.server.routers import CORE_ROUTERS
from ai_karen_engine.services.channels.host import ChannelHostServices
from ai_karen_engine.services.channels.linking import (
    ChannelLinkConflict,
    IssuedChannelLink,
)

TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
CONNECTION = "cccccccc-cccc-cccc-cccc-cccccccccccc"
CHALLENGE = "dddddddd-dddd-dddd-dddd-dddddddddddd"
COMMAND = "/link " + "b" * 43


class _Result:
    def __init__(self, scalar=None, rows=None):
        self.scalar = scalar
        self.rows = [] if rows is None else rows

    def mappings(self):
        return self

    def scalar_one_or_none(self):
        return self.scalar

    def all(self):
        return self.rows


class _Session:
    def __init__(self, *values):
        self.values = list(values)
        self.calls = []

    async def execute(self, statement, args):
        self.calls.append((str(statement), dict(args)))
        return self.values.pop(0)


def _install_session(monkeypatch, session):
    @asynccontextmanager
    async def scope(tenant_id):
        assert tenant_id == TENANT
        yield session

    monkeypatch.setattr(repo_module, "async_transaction_scope", scope)


@pytest.fixture
def telegram_api():
    user = SimpleNamespace(
        tenant_id=TENANT, user_id=USER, is_active=True, is_verified=True,
    )
    host = object.__new__(ChannelHostServices)
    host.activation = SimpleNamespace(
        issue_action_plan=AsyncMock(return_value="telegram-plan"),
    )
    host.list_telegram_operator_connections = AsyncMock(
        return_value=[
            {"connection_id": CONNECTION, "connection_revision": 2, "enabled": True},
        ],
    )
    host.list_telegram_self_link_connections = AsyncMock(
        return_value=[{"connection_id": CONNECTION, "connection_revision": 2}],
    )
    host.issue_telegram_self_link_challenge = AsyncMock(
        return_value=IssuedChannelLink(
            challenge_id=CHALLENGE, command=COMMAND, expires_in_seconds=600,
        ),
    )
    host.inspect_telegram_self_link_status = AsyncMock(return_value="pending")
    app = FastAPI()
    app.include_router(personal_consent_router)
    app.include_router(telegram_router)
    app.state.channel_host_services = host
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield client, host, user


def test_core_routers_mount_telegram_identity_and_operator_routes():
    mounted = [spec.router for spec in CORE_ROUTERS]
    assert any(router is personal_consent_router for router in mounted)
    assert any(router is telegram_router for router in mounted)


def test_telegram_operator_inventory_uses_inspect_policy_and_never_exposes_secrets(
    telegram_api,
):
    client, host, _ = telegram_api
    response = client.get("/api/channels/personal/operator/telegram/connections")
    assert response.status_code == 200
    assert response.json() == {
        "connections": [
            {"connection_id": CONNECTION, "connection_revision": 2, "enabled": True},
        ],
    }
    assert "no-store" in response.headers["cache-control"]
    assert "no-cache" in response.headers["pragma"]
    assert "credential_handle" not in response.text
    assert "provider_account_id" not in response.text
    plan_kwargs = host.activation.issue_action_plan.await_args.kwargs
    assert plan_kwargs["installation_id"] == "telegram-bot"
    assert plan_kwargs["action"] == "channel.inspect"
    assert plan_kwargs["tenant_id"] == TENANT
    assert plan_kwargs["user_id"] == USER
    assert str(UUID(plan_kwargs["session_id"])) == plan_kwargs["session_id"]
    host.list_telegram_operator_connections.assert_awaited_once_with(
        tenant_id=TENANT,
        user_id=USER,
        session_id=plan_kwargs["session_id"],
        authorized_plan="telegram-plan",
    )


def test_telegram_operator_inventory_fails_closed_on_denial_unavailable_or_extra_fields(
    telegram_api,
):
    client, host, user = telegram_api
    user.is_verified = False
    assert client.get("/api/channels/personal/operator/telegram/connections").status_code == 403
    host.list_telegram_operator_connections.assert_not_awaited()

    user.is_verified = True
    host.activation.issue_action_plan.side_effect = PermissionError("secret-policy")
    denied = client.get("/api/channels/personal/operator/telegram/connections")
    assert denied.status_code == 403
    assert "secret-policy" not in denied.text
    host.list_telegram_operator_connections.assert_not_awaited()

    host.activation.issue_action_plan.side_effect = None
    host.list_telegram_operator_connections.return_value = [{
        "connection_id": CONNECTION,
        "connection_revision": 1,
        "enabled": False,
        "credential_handle": "vault://forbidden-leak",
    }]
    corrupt = client.get("/api/channels/personal/operator/telegram/connections")
    assert corrupt.status_code == 503
    assert "vault://" not in corrupt.text

    host.activation = None
    assert client.get("/api/channels/personal/operator/telegram/connections").status_code == 503


def test_telegram_self_link_inventory_challenge_and_status_lifecycle(telegram_api):
    client, host, _ = telegram_api

    inv = client.get("/api/channels/identity/telegram/connections")
    assert inv.status_code == 200
    assert inv.json() == {
        "connections": [{"connection_id": CONNECTION, "connection_revision": 2}],
    }
    assert "no-store" in inv.headers["cache-control"]
    assert "no-cache" in inv.headers["pragma"]
    assert host.activation.issue_action_plan.await_args.kwargs["installation_id"] == "telegram-bot"
    assert host.activation.issue_action_plan.await_args.kwargs["action"] == "channel.link"

    issued = client.post(f"/api/channels/identity/telegram/connections/{CONNECTION}/challenge")
    assert issued.status_code == 201
    assert issued.json() == {
        "challenge_id": CHALLENGE,
        "command": COMMAND,
        "expires_in_seconds": 600,
    }
    assert "no-store" in issued.headers["cache-control"]

    status = client.get(
        f"/api/channels/identity/telegram/connections/{CONNECTION}"
        f"/challenges/{CHALLENGE}/status",
    )
    assert status.status_code == 200
    assert status.json() == {
        "challenge_id": CHALLENGE,
        "status": "pending",
        "evidence_basis": "host_link_challenge_ledger",
        "current_binding_verified": False,
        "delivery_verified": False,
    }
    assert COMMAND not in status.text

    host.inspect_telegram_self_link_status.return_value = None
    missing = client.get(
        f"/api/channels/identity/telegram/connections/{CONNECTION}"
        f"/challenges/{CHALLENGE}/status",
    )
    assert missing.status_code == 404

    host.issue_telegram_self_link_challenge.side_effect = ChannelLinkConflict("busy")
    assert (
        client.post(f"/api/channels/identity/telegram/connections/{CONNECTION}/challenge")
        .status_code == 409
    )


def test_telegram_self_link_rejects_extra_fields_and_invalid_host_status(telegram_api):
    client, host, _ = telegram_api
    bad_body = client.post(
        f"/api/channels/identity/telegram/connections/{CONNECTION}/challenge",
        json={"tenant_id": TENANT},
    )
    assert bad_body.status_code == 422
    host.issue_telegram_self_link_challenge.assert_not_awaited()

    host.inspect_telegram_self_link_status.return_value = "live_connected"
    bad_status = client.get(
        f"/api/channels/identity/telegram/connections/{CONNECTION}"
        f"/challenges/{CHALLENGE}/status",
    )
    assert bad_status.status_code == 503
    assert "live_connected" not in bad_status.text


@pytest.mark.asyncio
async def test_host_telegram_inventory_and_self_link_require_canonical_adapter():
    adapter = object()
    host = object.__new__(ChannelHostServices)
    host._initialized = True
    host._closed = False
    host._installed = {"telegram-bot": adapter}
    host.kernel = SimpleNamespace(
        get_channel_activation_manifest=lambda name: (
            object() if name == "telegram-bot" else None
        ),
        is_canonical_channel_adapter=lambda name, candidate: (
            name == "telegram-bot" and candidate is adapter
        ),
    )
    host.activation = SimpleNamespace(_authorize=AsyncMock())
    host.linking = SimpleNamespace(
        issue_challenge=AsyncMock(
            return_value=IssuedChannelLink(
                challenge_id=CHALLENGE, command=COMMAND, expires_in_seconds=600,
            ),
        ),
    )
    host.repository = SimpleNamespace(
        list_telegram_operator_connections=AsyncMock(return_value=[]),
        list_telegram_self_link_connections=AsyncMock(
            return_value=[{"connection_id": CONNECTION, "connection_revision": 1}],
        ),
        inspect_telegram_link_challenge_status=AsyncMock(return_value="consumed"),
    )
    plan = SimpleNamespace(policy_decision_id="telegram-policy")

    assert await host.list_telegram_operator_connections(
        tenant_id=TENANT, user_id=USER, session_id="s1", authorized_plan=plan,
    ) == []
    assert host.activation._authorize.await_args.kwargs["installation_id"] == "telegram-bot"
    assert host.activation._authorize.await_args.kwargs["action"] == "channel.inspect"

    assert await host.list_telegram_self_link_connections(
        tenant_id=TENANT, user_id=USER, session_id="s2", authorized_plan=plan,
    ) == [{"connection_id": CONNECTION, "connection_revision": 1}]
    assert await host.inspect_telegram_self_link_status(
        tenant_id=TENANT, user_id=USER, session_id="s3",
        connection_id=CONNECTION, challenge_id=CHALLENGE, authorized_plan=plan,
    ) == "consumed"
    issued = await host.issue_telegram_self_link_challenge(
        tenant_id=TENANT, user_id=USER, session_id="s4",
        connection_id=CONNECTION, authorized_plan=plan,
    )
    assert issued.command == COMMAND

    host.kernel.is_canonical_channel_adapter = lambda _name, _candidate: False
    with pytest.raises(PermissionError, match="Canonical Telegram transport unavailable"):
        await host.list_telegram_operator_connections(
            tenant_id=TENANT, user_id=USER, session_id="s5", authorized_plan=plan,
        )


@pytest.mark.asyncio
async def test_repository_telegram_queries_scope_installation_and_rls(monkeypatch):
    session = _Session(
        _Result(rows=[{"connection_id": CONNECTION, "revision": 2, "enabled": True}]),
        _Result(rows=[{"connection_id": CONNECTION, "revision": 2}]),
        _Result(scalar="pending"),
    )
    _install_session(monkeypatch, session)
    repo = SqlChannelRepository()

    op_rows = await repo.list_telegram_operator_connections(tenant_id=TENANT)
    assert op_rows == [{"connection_id": CONNECTION, "connection_revision": 2, "enabled": True}]
    op_sql, op_args = session.calls[0]
    assert "installation_id = 'telegram-bot'" in op_sql
    assert "LIMIT 51" in op_sql
    assert "credential_handle" not in op_sql
    assert op_args == {"tenant": TENANT}

    link_rows = await repo.list_telegram_self_link_connections(
        tenant_id=TENANT, user_id=USER,
    )
    assert link_rows == [{"connection_id": CONNECTION, "connection_revision": 2}]
    link_sql, link_args = session.calls[1]
    assert "c.installation_id = 'telegram-bot'" in link_sql
    assert "c.enabled = true" in link_sql
    assert "LIMIT 51" in link_sql
    assert link_args == {"tenant": TENANT, "user": USER}

    status = await repo.inspect_telegram_link_challenge_status(
        tenant_id=TENANT, user_id=USER,
        connection_id=CONNECTION, challenge_id=CHALLENGE,
    )
    assert status == "pending"
    status_sql, status_args = session.calls[2]
    assert "c.installation_id = 'telegram-bot'" in status_sql
    assert status_args == {
        "tenant": TENANT,
        "user": USER,
        "connection": CONNECTION,
        "challenge": CHALLENGE,
    }


@pytest.mark.asyncio
async def test_repository_telegram_inventory_rejects_excess_rows(monkeypatch):
    session = _Session(
        _Result(rows=[{"connection_id": CONNECTION, "revision": 1, "enabled": True}] * 51),
    )
    _install_session(monkeypatch, session)
    with pytest.raises(ChannelAdmissionDenied):
        await SqlChannelRepository().list_telegram_operator_connections(tenant_id=TENANT)
