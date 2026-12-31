"""Consumer settings routes.

Installation/runtime configuration is not user preference state. Consumer-owned
behavior and notification preferences are persisted through the canonical auth
user record and are always scoped from the authenticated principal.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field

from ai_karen_engine.auth.auth_service import get_auth_service
from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.session import get_current_user, get_current_user_with_session_witness
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
from ai_karen_engine.services.user_prefs import UserPrefs, get_user_prefs
from ai_karen_engine.services.account_model_preferences import (
    AccountPreferenceConflict,
    AccountPreferenceScopeError,
    AccountPreferenceStateError,
    MAX_MODEL_SELECTION_REVISION,
    model_selection_revision,
    parse_account_model_selection,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["settings"])


class BehaviorSettings(BaseModel):
    memoryDepth: Literal["short", "medium", "long"]
    personalityTone: Literal["neutral", "friendly", "formal", "humorous"]
    personalityVerbosity: Literal["concise", "balanced", "detailed"]
    activeListenMode: bool


class NotificationSettings(BaseModel):
    enabled: bool
    alertOnNewInsights: bool
    alertOnSummaryReady: bool


class VoiceSelectionSettings(BaseModel):
    """Per-user model-backed spoken reply preference, not plugin admin config."""

    engine_id: str | None = Field(default=None, max_length=50)
    voice_id: str | None = Field(default=None, max_length=96)


DEFAULT_BEHAVIOR_SETTINGS = BehaviorSettings(
    memoryDepth="medium",
    personalityTone="friendly",
    personalityVerbosity="balanced",
    activeListenMode=False,
)

DEFAULT_NOTIFICATION_SETTINGS = NotificationSettings(
    enabled=True,
    alertOnNewInsights=True,
    alertOnSummaryReady=True,
)


def _model_dump(model: BaseModel) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump()  # type: ignore[no-any-return]
    return model.dict()


async def _load_authoritative_user(current_user: UserData):
    """Load the authenticated user's durable record and verify tenant scope."""
    user_id = str(current_user.user_id or "").strip()
    tenant_id = str(current_user.tenant_id or "").strip()
    if not user_id or not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user and tenant context are required",
        )

    auth_service = await get_auth_service()
    account = await auth_service.get_user_by_id(user_id)
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Authenticated user record was not found",
        )

    if str(account.id) != user_id or str(account.tenant_id or "").strip() != tenant_id:
        logger.error(
            "settings.user_tenant_mismatch",
            extra={
                "user_id": user_id,
                "principal_tenant_id": tenant_id,
                "record_tenant_id": account.tenant_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authenticated tenant scope does not match the user record",
        )

    return auth_service, account


def _preference_section(
    preferences: Dict[str, Any],
    section: str,
    defaults: BaseModel,
) -> Dict[str, Any]:
    raw = preferences.get(section)
    if not isinstance(raw, dict):
        return _model_dump(defaults)

    merged = _model_dump(defaults)
    merged.update(raw)
    return merged


@router.get("/settings")
async def get_settings(
    user: UserPrefs = Depends(get_user_prefs),
    current_user: UserData = Depends(get_current_user),
):
    _, account = await _load_authoritative_user(current_user)
    # Never combine one saved field with another source's default.
    preferred_provider, preferred_model = parse_account_model_selection(account.preferences) or (
        user.preferred_provider, user.preferred_model,
    )
    return {
        "preferred_provider": preferred_provider,
        "preferred_model": preferred_model,
        "degraded_banner": user.show_degraded_banner,
        "degraded_status": user.degraded_status,
        "ui": user.ui,
        "active_profile": user.active_profile,
        "available_profiles": user.available_profiles,
        "profile_assignments": user.profile_assignments,
        "preferences": dict(account.preferences or {}),
    }


@router.get("/settings/behavior", response_model=BehaviorSettings)
async def get_behavior_settings(
    current_user: UserData = Depends(get_current_user),
):
    """Return behavior preferences for the authenticated user only."""
    _, account = await _load_authoritative_user(current_user)
    payload = _preference_section(
        dict(account.preferences or {}),
        "behavior",
        DEFAULT_BEHAVIOR_SETTINGS,
    )
    try:
        return BehaviorSettings(**payload)
    except Exception:
        logger.warning(
            "settings.behavior_invalid_persisted_value",
            extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
        )
        return DEFAULT_BEHAVIOR_SETTINGS


@router.put("/settings/behavior")
async def update_behavior_settings(
    settings: BehaviorSettings,
    current_user: UserData = Depends(get_current_user),
):
    """Persist behavior preferences on the authenticated user's durable record."""
    auth_service, _ = await _load_authoritative_user(current_user)
    payload = _model_dump(settings)
    updated_user = await auth_service.update_user_preferences(
        user_id=str(current_user.user_id),
        preferences={"behavior": payload},
        merge=True,
    )
    if str(updated_user.tenant_id or "").strip() != str(current_user.tenant_id).strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Updated user tenant scope is invalid",
        )

    logger.info(
        "settings.behavior_updated",
        extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
    )
    return {
        "status": "success",
        "message": "Behavior settings updated successfully",
        "behavior": payload,
    }


@router.get("/settings/voice")
async def get_voice_settings(
    current_user: UserData = Depends(get_current_user),
):
    """Read one authenticated user's durable voice choice without inventing readiness."""
    _, account = await _load_authoritative_user(current_user)
    stored = (account.preferences or {}).get("voice")
    if not isinstance(stored, dict):
        stored = {}
    try:
        requested = VoiceSelectionSettings(
            engine_id=stored.get("engine_id"),
            voice_id=stored.get("voice_id"),
        )
    except Exception:
        logger.warning(
            "settings.voice_invalid_persisted_value",
            extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
        )
        return {"voice": {"engine_id": None, "voice_id": None}, "available": False}
    available = False
    if requested.engine_id and requested.voice_id:
        from ai_karen_engine.services.voice_runtime import get_voice_runtime

        catalog = await get_voice_runtime().engine_catalog(current_user)
        available = any(
            engine["engine_id"] == requested.engine_id
            and any(voice["id"] == requested.voice_id for voice in engine["voices"])
            for engine in catalog["engines"]
        )
    return {"voice": _model_dump(requested), "available": available}


@router.put("/settings/voice")
async def update_voice_settings(
    selection: VoiceSelectionSettings,
    current_user: UserData = Depends(get_current_user),
):
    """Persist a verified local engine/voice pair, scoped to the authenticated user."""
    auth_service, _ = await _load_authoritative_user(current_user)
    if (selection.engine_id is None) != (selection.voice_id is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Engine and voice must be selected or cleared together",
        )
    if selection.engine_id is not None:
        from ai_karen_engine.services.voice_runtime import get_voice_runtime

        catalog = await get_voice_runtime().engine_catalog(current_user)
        allowed = any(
            engine["engine_id"] == selection.engine_id
            and any(voice["id"] == selection.voice_id for voice in engine["voices"])
            for engine in catalog["engines"]
        )
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Selected speech engine or voice is not verified and authorized",
            )
    payload = _model_dump(selection)
    updated = await auth_service.update_user_preferences(
        user_id=str(current_user.user_id),
        preferences={"voice": payload},
        merge=True,
    )
    if str(updated.tenant_id or "").strip() != str(current_user.tenant_id).strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Updated user tenant scope is invalid",
        )
    logger.info(
        "settings.voice_updated",
        extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
    )
    return {"status": "success", "voice": payload, "available": bool(selection.engine_id)}


@router.get("/settings/notifications", response_model=NotificationSettings)
async def get_notification_settings(
    current_user: UserData = Depends(get_current_user),
):
    """Return notification preferences for the authenticated user only."""
    _, account = await _load_authoritative_user(current_user)
    payload = _preference_section(
        dict(account.preferences or {}),
        "notifications",
        DEFAULT_NOTIFICATION_SETTINGS,
    )
    try:
        return NotificationSettings(**payload)
    except Exception:
        logger.warning(
            "settings.notifications_invalid_persisted_value",
            extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
        )
        return DEFAULT_NOTIFICATION_SETTINGS


@router.put("/settings/notifications")
async def update_notification_settings(
    settings: NotificationSettings,
    current_user: UserData = Depends(get_current_user),
):
    """Persist notification preferences on the authenticated user's durable record."""
    auth_service, _ = await _load_authoritative_user(current_user)
    payload = _model_dump(settings)
    updated_user = await auth_service.update_user_preferences(
        user_id=str(current_user.user_id),
        preferences={"notifications": payload},
        merge=True,
    )
    if str(updated_user.tenant_id or "").strip() != str(current_user.tenant_id).strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Updated user tenant scope is invalid",
        )

    logger.info(
        "settings.notifications_updated",
        extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
    )
    return {
        "status": "success",
        "message": "Notification settings updated successfully",
        "notifications": payload,
    }


class ModelSelectionSettings(BaseModel):
    """An explicit shared-model routing hint or an explicit Automatic reset."""

    model_config = ConfigDict(extra="forbid")
    provider: str | None = Field(min_length=1, max_length=100)
    model: str | None = Field(min_length=1, max_length=250)
    expected_revision: int = Field(strict=True, ge=0, lt=MAX_MODEL_SELECTION_REVISION)


def _model_selection_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


def _selection_revision(preferences: object) -> int:
    try:
        return model_selection_revision(preferences)
    except AccountPreferenceStateError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account model preference revision is unavailable",
            headers={"Cache-Control": "private, no-store"},
        ) from exc


def _selection_metadata(revision: int) -> dict[str, Any]:
    return {"role": "conversation", "revision": revision, "runtime_authorized": False}


@router.get("/settings/model-selection", dependencies=[Depends(_model_selection_no_store)])
async def get_user_model_selection(current_user: UserData = Depends(get_current_user)):
    """Report saved account preference only, not defaults or execution availability."""
    _, account = await _load_authoritative_user(current_user)
    preferences = account.preferences
    metadata = _selection_metadata(_selection_revision(preferences))
    pair = parse_account_model_selection(preferences)
    if pair is not None:
        return {
            **metadata, "state": "saved", "mode": "custom",
            "model_selection": {"provider": pair[0], "model": pair[1]},
        }
    cleared = {"provider": None, "model": None}
    automatic = isinstance(preferences, dict) and (
        "model_selection" not in preferences or preferences["model_selection"] == cleared
    )
    inherited = preferences is None or automatic
    return {
        **metadata,
        "state": "automatic" if inherited else "invalid",
        "mode": "inherit" if inherited else "invalid",
        "model_selection": cleared,
    }


@router.put("/settings/model-selection", dependencies=[Depends(_model_selection_no_store)])
async def update_user_model_selection(
    selection: ModelSelectionSettings,
    current_user: UserData = Depends(get_current_user_with_session_witness),
):
    """Persist a user's requested shared model, or clear both fields together."""
    auth_service, _ = await _load_authoritative_user(current_user)
    if selection.provider is None and selection.model is None:
        payload = {"provider": None, "model": None}
    else:
        from ai_karen_engine.services.formatting.settings_manager import get_settings_manager

        user_roles = set(getattr(current_user, "roles", None) or [])
        if (
            not (user_roles & {"admin", "super_admin"})
            and not bool(get_settings_manager().get_setting("llm_providers.allow_user_model_switching", True))
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Model switching is disabled by your administrator",
            )
        # Preserve whitespace normalization of the existing write endpoint.
        payload = {
            "provider": selection.provider.strip() if selection.provider is not None else None,
            "model": selection.model.strip() if selection.model is not None else None,
        }
        pair = parse_account_model_selection({"model_selection": payload})
        if pair is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Provider and model must be selected or cleared together",
            )
        provider, model = pair
        from ai_karen_engine.config.llm_provider_config import get_provider_config_manager

        provider_manager = get_provider_config_manager()
        provider_config = provider_manager.get_provider(provider)
        if provider_config is None or not provider_config.enabled:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Provider or model selection is not configured",
            )
        # Explicit catalogs reject invented models. Dynamic local discovery
        # remains the runtime registry's responsibility.
        configured_models = {
            str(item.id).strip()
            for item in (getattr(provider_config, "models", None) or [])
            if str(getattr(item, "id", "")).strip()
        }
        if configured_models:
            default_model = str(getattr(provider_config, "default_model", "") or "").strip()
            if default_model and default_model.lower() != "auto":
                configured_models.add(default_model)
        if configured_models and model not in configured_models:
            endpoint_cfg = getattr(provider_config, "endpoint", None)
            base_url = str(getattr(endpoint_cfg, "base_url", "") or "").strip()
            models_endpoint = str(getattr(endpoint_cfg, "models_endpoint", "") or "").strip()
            discovered_models: set[str] = set()
            if base_url and models_endpoint:
                import asyncio
                from ai_karen_engine.core.model_runtime.provider_execution import (
                    discover_openai_compatible_model_ids,
                )

                try:
                    api_key = (
                        provider_manager.get_api_key(provider)
                        if hasattr(provider_manager, "get_api_key")
                        else None
                    )
                    discovered_models = {
                        str(mid).strip()
                        for mid in await asyncio.to_thread(
                            discover_openai_compatible_model_ids,
                            base_url,
                            api_key=api_key,
                        )
                        if str(mid).strip()
                    }
                except Exception:
                    discovered_models = set()
            if model not in discovered_models:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Model is not in the configured provider catalog",
                )
    try:
        updated_user = await auth_service.update_user_preferences(
            user_id=str(current_user.user_id),
            preferences={"model_selection": payload},
            merge=True,
            expected_tenant_id=str(current_user.tenant_id).strip(),
            expected_model_selection_revision=selection.expected_revision,
            account_preference_context=ChatExecutionContext(
                user_id=str(current_user.user_id), tenant_id=str(current_user.tenant_id),
                request_id=str(uuid4()), authenticated_user=current_user,
            ),
        )
    except AccountPreferenceConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Model preference changed; refresh before saving",
            headers={"Cache-Control": "private, no-store"},
        ) from exc
    except AccountPreferenceScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account scope changed",
            headers={"Cache-Control": "private, no-store"},
        ) from exc
    except AccountPreferenceStateError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account model preference is unavailable",
            headers={"Cache-Control": "private, no-store"},
        ) from exc
    if (
        str(updated_user.id) != str(current_user.user_id)
        or str(updated_user.tenant_id or "").strip() != str(current_user.tenant_id).strip()
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Updated user scope is invalid",
        )
    preferences = updated_user.preferences
    if (
        not isinstance(preferences, dict)
        or preferences.get("model_selection") != payload
        or _selection_revision(preferences) != selection.expected_revision + 1
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account model preference could not be confirmed",
        )
    logger.info(
        "settings.model_selection_updated",
        extra={"user_id": current_user.user_id, "tenant_id": current_user.tenant_id},
    )
    return {
        **_selection_metadata(selection.expected_revision + 1),
        "status": "success",
        "mode": "inherit" if payload["provider"] is None else "custom",
        "model_selection": payload,
    }
