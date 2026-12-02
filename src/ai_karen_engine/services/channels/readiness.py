"""Orthogonal Telegram channel readiness projection for operator journeys.

This service composes exclusively host-persisted facts and process-local
activation state into honest readiness fields. It performs no provider
request, never reads secret bytes and cannot promote local state to a
connected claim: a connected stage requires durable provider-verified bot
ownership and verified ingress registration evidence for the exact current
connection revision. Polling ingress has no implementation yet; the mode is
projected as absent until the canonical polling owner exists.
"""

from __future__ import annotations

from typing import Any, Mapping

from ai_karen_engine.extensions.plugin_kernel import PluginKernel
from ai_karen_engine.persistence.repositories.channel_repository import (
    SqlChannelRepository,
)

_INSTALLATION_ID = "telegram-bot"

_REGISTRATION_VERIFIED = "verified"
_CLAIM_STATES = ("absent", "in_flight", "uncertain", "verified")


class TelegramReadinessService:
    """Project durable, orthogonal channel readiness without provider calls."""

    def __init__(
        self, *,
        settings: Any,
        kernel: PluginKernel,
        repository: SqlChannelRepository,
    ) -> None:
        self._settings = settings
        self._kernel = kernel
        self._repository = repository

    def _installation_available(self) -> bool:
        if not self._settings.enabled:
            return False
        if _INSTALLATION_ID not in self._settings.installations:
            return False
        if self._kernel.get_channel_activation_manifest(_INSTALLATION_ID) is None:
            return False
        return self._kernel.is_canonical_channel_adapter(
            _INSTALLATION_ID,
            self._kernel.loader.load_extension(_INSTALLATION_ID),
        )

    async def project(
        self, *, tenant_id: str, connection_id: str,
    ) -> dict[str, Any]:
        """Build the orthogonal readiness projection for one connection.

        Raises PermissionError for missing or foreign connections so callers
        cannot distinguish foreign rows through this service either.
        """
        if not isinstance(tenant_id, str) or not tenant_id:
            raise ValueError("Tenant scope is required for readiness projection")
        if not isinstance(connection_id, str) or not connection_id:
            raise ValueError("Connection scope is required for readiness projection")
        evidence = await self._repository.inspect_telegram_readiness_evidence(
            tenant_id=tenant_id, connection_id=connection_id,
        )
        if evidence.get("connection_present") is not True:
            raise PermissionError("Telegram connection readiness denied")
        if type(evidence.get("connection_revision")) is not int:
            raise ValueError("Invalid persisted Telegram connection revision")

        installation_available = self._installation_available()
        claim_state = evidence.get("registration_claim_state")
        if claim_state not in _CLAIM_STATES:
            raise ValueError("Invalid projected registration claim state")
        claim_verified_for_revision = (
            claim_state == _REGISTRATION_VERIFIED
            and evidence.get("registration_claim_revision_matches") is True
            and evidence.get("registration_claim_expired") is False
        )
        ownership_recorded = evidence.get("bot_ownership_recorded") is True

        # Ingress mode reflects durable evidence only. The canonical local
        # polling owner does not exist yet, so webhook evidence is the sole
        # possible observed mode and no mode is inferred from configuration.
        if claim_verified_for_revision:
            ingress_mode = "webhook"
        else:
            ingress_mode = "none"

        # Never connected without an enabled host runtime, provider-verified
        # ownership AND verified ingress registration evidence on the exact
        # enabled revision.
        connected = (
            bool(self._settings.enabled)
            and installation_available
            and evidence.get("connection_enabled") is True
            and ownership_recorded
            and claim_verified_for_revision
        )
        return {
            "host_enabled": bool(self._settings.enabled),
            "installation_available": installation_available,
            "connection_enabled": evidence.get("connection_enabled") is True,
            "connection_revision": evidence.get("connection_revision"),
            "credential_reference_recorded": (
                evidence.get("credential_reference_recorded") is True
            ),
            "bot_ownership_recorded": ownership_recorded,
            "registration_claim_state": claim_state,
            "registration_claim_revision_matches": (
                evidence.get("registration_claim_revision_matches") is True
            ),
            "registration_claim_expired": (
                evidence.get("registration_claim_expired") is True
            ),
            "ingress_mode": ingress_mode,
            "linked_identity_count": evidence.get("linked_identity_count"),
            "round_trip_observed": evidence.get("round_trip_observed") is True,
            "round_trip_evidence": {
                "correlation_id": evidence.get("round_trip_correlation_id"),
                "inbound_status": evidence.get("round_trip_inbound_status"),
                "outbound_status": evidence.get("round_trip_outbound_status"),
                "provider_send_receipt": (
                    evidence.get("round_trip_provider_receipt") is True
                ),
            },
            "connected": connected,
            "evidence_basis": "host_persisted_lineage_only",
            "provider_live_verified": False,
        }


__all__ = ["TelegramReadinessService"]
