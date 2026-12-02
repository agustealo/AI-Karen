"""KTELEGRAM-LOCAL-01: orthogonal readiness projection with honest evidence.

The projection composes host-persisted facts only. It must never assert a
connected status without durable provider-verified bot ownership and verified
ingress registration evidence on the exact enabled connection revision, and
must never leak secrets, claim tokens or provider bot identifiers.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from ai_karen_engine.api_routes.channels.personal_consent import (
    TelegramReadinessEvidenceResponse,
    _validate_personal_status_projection,
)
from ai_karen_engine.config.channels import ChannelHostSettings
from ai_karen_engine.services.channels.host import ChannelHostServices
from ai_karen_engine.services.channels.readiness import TelegramReadinessService


def settings(*, enabled=True):
    return ChannelHostSettings(
        enabled=enabled,
        installations={
            "telegram-bot": frozenset({"bot_token", "webhook_secret"}),
        } if enabled else {},
        service_principal_id="channel-host-runtime" if enabled else "",
        max_native_body_bytes=65_536,
        http_timeout_seconds=6.0,
    ).validate()


def canonical_kernel(*, valid=True, canonical=True):
    adapter = SimpleNamespace()
    return SimpleNamespace(
        get_channel_activation_manifest=lambda _: object() if valid else None,
        loader=SimpleNamespace(load_extension=lambda _: adapter),
        is_canonical_channel_adapter=lambda _, obj: canonical and obj is adapter,
    )


def evidence(**overrides):
    base = {
        "connection_present": True,
        "connection_revision": 3,
        "connection_enabled": True,
        "credential_reference_recorded": True,
        "registration_claim_state": "absent",
        "registration_claim_revision_matches": False,
        "registration_claim_expired": False,
        "bot_ownership_recorded": False,
        "linked_identity_count": 0,
        "round_trip_observed": False,
    }
    base.update(overrides)
    return base


def service(repository, *, enabled=True, kernel=None):
    return TelegramReadinessService(
        settings=settings(enabled=enabled),
        kernel=kernel or canonical_kernel(),
        repository=repository,
    )


@pytest.mark.asyncio
async def test_projection_denies_missing_or_foreign_connections():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return {"connection_present": False}

    with pytest.raises(PermissionError):
        await service(Repo()).project(
            tenant_id="tenant", connection_id="connection",
        )


@pytest.mark.asyncio
async def test_disabled_host_projects_unavailable_installation_and_never_connected():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(
                connection_enabled=False,
                registration_claim_state="verified",
                registration_claim_revision_matches=True,
                bot_ownership_recorded=True,
            )

    kernel = canonical_kernel()
    projection = await service(
        Repo(), enabled=False, kernel=kernel,
    ).project(tenant_id="tenant", connection_id="connection")
    assert projection["host_enabled"] is False
    assert projection["installation_available"] is False
    assert projection["connected"] is False
    # Durable verified registration remains truthful webhook evidence even
    # while the host runtime is disabled; connected stays false regardless.
    assert projection["ingress_mode"] == "webhook"
    assert projection["provider_live_verified"] is False


@pytest.mark.asyncio
async def test_unavailable_installation_is_projected_orthogonally():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence()

    projection = await service(
        Repo(), kernel=canonical_kernel(valid=False),
    ).project(tenant_id="tenant", connection_id="connection")
    assert projection["installation_available"] is False
    # Durable connection facts remain independent of kernel availability.
    assert projection["connection_enabled"] is True
    assert projection["connected"] is False


@pytest.mark.asyncio
async def test_connected_requires_full_provider_and_ingress_chain():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(
                registration_claim_state="verified",
                registration_claim_revision_matches=True,
                bot_ownership_recorded=True,
                linked_identity_count=2,
            )

    projection = await service(Repo()).project(
        tenant_id="tenant", connection_id="connection",
    )
    assert projection["connected"] is True
    assert projection["ingress_mode"] == "webhook"
    assert projection["linked_identity_count"] == 2


@pytest.mark.asyncio
async def test_verified_claim_on_stale_revision_is_not_webhook_mode():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(
                registration_claim_state="verified",
                registration_claim_revision_matches=False,
                bot_ownership_recorded=True,
                connection_revision=5,
            )

    projection = await service(Repo()).project(
        tenant_id="tenant", connection_id="connection",
    )
    assert projection["ingress_mode"] == "none"
    assert projection["registration_claim_revision_matches"] is False
    assert projection["connected"] is False


@pytest.mark.asyncio
async def test_expired_verified_claim_is_not_webhook_mode():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(
                registration_claim_state="verified",
                registration_claim_revision_matches=True,
                registration_claim_expired=True,
                bot_ownership_recorded=True,
            )

    projection = await service(Repo()).project(
        tenant_id="tenant", connection_id="connection",
    )
    assert projection["ingress_mode"] == "none"
    assert projection["registration_claim_expired"] is True
    assert projection["connected"] is False


@pytest.mark.asyncio
async def test_ownership_without_registration_is_not_connected():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(
                bot_ownership_recorded=True,
            )

    projection = await service(Repo()).project(
        tenant_id="tenant", connection_id="connection",
    )
    assert projection["bot_ownership_recorded"] is True
    assert projection["connected"] is False
    assert projection["ingress_mode"] == "none"


@pytest.mark.asyncio
async def test_round_trip_lineage_is_projected_from_durable_rows():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(
                round_trip_observed=True,
                round_trip_correlation_id="1b3c5d7e-9f01-4a2b-8c3d-5e6f708a9b0c",
                round_trip_inbound_status="completed",
                round_trip_outbound_status="sent",
                round_trip_provider_receipt=True,
            )

    projection = await service(Repo()).project(
        tenant_id="tenant", connection_id="connection",
    )
    assert projection["round_trip_observed"] is True
    lineage = projection["round_trip_evidence"]
    assert lineage["inbound_status"] == "completed"
    assert lineage["outbound_status"] == "sent"
    assert lineage["provider_send_receipt"] is True
    # A provider send acknowledgement is not a delivery attestation.
    assert projection["connected"] is False


@pytest.mark.asyncio
async def test_invalid_claim_state_and_revision_fail_closed():
    class Repo:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(registration_claim_state="exploded")

    with pytest.raises(ValueError):
        await service(Repo()).project(
            tenant_id="tenant", connection_id="connection",
        )

    class BadRevision:
        async def inspect_telegram_readiness_evidence(self, *, tenant_id, connection_id):
            return evidence(connection_revision="3")

    with pytest.raises(ValueError):
        await service(BadRevision()).project(
            tenant_id="tenant", connection_id="connection",
        )


def _response_payload(**overrides):
    payload = {
        "host_enabled": True,
        "installation_available": True,
        "connection_enabled": True,
        "connection_revision": 3,
        "credential_reference_recorded": True,
        "bot_ownership_recorded": True,
        "registration_claim_state": "verified",
        "registration_claim_revision_matches": True,
        "registration_claim_expired": False,
        "ingress_mode": "webhook",
        "linked_identity_count": 1,
        "round_trip_observed": True,
        "round_trip_evidence": {
            "correlation_id": "1b3c5d7e-9f01-4a2b-8c3d-5e6f708a9b0c",
            "inbound_status": "completed",
            "outbound_status": "sent",
            "provider_send_receipt": True,
        },
        "connected": True,
        "evidence_basis": "host_persisted_lineage_only",
        "provider_live_verified": False,
    }
    payload.update(overrides)
    return payload


def test_response_contract_rejects_connected_without_evidence():
    for overrides in (
        {"connection_enabled": False},
        {"bot_ownership_recorded": False},
        {"registration_claim_state": "in_flight"},
        {"registration_claim_state": "absent"},
        {"registration_claim_revision_matches": False},
        {"registration_claim_expired": True},
        {"ingress_mode": "none"},
    ):
        with pytest.raises(ValidationError):
            TelegramReadinessEvidenceResponse.model_validate(
                _response_payload(**overrides)
            )


def test_response_contract_rejects_polling_and_extra_fields():
    with pytest.raises(ValidationError):
        TelegramReadinessEvidenceResponse.model_validate(
            _response_payload(ingress_mode="polling")
        )
    with pytest.raises(ValidationError):
        TelegramReadinessEvidenceResponse.model_validate(
            {**_response_payload(), "credential_handle": "bot-token-value"}
        )


def test_response_contract_rejects_round_trip_without_lineage():
    with pytest.raises(ValidationError):
        TelegramReadinessEvidenceResponse.model_validate(
            _response_payload(round_trip_evidence={})
        )


def test_host_method_requires_initialized_host():
    host = object.__new__(ChannelHostServices)
    host._initialized = False
    host._closed = False
    host.readiness = None
    host.activation = None

    import asyncio

    async def run():
        await host.inspect_telegram_readiness(
            tenant_id="tenant", connection_id="connection",
            user_id="user", session_id="session",
            authorized_plan=object(),
        )

    with pytest.raises(PermissionError):
        asyncio.run(run())


def test_validate_projection_wraps_invalid_backend_payload():
    with pytest.raises(HTTPException) as unavailable:
        _validate_personal_status_projection(
            TelegramReadinessEvidenceResponse, {"connected": True},
        )
    assert unavailable.value.status_code == 503
