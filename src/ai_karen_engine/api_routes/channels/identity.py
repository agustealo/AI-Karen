"""Thin authenticated ingress for one-time, host-owned channel identity linking.

Only the existing ChannelLinkService mints proof bytes and persists their
digest. This API cannot link an arbitrary sender or select a Karen principal;
a separately signed provider /link POST must consume the one-time proof.
"""
from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ai_karen_engine.api_routes.channels.personal_consent import _verified_actor
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.services.channels.host import ChannelHostServices
from ai_karen_engine.services.channels.linking import ChannelLinkConflict

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/channels/identity/whatsapp",
    tags=["communication-channels"],
)


class WhatsAppSelfLinkRequest(BaseModel):
    """No client-chosen policy plan, principal, secret, TTL or sender."""

    model_config = ConfigDict(extra="forbid")


class WhatsAppSelfLinkChallenge(BaseModel):
    """Delivered to the authenticated account once; never a durable token view."""

    model_config = ConfigDict(extra="forbid")

    challenge_id: UUID
    command: str = Field(pattern=r"^/link [A-Za-z0-9_-]{43}$")
    expires_in_seconds: int = Field(ge=60, le=900)


class WhatsAppSelfLinkConnection(BaseModel):
    """Backend-confirmed enabled connection, never provider live health."""

    model_config = ConfigDict(extra="forbid")

    connection_id: UUID
    connection_revision: StrictInt = Field(ge=1)


class WhatsAppSelfLinkConnectionInventory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connections: list[WhatsAppSelfLinkConnection] = Field(max_length=50)


class WhatsAppLinkChallengeStatus(BaseModel):
    """No bearer token, external sender or unverified provider readiness."""

    model_config = ConfigDict(extra="forbid")

    challenge_id: UUID
    status: Literal["pending", "consumed", "revoked", "expired", "invalidated"]
    evidence_basis: Literal["host_link_challenge_ledger"] = "host_link_challenge_ledger"
    current_binding_verified: Literal[False] = False
    delivery_verified: Literal[False] = False


def _set_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


async def _list_self_link_connections_impl(
    *, request: Request, response: Response, user: UserData,
    installation_id: str, label: str, log_key: str,
    host_method: str, inventory_model: type[WhatsAppSelfLinkConnectionInventory],
):
    _set_no_store(response)
    tenant_id, user_id = _verified_actor(user)
    host = getattr(request.app.state, "channel_host_services", None)
    if not isinstance(host, ChannelHostServices) or host.activation is None:
        raise HTTPException(503, f"{label} connection choices unavailable")
    session_id = str(uuid4())
    try:
        plan = await host.activation.issue_action_plan(
            tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            installation_id=installation_id, action="channel.link",
        )
        rows = await getattr(host, host_method)(
            tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            authorized_plan=plan,
        )
        return inventory_model.model_validate({"connections": rows})
    except PermissionError:
        raise HTTPException(403, f"{label} connection choices denied") from None
    except Exception as exc:
        logger.error(log_key, extra={"error_type": type(exc).__name__})
        raise HTTPException(503, f"{label} connection choices unavailable") from None


async def _inspect_self_link_status_impl(
    *, connection_id: UUID, challenge_id: UUID,
    request: Request, response: Response, user: UserData,
    installation_id: str, label: str, host_method: str,
    invalid_log_key: str, unavailable_log_key: str,
    status_model: type[WhatsAppLinkChallengeStatus],
):
    _set_no_store(response)
    tenant_id, user_id = _verified_actor(user)
    host = getattr(request.app.state, "channel_host_services", None)
    if not isinstance(host, ChannelHostServices) or host.activation is None:
        raise HTTPException(503, f"{label} identity linking unavailable")
    session_id = str(uuid4())
    try:
        plan = await host.activation.issue_action_plan(
            tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            installation_id=installation_id, action="channel.link",
        )
        status = await getattr(host, host_method)(
            tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            connection_id=str(connection_id), challenge_id=str(challenge_id),
            authorized_plan=plan,
        )
        if status is None:
            raise HTTPException(404, f"{label} link challenge not found")
        return status_model.model_validate({
            "challenge_id": str(challenge_id), "status": status,
        })
    except HTTPException:
        raise
    except PermissionError:
        raise HTTPException(403, f"{label} identity linking denied") from None
    except ValueError as exc:
        # With UUID route parameters already validated by FastAPI, invalid
        # persisted status/Pydantic response data is a host inconsistency,
        # never a malformed caller request. Do not reveal internal values.
        logger.error(invalid_log_key, extra={"error_type": type(exc).__name__})
        raise HTTPException(503, f"{label} link status unavailable") from None
    except Exception as exc:
        logger.error(unavailable_log_key, extra={"error_type": type(exc).__name__})
        raise HTTPException(503, f"{label} link status unavailable") from None


async def _issue_self_link_challenge_impl(
    *, connection_id: UUID, request: Request, response: Response,
    user: UserData, installation_id: str, label: str,
    host_method: str, log_key: str,
    challenge_model: type[WhatsAppSelfLinkChallenge],
):
    # Prevent any browser/intermediary reuse of the returned bearer proof.
    _set_no_store(response)
    tenant_id, user_id = _verified_actor(user)
    host = getattr(request.app.state, "channel_host_services", None)
    if not isinstance(host, ChannelHostServices) or host.activation is None:
        raise HTTPException(503, f"{label} identity linking unavailable")
    session_id = str(uuid4())
    try:
        plan = await host.activation.issue_action_plan(
            tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            installation_id=installation_id, action="channel.link",
        )
        issued = await getattr(host, host_method)(
            tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            connection_id=str(connection_id), authorized_plan=plan,
        )
        return challenge_model.model_validate({
            "challenge_id": issued.challenge_id,
            "command": issued.command,
            "expires_in_seconds": issued.expires_in_seconds,
        })
    except PermissionError:
        raise HTTPException(403, f"{label} identity linking denied") from None
    except ChannelLinkConflict:
        raise HTTPException(409, f"{label} identity linking conflict") from None
    except ValueError:
        raise HTTPException(422, f"Invalid {label} identity linking request") from None
    except Exception as exc:
        # The one-time secret is not logged, nor are upstream/provider payloads.
        logger.error(log_key, extra={"error_type": type(exc).__name__})
        raise HTTPException(503, f"{label} identity linking unavailable") from None


@router.get(
    "/connections",
    response_model=WhatsAppSelfLinkConnectionInventory,
)
async def list_whatsapp_self_link_connections(
    request: Request, response: Response,
    user: UserData = Depends(get_current_user),
) -> WhatsAppSelfLinkConnectionInventory:
    """List only the current verified user's enabled tenant connection choices."""
    return await _list_self_link_connections_impl(
        request=request, response=response, user=user,
        installation_id="whatsapp-cloud", label="WhatsApp",
        log_key="channel.identity.self_link_connections_unavailable",
        host_method="list_whatsapp_self_link_connections",
        inventory_model=WhatsAppSelfLinkConnectionInventory,
    )


@router.get(
    "/connections/{connection_id}/challenges/{challenge_id}/status",
    response_model=WhatsAppLinkChallengeStatus,
)
async def inspect_whatsapp_self_link_status(
    connection_id: UUID, challenge_id: UUID,
    request: Request, response: Response,
    user: UserData = Depends(get_current_user),
) -> WhatsAppLinkChallengeStatus:
    """Report only the caller's persisted challenge transition, not Meta status."""
    return await _inspect_self_link_status_impl(
        connection_id=connection_id, challenge_id=challenge_id,
        request=request, response=response, user=user,
        installation_id="whatsapp-cloud", label="WhatsApp",
        host_method="inspect_whatsapp_self_link_status",
        invalid_log_key="channel.identity.challenge_status_invalid",
        unavailable_log_key="channel.identity.challenge_status_unavailable",
        status_model=WhatsAppLinkChallengeStatus,
    )


@router.post(
    "/connections/{connection_id}/challenge",
    status_code=201,
    response_model=WhatsAppSelfLinkChallenge,
)
async def issue_whatsapp_self_link_challenge(
    connection_id: UUID,
    request: Request,
    response: Response,
    _payload: WhatsAppSelfLinkRequest | None = Body(default=None),
    user: UserData = Depends(get_current_user),
) -> WhatsAppSelfLinkChallenge:
    """Issue one digest-backed proof for the signed-in verified Karen user."""
    return await _issue_self_link_challenge_impl(
        connection_id=connection_id, request=request, response=response,
        user=user, installation_id="whatsapp-cloud", label="WhatsApp",
        host_method="issue_whatsapp_self_link_challenge",
        log_key="channel.identity.challenge_unavailable",
        challenge_model=WhatsAppSelfLinkChallenge,
    )


class TelegramSelfLinkRequest(WhatsAppSelfLinkRequest):
    """Strict self-link request for Telegram Bot transport."""


class TelegramSelfLinkChallenge(WhatsAppSelfLinkChallenge):
    """Single-use Telegram /link proof command; never cacheable."""


class TelegramSelfLinkConnection(WhatsAppSelfLinkConnection):
    """Backend-confirmed enabled Telegram connection, never live bot health."""


class TelegramSelfLinkConnectionInventory(WhatsAppSelfLinkConnectionInventory):
    connections: list[TelegramSelfLinkConnection] = Field(max_length=50)


class TelegramLinkChallengeStatus(WhatsAppLinkChallengeStatus):
    """Caller-scoped Telegram link challenge status from durable ledger."""


telegram_router = APIRouter(
    prefix="/api/channels/identity/telegram",
    tags=["communication-channels"],
)


@telegram_router.get(
    "/connections",
    response_model=TelegramSelfLinkConnectionInventory,
)
async def list_telegram_self_link_connections(
    request: Request, response: Response,
    user: UserData = Depends(get_current_user),
) -> TelegramSelfLinkConnectionInventory:
    """List only the current verified user's enabled Telegram connection choices."""
    return await _list_self_link_connections_impl(
        request=request, response=response, user=user,
        installation_id="telegram-bot", label="Telegram",
        log_key="channel.identity.telegram_self_link_connections_unavailable",
        host_method="list_telegram_self_link_connections",
        inventory_model=TelegramSelfLinkConnectionInventory,
    )


@telegram_router.get(
    "/connections/{connection_id}/challenges/{challenge_id}/status",
    response_model=TelegramLinkChallengeStatus,
)
async def inspect_telegram_self_link_status(
    connection_id: UUID, challenge_id: UUID,
    request: Request, response: Response,
    user: UserData = Depends(get_current_user),
) -> TelegramLinkChallengeStatus:
    """Report only the caller's persisted Telegram challenge status."""
    return await _inspect_self_link_status_impl(
        connection_id=connection_id, challenge_id=challenge_id,
        request=request, response=response, user=user,
        installation_id="telegram-bot", label="Telegram",
        host_method="inspect_telegram_self_link_status",
        invalid_log_key="channel.identity.telegram_challenge_status_invalid",
        unavailable_log_key="channel.identity.telegram_challenge_status_unavailable",
        status_model=TelegramLinkChallengeStatus,
    )


@telegram_router.post(
    "/connections/{connection_id}/challenge",
    status_code=201,
    response_model=TelegramSelfLinkChallenge,
)
async def issue_telegram_self_link_challenge(
    connection_id: UUID,
    request: Request,
    response: Response,
    _payload: TelegramSelfLinkRequest | None = Body(default=None),
    user: UserData = Depends(get_current_user),
) -> TelegramSelfLinkChallenge:
    """Issue one digest-backed Telegram proof for the signed-in verified user."""
    return await _issue_self_link_challenge_impl(
        connection_id=connection_id, request=request, response=response,
        user=user, installation_id="telegram-bot", label="Telegram",
        host_method="issue_telegram_self_link_challenge",
        log_key="channel.identity.telegram_challenge_unavailable",
        challenge_model=TelegramSelfLinkChallenge,
    )


__all__ = [
    "TelegramLinkChallengeStatus",
    "TelegramSelfLinkChallenge",
    "TelegramSelfLinkConnection",
    "TelegramSelfLinkConnectionInventory",
    "TelegramSelfLinkRequest",
    "WhatsAppLinkChallengeStatus",
    "WhatsAppSelfLinkChallenge",
    "WhatsAppSelfLinkConnection",
    "WhatsAppSelfLinkConnectionInventory",
    "WhatsAppSelfLinkRequest",
    "inspect_telegram_self_link_status",
    "inspect_whatsapp_self_link_status",
    "issue_telegram_self_link_challenge",
    "issue_whatsapp_self_link_challenge",
    "list_telegram_self_link_connections",
    "list_whatsapp_self_link_connections",
    "router",
    "telegram_router",
]
