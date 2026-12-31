"""
Production model settings API routes.

These routes back the Karen AI theme "Model" settings tab with persisted
provider selection, encrypted API key storage, and local model discovery.
"""

from __future__ import annotations

import inspect
import os
import re
import asyncio
import uuid
import json
import logging
import time
from dataclasses import replace
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse, urlunparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ai_karen_engine.auth.rbac_middleware import (
    Permission,
    require_permission,
    require_provider_tenant_uuid as _require_model_settings_tenant_uuid,
    is_shared_provider_deployment as _is_multi_tenant_deployment,
    require_shared_provider_mutation as _require_shared_provider_mutation,
)
from ai_karen_engine.services.admin.admin_provider_service import AdminProviderService
from ai_karen_engine.services.account_model_preferences import MAX_MODEL_SELECTION_REVISION, parse_model_selection_pair
from ai_karen_engine.services.workspace_model_preferences import (
    WorkspacePreferenceConflict,
    WorkspacePreferenceStateError,
    workspace_model_preference,
)

from ai_karen_engine.auth.session import get_current_user, get_current_user_with_session_witness
from fastapi.responses import JSONResponse


from ai_karen_engine.config.llm_provider_config import (
    AuthenticationType,
    DEFAULT_OLLAMA_BASE_URL,
    MODEL_SETTINGS_PROVIDER_ORDER,
    OPENAI_COMPATIBLE_PROVIDER_DEFAULTS,
    HERMES_PROXY_PROVIDER_ID,
    HERMES_PROXY_TOKEN_ENV,
    approved_hermes_proxy_base_url,
    approved_workspace_openai_base_url,
    is_workspace_openai_compatible_provider,
    hermes_proxy_configuration_matches,
    ProviderAuthentication,
    ProviderConfig,
    ProviderConfigurationWriteConflict,
    ProviderCredentialConflict,
    custom_provider_secret_name,
    ProviderEndpoint,
    ProviderLimits,
    ProviderModel,
    ProviderType,
    get_provider_config_manager,
    get_provider_execution_spec,
    is_docker,
    resolve_provider_name,
)
from ai_karen_engine.utils.model_identity import MODEL_ID_FIELD_PATTERN, is_valid_model_id
from ai_karen_engine.core.model_runtime.model_discovery_service import (
    get_model_discovery_service,
)
from ai_karen_engine.integrations.providers.ollama_provider import (
    discover_installed_ollama_models,
)
from ai_karen_engine.integrations.llm_registry import get_registry
from ai_karen_engine.services.formatting.settings_manager import get_settings_manager
from ai_karen_engine.config.provider_authentication import (
    AuthenticationStatus,
    get_provider_auth_manager,
)

logger = logging.getLogger(__name__)

from ai_karen_engine.database.models.identity_vault import (
    CredentialCreate,
    CredentialSecretCreate,
    ProviderDefinitionCreate,
    ProviderType as VaultProviderType,
)
from ai_karen_engine.services.identity_vault.credential_vault_service import (
    get_credential_vault_service,
)

from ai_karen_engine.api_routes.models.expression_catalog import router as expression_catalog_router

router = APIRouter(prefix="/settings/model", tags=["model-settings"])
router.include_router(expression_catalog_router)
LEGACY_OLLAMA_IN_STACK_URL = "http://ollama:11434"
OLLAMA_HOST_RUNTIME = "host"
OLLAMA_CONTAINER_RUNTIME = "container"
DEFAULT_OLLAMA_CONTAINER_BASE_URL = "http://ollama:11434"
OLLAMA_RUNTIME_CACHE_TTL_SECONDS = 10.0
_ollama_runtime_status_cache: Dict[str, tuple[float, "RuntimeOptionPayload"]] = {}

PROVIDER_DOC_URLS = {
    "openai": "https://platform.openai.com/docs",
    "gemini": "https://ai.google.dev/gemini-api/docs",
    "anthropic": "https://docs.anthropic.com/en/api/messages",
    "meta": "https://www.llama.com/docs/overview/",
    "deepseek": "https://api-docs.deepseek.com/",
    "azure": "https://learn.microsoft.com/en-us/azure/ai-services/openai/reference",
    "amazon-nova": "https://docs.aws.amazon.com/nova/latest/userguide/getting-started.html",
    "moonshot": "https://platform.moonshot.ai/docs/api-reference",
    "mistral": "https://docs.mistral.ai/",
    "groq": "https://console.groq.com/docs/overview",
    "xai": "https://docs.x.ai/docs/overview",
    "qwen": "https://www.alibabacloud.com/help/en/model-studio/developer-reference/compatibility-of-openai-with-dashscope",
    "zai": "https://docs.z.ai/api-reference/introduction",
    "siliconflow": "https://docs.siliconflow.cn/en/api-reference/chat-completions/chat-completions",
    "together": "https://docs.together.ai/docs/chat-overview",
    "fireworks": "https://docs.fireworks.ai/api-reference/post-chatcompletions",
    "nous": "https://portal.nousresearch.com/api-docs",
    "hermes_proxy": "https://github.com/NousResearch/hermes-agent/blob/main/apps/docs/content/en/user-guide/features/subscription-proxy.md",
    "deepinfra": "https://deepinfra.com/docs/openai_api",
    "huggingface": "https://huggingface.co/docs/api-inference/index",
    "cohere": "https://docs.cohere.com/docs/chat-api",
    "novita": "https://novita.ai/docs/api-reference/model-apis-llm-create-chat-completion",
    "gmi-cloud": "https://docs.gmicloud.ai/",
    "ollama": "https://github.com/ollama/ollama/blob/main/docs/api.md",
}

class ProviderModelPayload(BaseModel):
    id: str
    name: str
    family: str
    capabilities: List[str]
    size_gb: Optional[float] = None
    is_installed: bool = False
    source: Literal["configured_catalog", "local_runtime", "provider_live", "ollama_native"] = "configured_catalog"


class ProviderPayload(BaseModel):
    id: str
    display_name: str
    description: str
    type: str
    provider_type: Optional[str] = None
    icon_name: str
    doc_url: str
    supports_model_discovery: bool
    supports_base_url_override: bool
    default_base_url: Optional[str] = None
    requires_api_key: bool = False
    # Configured scheme, not evidence of a supported authorization flow.
    authentication_type: Optional[AuthenticationType] = None
    api_key_status: str  # missing, configured, masked
    api_key_configured: bool = False
    api_key_env_var: Optional[str] = None
    models: List[ProviderModelPayload]
    selected_model: Optional[str] = None
    base_url: Optional[str] = None
    api_key_header: Optional[str] = "Authorization"
    api_key_prefix: Optional[str] = "Bearer"
    custom_headers: Optional[Dict[str, str]] = None
    runtime_source: Optional[Literal["host", "container"]] = None
    runtime_options: Optional[List[RuntimeOptionPayload]] = None
    is_configured: bool = False
    # Missing observed status is unverified, never healthy by default.
    healthy: bool = False
    # Health state is distinct from whether execution is currently permitted.
    # Unknown means no completed provider probe, not an observed failure.
    health_status: str = "unknown"
    health_last_checked_at: Optional[datetime] = None
    user_selectable: bool = True
    enabled: bool = True
    chat_enabled: bool = True
    chat_model_visibility: Dict[str, bool] = Field(default_factory=dict)
    policy_allowed: bool = True
    policy_rejection_reason: Optional[str] = None
    runtime_engine: Optional[str] = None
    supports_streaming: bool = True
    supports_tools: bool = False
    degraded_reason: Optional[str] = None
    required_config_fields: List[str] = Field(default_factory=list)
    safe_diagnostic_metadata: Dict[str, Any] = Field(default_factory=dict)


class WorkspaceModelPreferenceReceipt(BaseModel):
    role: Literal["conversation"] = "conversation"
    revision: int
    mode: Literal["custom", "inherit", "invalid"]
    model_selection: Dict[str, str | None]
    runtime_authorized: Literal[False] = False


class ModelSettingsResponse(BaseModel):
    workspace_preference: WorkspaceModelPreferenceReceipt
    providers: List[ProviderPayload]
    selected_provider: str
    selected_model: str
    active_provider: str
    active_model: str
    default_provider: str = "builtin_transformers"
    default_model: str = "auto"
    fallback_hierarchy: List[str]
    chat_response_mode: Literal["streaming_first", "auto", "non_streaming"] = "streaming_first"
    allow_user_model_switching: bool = True


class ModelSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_workspace_revision: Optional[int] = Field(
        default=None, strict=True, ge=0, lt=MAX_MODEL_SELECTION_REVISION,
    )
    workspace_mode: Optional[Literal["custom", "inherit"]] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    clear_api_key: bool = False
    api_key_header: Optional[str] = None
    api_key_prefix: Optional[str] = None
    custom_headers: Optional[Dict[str, str]] = None
    runtime_source: Optional[Literal["host", "container"]] = None
    chat_response_mode: Optional[Literal["streaming_first", "auto", "non_streaming"]] = None
    allow_user_model_switching: Optional[bool] = None


class ProviderChatAccessRequest(BaseModel):
    """Workspace administrator's explicit chat picker publication settings."""

    model_config = ConfigDict(extra="forbid")
    provider_enabled: Optional[bool] = None
    chat_enabled: Optional[bool] = None
    model_id: Optional[str] = Field(default=None, min_length=1, max_length=256)
    model_enabled: Optional[bool] = None


class ProviderModelsResponse(BaseModel):
    provider: str
    base_url: Optional[str] = None
    models: List[ProviderModelPayload]
    discovery_status: Literal["ready", "catalog_only", "empty"] = "empty"
    inventory_source: Literal["configured_catalog", "local_runtime", "provider_live", "ollama_native", "mixed", "none"] = "none"
    live_discovery_failed: bool = False
    workspace_inventory_verified: bool = False
    discovered_at: str


class ProviderDeploymentStatus(BaseModel):
    """Operator-owned transport destination, which no UI may redefine."""

    env_var: str
    target: Optional[str] = None
    approved: bool = False
    env_managed: bool = True
    editable: bool = False
    restart_required: bool = True
    compose_hint: str = ""


class ProviderCredentialStatus(BaseModel):
    env_var: str
    present: bool = False
    source: Literal["environment", "managed", "missing"] = "missing"
    editable: bool = False
    detail: str = ""


class ProviderRuntimeStatus(BaseModel):
    enabled: bool = False
    chat_enabled: bool = False
    configured_model_count: int = 0


class ProviderConnectionProbe(BaseModel):
    """Observed reachability of the authorized destination; never inference proof."""

    supported: bool = False
    ran: bool = False
    reachable: bool = False
    authenticated: Optional[bool] = None
    model_count: Optional[int] = None
    latency_ms: Optional[int] = None
    error_code: Optional[str] = None


class ProviderNextAction(BaseModel):
    code: str
    message: str


class ProviderConnectionDiagnostics(BaseModel):
    provider: str
    display_name: str
    ready: bool = False
    deployment: ProviderDeploymentStatus
    credential: ProviderCredentialStatus
    runtime: ProviderRuntimeStatus
    probe: ProviderConnectionProbe
    blockers: List[str] = Field(default_factory=list)
    next_actions: List[ProviderNextAction] = Field(default_factory=list)


class ProviderSettingsValidationRequest(BaseModel):
    provider: str
    model: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None


class ExpressionEngineMetadataUpdate(BaseModel):
    """Only routing preferences belong to shared Expression settings."""

    model_config = ConfigDict(extra="forbid", strict=True)
    preferred_provider: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    preferred_model: str = Field(min_length=1, max_length=255, pattern=MODEL_ID_FIELD_PATTERN)


class ExpressionEngineUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: Optional[bool] = None
    metadata: Optional[ExpressionEngineMetadataUpdate] = None


class ExpressionEngineStatus(BaseModel):
    enabled: bool
    fallback_eligible: bool
    type: str
    metadata: Dict[str, str] = Field(default_factory=dict)


class ExpressionSettingsResponse(BaseModel):
    active_engine: str
    enabled_engines: List[str]
    fallback_order: List[str]
    allow_third_party: bool
    allow_external: bool
    engines: Dict[str, ExpressionEngineStatus]
    can_manage_runtime: bool


class ExpressionSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    active_engine: Optional[str] = Field(default=None, min_length=1, max_length=64)
    enabled_engines: Optional[List[str]] = Field(default=None, max_length=5)
    fallback_order: Optional[List[str]] = Field(default=None, max_length=5)
    allow_third_party: Optional[bool] = None
    allow_external: Optional[bool] = None
    engine_configs: Optional[Dict[str, ExpressionEngineUpdate]] = Field(default=None, max_length=5)


def _project_expression_settings(*, can_manage_runtime: bool) -> Dict[str, Any]:
    from ai_karen_engine.core.expression.settings import ExpressionSettings

    # Use the same configuration normalization as runtime, never the raw
    # configuration dictionary. This is saved configuration, not proof of
    # live engine health, permission or execution on another worker.
    configured = ExpressionSettings.load_from_config(strict=True)
    engines = {}
    for engine_id, cfg in configured.engines.items():
        metadata = cfg.metadata if isinstance(cfg.metadata, dict) else {}
        preferences = {
            key: value for key, limit in (("preferred_provider", 64), ("preferred_model", 255))
            if isinstance((value := metadata.get(key)), str)
            and 0 < len(value) <= limit and value == value.strip()
            and is_valid_model_id(value)
            and "://" not in value
        }
        engines[engine_id] = {
            "enabled": cfg.enabled is True,
            "fallback_eligible": cfg.fallback_eligible is True,
            "type": cfg.type,
            "metadata": preferences,
        }
    return {
        "active_engine": configured.active_engine,
        "enabled_engines": [eid for eid, cfg in engines.items() if cfg["enabled"]],
        # Unregistered entries cannot be attempted by the gateway. Do not
        # advertise them as registered choices or an emergency static engine.
        "fallback_order": [
            eid for eid in configured.engine_fallback_order if eid in engines
        ],
        "allow_third_party": configured.policies.allow_third_party_engines is True,
        "allow_external": configured.policies.allow_external_engines is True,
        "engines": engines,
        "can_manage_runtime": can_manage_runtime,
    }


@router.get("/expression", response_model=ExpressionSettingsResponse)
async def get_expression_settings(
    current_user: Any = Depends(get_current_user),
) -> Dict[str, Any]:
    """Get a bounded, tenant-authenticated view of shared Expression settings."""
    tenant_id = _require_model_settings_tenant_uuid(current_user)
    await _load_tenant_model_settings(tenant_id)
    try:
        await _require_shared_provider_mutation(current_user)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_403_FORBIDDEN:
            raise
        can_manage = False
    else:
        can_manage = True

    try:
        return _project_expression_settings(can_manage_runtime=can_manage)
    except Exception as exc:
        logger.warning("expression_settings_read_failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Expression settings unavailable") from None


@router.put("/expression", response_model=ExpressionSettingsResponse)
async def update_expression_settings(
    request: ExpressionSettingsUpdateRequest,
    current_user: Any = Depends(get_current_user),
) -> Dict[str, Any]:
    """Update shared configuration only under the canonical platform authority."""
    tenant_id = await _require_shared_provider_mutation(current_user)
    await _load_tenant_model_settings(tenant_id)

    from ai_karen_engine.config.config_manager import config_manager, update_config
    from ai_karen_engine.core.expression.settings import ExpressionSettings

    try:
        expr_cfg = deepcopy(config_manager.get_config_value("expression", default={}))
        configured = ExpressionSettings.load_from_config(strict=True)
        known = set(configured.engines)
        requested_ids = (
            ([request.active_engine] if request.active_engine is not None else [])
            + (request.enabled_engines or [])
            + (request.fallback_order or [])
            + list(request.engine_configs or {})
        )
        if any(eid not in known for eid in requested_ids):
            raise HTTPException(status_code=422, detail="Unknown expression engine")
        if any(
            ids is not None and len(set(ids)) != len(ids)
            for ids in (request.enabled_engines, request.fallback_order)
        ):
            raise HTTPException(status_code=422, detail="Duplicate expression engine")

        if request.active_engine is not None:
            expr_cfg["active_engine"] = request.active_engine

        # The runtime reads both the engine flags and enabled_engines. Keep
        # them in agreement for an explicit availability change, otherwise
        # enabled_engines can silently undo a saved toggle.
        enabled_patches = {
            eid: patch.enabled for eid, patch in (request.engine_configs or {}).items()
            if patch.enabled is not None
        }
        if request.enabled_engines is not None and enabled_patches:
            raise HTTPException(status_code=422, detail="Choose one engine availability update")
        if request.enabled_engines is not None or enabled_patches:
            enabled = (
                set(request.enabled_engines) if request.enabled_engines is not None
                else {eid for eid, cfg in configured.engines.items() if cfg.enabled is True}
            )
            for eid, value in enabled_patches.items():
                if value:
                    enabled.add(eid)
                else:
                    enabled.discard(eid)
            current_engines = expr_cfg.setdefault("engines", {})
            for eid in known:
                current_engines.setdefault(eid, {})["enabled"] = eid in enabled
            # Older on-disk configurations may still contain the alias.
            # Keep its availability consistent without reintroducing it in
            # the API or exposing a new retired-engine option.
            if "builtin" in current_engines:
                current_engines["builtin"]["enabled"] = "local" in enabled
            expr_cfg["enabled_engines"] = [eid for eid in configured.engines if eid in enabled]

        if request.fallback_order is not None:
            expr_cfg["fallback_order"] = request.fallback_order

        if request.engine_configs is not None:
            current_engines = expr_cfg.get("engines", {})
            for eid, patch in request.engine_configs.items():
                if (
                    patch.metadata is not None
                    and (
                        (patch.metadata.preferred_provider == "auto" and patch.metadata.preferred_model != "auto")
                        or "://" in patch.metadata.preferred_model
                    )
                ):
                    raise HTTPException(status_code=422, detail="Choose a provider for a specific model")
                updates = patch.model_dump(exclude_unset=True, exclude_none=True)
                existing = current_engines.get(eid, {})
                current_engines[eid] = {**existing, **updates}
                if "metadata" in updates:
                    current_engines[eid]["metadata"] = {
                        **existing.get("metadata", {}), **updates["metadata"]
                    }
            expr_cfg["engines"] = current_engines

        if request.allow_third_party is not None or request.allow_external is not None:
            policies = expr_cfg.get("policies", {})
            if request.allow_third_party is not None:
                policies["allow_third_party"] = request.allow_third_party
            if request.allow_external is not None:
                policies["allow_external"] = request.allow_external
            expr_cfg["policies"] = policies

        update_config({"expression": expr_cfg})
        return _project_expression_settings(can_manage_runtime=True)
    except HTTPException:
        raise
    except Exception as exc:
        # Configuration and exception messages may contain endpoint secrets.
        # Never log or return the submitted or persisted configuration.
        logger.warning("expression_settings_write_failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="Expression settings update unavailable") from None


class ProviderSettingsValidationResponse(BaseModel):
    provider: str
    valid: bool
    message: str
    models_discovered: Optional[int] = None


class OllamaPullRequest(BaseModel):
    model: str
    base_url: Optional[str] = None


class RuntimeOptionPayload(BaseModel):
    source: str
    label: str
    available: bool
    base_url: str
    status: str
    message: str
    setup_command: Optional[str] = None


class CustomProviderTemplate(BaseModel):
    id: str
    display_name: str
    description: str
    default_base_url: Optional[str] = None
    icon_name: str = "openai"
    doc_url: str = "https://platform.openai.com/docs/api-reference"
    supports_model_discovery: bool = True
    supports_base_url_override: bool = True


CUSTOM_PROVIDER_TEMPLATES = [
    CustomProviderTemplate(
        id="ollama",
        display_name="Ollama",
        description="Local Ollama server (OpenAI-compatible endpoint)",
        default_base_url="http://host.docker.internal:11434/v1",
        icon_name="ollama",
    ),
    CustomProviderTemplate(
        id="lm-studio",
        display_name="LM Studio",
        description="LM Studio local server",
        default_base_url="http://localhost:1234/v1",
        icon_name="openai",
    ),
    CustomProviderTemplate(
        id="vllm-openai",
        display_name="vLLM (OpenAI API)",
        description="Remote or local vLLM OpenAI-compatible server",
        icon_name="vllm",
    ),
]



_MODEL_KEY_CREDENTIAL_TYPE = "model_api_key"
_MODEL_KEY_PROVIDER_MARKER = {"managed_for": _MODEL_KEY_CREDENTIAL_TYPE}


class ConsumerModelStorageReceipt(BaseModel):
    provider: str
    storage_enabled: bool
    runtime_authorized: bool = False


class ConsumerModelKeyCreate(BaseModel):
    """Personal credential ingress, with no caller-controlled tenant or endpoint."""

    model_config = ConfigDict(extra="forbid")
    provider: str = Field(min_length=2, max_length=64)
    api_key: SecretStr = Field(repr=False)


class ConsumerModelKeyReceipt(BaseModel):
    id: uuid.UUID
    provider: str
    status: str
    masked_hint: Optional[str] = None
    chat_consent_enabled: bool = False
    chat_consent_model_id: Optional[str] = None
    # Storage or consent is not a grant to run an external model.
    runtime_authorized: bool = False


class ConsumerModelKeyCreationReceipt(ConsumerModelKeyReceipt):
    """One-time, key-scoped model listing observed during credential verification."""

    discovered_model_ids: List[str] = Field(default_factory=list, max_length=200)


class ConsumerModelKeyList(BaseModel):
    credentials: List[ConsumerModelKeyReceipt]
    limit: int
    offset: int


class ConsumerModelChatConsentRequest(BaseModel):
    """One authenticated owner action, with no caller-supplied tenant or key."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool
    model_id: Optional[str] = Field(default=None, max_length=255)


class ConsumerModelChatConsentReceipt(BaseModel):
    credential_id: uuid.UUID
    consent_enabled: bool
    model_id: Optional[str] = None
    # Consent is not RuntimePolicy authorization or external model readiness.
    runtime_authorized: bool = False


def _consumer_key_identity(user: Any) -> tuple[uuid.UUID, str]:
    """Use the authenticated user and tenant from get_current_user only."""
    if not isinstance(user, dict):
        raise HTTPException(status_code=403, detail="Authenticated identity required")
    actor = user.get("user_id")
    if (
        not isinstance(actor, str)
        or not actor
        or actor != actor.strip()
        or len(actor) > 255
    ):
        raise HTTPException(status_code=403, detail="Authenticated owner required")
    try:
        tenant = uuid.UUID(str(user.get("tenant_id") or ""))
    except (TypeError, AttributeError, ValueError):
        raise HTTPException(status_code=403, detail="Explicit UUID tenant required") from None
    return tenant, actor


def _consumer_key_material(secret: SecretStr) -> str:
    key = secret.get_secret_value()
    if (
        not key
        or key != key.strip()
        or len(key.encode("utf-8")) > 4096
        or any(ord(char) < 32 or ord(char) == 127 for char in key)
    ):
        raise HTTPException(status_code=422, detail="Invalid API key format")
    return key


def _eligible_personal_key_provider(provider_name: str) -> tuple[str, ProviderConfig]:
    """One configured-provider policy for admin provisioning and user key writes."""
    canonical = _normalize_provider_id(provider_name)
    provider = get_provider_config_manager().get_provider(canonical)
    if (
        canonical not in MODEL_SETTINGS_PROVIDER_ORDER
        or canonical in {"custom", "fallback", HERMES_PROXY_PROVIDER_ID}
        or provider is None
        or provider.name != canonical
        or not provider.enabled
        or not provider.chat_enabled
        or provider.provider_type not in {ProviderType.EXTERNAL, ProviderType.HYBRID}
        or provider.authentication is None
        or provider.authentication.type != AuthenticationType.API_KEY
    ):
        raise HTTPException(
            status_code=403, detail="Personal credentials not permitted for provider"
        )
    return canonical, provider


def _provisioned_model_key_provider(definition: Any, provider_name: str) -> bool:
    """Recognize only the canonical system-managed tenant provider namespace."""
    return bool(
        definition is not None
        and definition.provider_id == provider_name
        and definition.enabled is True
        and definition.is_system is True
        and str(getattr(definition.provider_type, "value", definition.provider_type))
        == VaultProviderType.API_KEY.value
        and definition.config == _MODEL_KEY_PROVIDER_MARKER
    )


@router.post(
    "/credentials/providers/{provider_id}/provision",
    response_model=ConsumerModelStorageReceipt,
)
async def provision_consumer_model_key_provider(
    provider_id: str,
    current_user: Any = Depends(require_permission(Permission.ADMIN_PROVIDERS_MANAGE)),
) -> ConsumerModelStorageReceipt:
    """Permit personal key storage only after an authorized tenant admin grants it.

    This creates an Identity Vault provider definition only. It does not
    authorize an external model, issue a key, or change chat runtime policy.
    """
    tenant, actor = _consumer_key_identity(current_user)
    canonical, approved = _eligible_personal_key_provider(provider_id)
    vault = get_credential_vault_service()
    try:
        existing = await vault.get_provider(canonical, tenant)
        if existing is None:
            existing = await vault.create_provider(
                ProviderDefinitionCreate(
                    provider_id=canonical,
                    display_name=approved.display_name,
                    provider_type=VaultProviderType.API_KEY,
                    config=dict(_MODEL_KEY_PROVIDER_MARKER),
                    supported_capabilities=["chat"],
                    enabled=True,
                    is_system=True,
                ),
                tenant,
                actor,
            )
    except Exception as exc:
        logger.warning(
            "personal_model_provider_provisioning_unavailable",
            extra={"provider": canonical, "error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Tenant credential provider could not be provisioned"
        ) from None

    if not _provisioned_model_key_provider(existing, canonical):
        raise HTTPException(
            status_code=409,
            detail="Tenant provider definition conflicts with model key storage",
        )
    return ConsumerModelStorageReceipt(
        provider=canonical, storage_enabled=True, runtime_authorized=False
    )


def _consumer_key_receipt(record: Any, provider: str) -> ConsumerModelKeyReceipt:
    """Show saved owner consent distinctly from the unavailable execution grant."""
    metadata = getattr(record, "credential_metadata", None)
    metadata = metadata if isinstance(metadata, dict) else {}
    consent = metadata.get("personal_model_chat_consent")
    selected_model = (
        consent.get("model_id")
        if isinstance(consent, dict) and consent.get("enabled") is True
        else None
    )
    if (
        not isinstance(selected_model, str)
        or not selected_model
        or selected_model != selected_model.strip()
        or selected_model == "auto"
        or len(selected_model) > 255
    ):
        selected_model = None
    return ConsumerModelKeyReceipt(
        id=record.id,
        provider=provider,
        status=str(getattr(record.status, "value", record.status)),
        masked_hint=record.masked_hint,
        chat_consent_enabled=selected_model is not None,
        chat_consent_model_id=selected_model,
        runtime_authorized=False,
    )


def _consumer_vault_error(exc: Exception) -> HTTPException:
    logger.warning(
        "consumer_model_vault_unavailable",
        extra={"error_type": type(exc).__name__},
    )
    return HTTPException(status_code=503, detail="Credential Vault unavailable")


def _personal_credential_no_store(response: Response) -> None:
    """Keep owner-scoped credential metadata out of intermediary caches."""
    response.headers["Cache-Control"] = "private, no-store"


@router.get(
    "/credentials", response_model=ConsumerModelKeyList,
    dependencies=[Depends(_personal_credential_no_store)],
)
async def list_consumer_model_keys(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: Any = Depends(get_current_user),
) -> ConsumerModelKeyList:
    tenant, actor = _consumer_key_identity(current_user)
    vault = get_credential_vault_service()
    try:
        owned = await vault.list_owned_credentials(
            tenant, actor, limit=limit, offset=offset
        )
        providers = await vault.list_providers(tenant, limit=1000)
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    provider_names = {provider.id: provider.provider_id for provider in providers}
    return ConsumerModelKeyList(
        credentials=[
            _consumer_key_receipt(
                record, provider_names.get(record.provider_id, "unavailable")
            )
            for record in owned
        ],
        limit=limit,
        offset=offset,
    )


@router.get("/credentials/chat-connections")
async def list_consumer_chat_connections(
    limit: int = Query(50, ge=1, le=100),
    after: Optional[uuid.UUID] = Query(None),
    current_user: Any = Depends(get_current_user_with_session_witness),
) -> JSONResponse:
    """Read-only personal chat candidates, using the original authenticated principal."""
    from ai_karen_engine.auth.models import UserData
    from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
    from ai_karen_engine.core.runtime.policy.runtime_policy import RuntimePolicyEnforcer

    tenant, actor = _consumer_key_identity(current_user)
    if not isinstance(current_user, UserData):
        raise HTTPException(status_code=403, detail="Verified authentication required")
    if after is not None and after.int == 0:
        raise HTTPException(status_code=422, detail="Invalid connection cursor")
    context = ChatExecutionContext(
        user_id=actor, tenant_id=str(tenant), request_id=str(uuid.uuid4()),
        authenticated_user=current_user,
    )
    try:
        receipt = await RuntimePolicyEnforcer.read_personal_model_connections(
            context=context, limit=limit, after=after,
        )
    except PermissionError:
        raise HTTPException(status_code=403, detail="Personal connections unavailable") from None
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    return JSONResponse(content=receipt, headers={"Cache-Control": "private, no-store"})


@router.get(
    "/credentials/{credential_id}", response_model=ConsumerModelKeyReceipt,
    dependencies=[Depends(_personal_credential_no_store)],
)
async def get_consumer_model_key(
    credential_id: uuid.UUID,
    current_user: Any = Depends(get_current_user),
) -> ConsumerModelKeyReceipt:
    """Read exact owned model-key metadata, independent of list pagination."""
    tenant, actor = _consumer_key_identity(current_user)
    vault = get_credential_vault_service()
    try:
        record = await vault.get_owned_credential(credential_id, tenant, actor)
        if record is not None:
            providers = await vault.list_providers(tenant, limit=1000)
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    if record is None:
        raise HTTPException(status_code=404, detail="Personal credential not found")
    provider_names = {provider.id: provider.provider_id for provider in providers}
    return _consumer_key_receipt(
        record, provider_names.get(record.provider_id, "unavailable")
    )


@router.post(
    "/credentials", response_model=ConsumerModelKeyCreationReceipt, status_code=201,
    dependencies=[Depends(_personal_credential_no_store)],
)
async def create_consumer_model_key(
    payload: ConsumerModelKeyCreate,
    current_user: Any = Depends(get_current_user),
) -> ConsumerModelKeyCreationReceipt:
    tenant, actor = _consumer_key_identity(current_user)
    key = _consumer_key_material(payload.api_key)
    # Reuse the exact provider policy enforced by the admin provisioning route.
    canonical, provider_config = _eligible_personal_key_provider(payload.provider)

    vault = get_credential_vault_service()
    try:
        definition = await vault.get_provider(canonical, tenant)
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    if not _provisioned_model_key_provider(definition, canonical):
        # A similarly named plugin or manually created Vault provider must
        # never authorize consumer model credential storage.
        raise HTTPException(
            status_code=409, detail="Tenant provider credential storage is not enabled"
        )

    try:
        result = await get_provider_auth_manager().validate_candidate_api_key(
            canonical, key
        )
    except Exception as exc:
        logger.warning(
            "consumer_model_key_probe_unavailable",
            extra={"provider": canonical, "error_type": type(exc).__name__},
        )
        raise HTTPException(status_code=503, detail="Provider validation unavailable") from None
    if result.status != AuthenticationStatus.VALID:
        raise HTTPException(
            status_code=422, detail="Provider did not verify the API key; nothing was saved"
        )

    try:
        record = await vault.create_owned_credential(
            CredentialCreate(
                name=f"Personal {canonical} model API key",
                provider_id=definition.id,
                credential_type=_MODEL_KEY_CREDENTIAL_TYPE,
                masked_hint=f"••••{key[-4:]}",
            ),
            [CredentialSecretCreate(secret_type="api_key", encrypted_value=key)],
            tenant,
            actor,
        )
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    # The authentication adapter observed these IDs with this submitted key,
    # not a shared credential. Do not persist or promote them to chat-ready.
    visibility = getattr(provider_config, "chat_model_visibility", None)
    observed = getattr(result, "candidate_model_ids", ())
    discovered = []
    if (
        canonical in OPENAI_COMPATIBLE_PROVIDER_DEFAULTS
        and isinstance(visibility, dict)
        and isinstance(observed, tuple)
    ):
        discovered = list(dict.fromkeys(
            model for model in observed[:200]
            if isinstance(model, str)
            and is_valid_model_id(model)
            and model.casefold() != "auto" and key not in model
            and visibility.get(model, True) is True
        ))
    return ConsumerModelKeyCreationReceipt(
        **_consumer_key_receipt(record, canonical).model_dump(),
        discovered_model_ids=discovered,
    )


@router.post(
    "/credentials/{credential_id}/chat-consent",
    response_model=ConsumerModelChatConsentReceipt,
    dependencies=[Depends(_personal_credential_no_store)],
)
async def set_consumer_model_chat_consent(
    credential_id: uuid.UUID,
    payload: ConsumerModelChatConsentRequest,
    request: Request,
    current_user: Any = Depends(get_current_user),
) -> ConsumerModelChatConsentReceipt:
    """Persist a deliberately selected model for one owned personal key.

    Storage remains separate from RuntimePolicy authorization. The credential
    identifier is a resource locator only; the Vault checks its real owner,
    tenant, purpose, lifecycle and system-managed provider before committing.
    """
    tenant, actor = _consumer_key_identity(current_user)
    if payload.enabled and (
        not payload.model_id
        or payload.model_id != payload.model_id.strip()
        or payload.model_id == "auto"
    ):
        raise HTTPException(
            status_code=422,
            detail="An explicit model is required for personal chat consent",
        )
    correlation_id = str(
        getattr(request.state, "correlation_id", "") or uuid.uuid4()
    )
    try:
        updated = await get_credential_vault_service().set_owned_personal_model_chat_consent(
            credential_id=credential_id,
            tenant_id=tenant,
            user_id=actor,
            model_id=payload.model_id,
            enabled=payload.enabled,
            correlation_id=correlation_id,
        )
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="Invalid personal model consent selection",
        ) from None
    except PermissionError:
        raise HTTPException(
            status_code=409,
            detail="Personal model consent unavailable for this credential",
        ) from None
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    if not updated:
        raise HTTPException(
            status_code=404,
            detail="Personal credential not found",
        )
    return ConsumerModelChatConsentReceipt(
        credential_id=credential_id,
        consent_enabled=payload.enabled,
        model_id=payload.model_id if payload.enabled else None,
        runtime_authorized=False,
    )


@router.post("/credentials/{credential_id}/revoke")
async def revoke_consumer_model_key(
    credential_id: uuid.UUID,
    current_user: Any = Depends(get_current_user),
) -> Dict[str, bool]:
    tenant, actor = _consumer_key_identity(current_user)
    try:
        revoked = await get_credential_vault_service().revoke_owned_credential(
            credential_id, tenant, actor, reason="consumer_request"
        )
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    if not revoked:
        raise HTTPException(status_code=404, detail="Personal credential not found")
    return {"locally_revoked": True, "provider_revocation_verified": False}


@router.delete("/credentials/{credential_id}")
async def delete_consumer_model_key(
    credential_id: uuid.UUID,
    current_user: Any = Depends(get_current_user),
) -> Dict[str, bool]:
    tenant, actor = _consumer_key_identity(current_user)
    try:
        deleted = await get_credential_vault_service().delete_owned_credential(
            credential_id, tenant, actor
        )
    except Exception as exc:
        raise _consumer_vault_error(exc) from None
    if not deleted:
        # The Vault refuses deletion while active references still exist.
        raise HTTPException(
            status_code=409, detail="Credential unavailable or has active bindings"
        )
    return {"locally_deleted": True, "provider_revocation_verified": False}


async def _load_tenant_model_settings(tenant_id: str) -> Dict[str, Any]:
    from ai_karen_engine.database.tenant_manager import (
        ActiveTenantNotFound,
        load_tenant_workspace_model_settings,
    )

    try:
        return await load_tenant_workspace_model_settings(tenant_id)
    except ActiveTenantNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active tenant not found",
        ) from None
    except Exception:
        logger.warning(
            "tenant_workspace_model_settings_read_failed",
            extra={"tenant_id": tenant_id},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tenant model settings storage is unavailable",
        ) from None


async def _build_payload_for_tenant(tenant_model_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if (
        tenant_model_settings
        and "tenant_model_settings" in inspect.signature(build_model_settings_payload).parameters
    ):
        return await build_model_settings_payload(tenant_model_settings=tenant_model_settings)
    return await build_model_settings_payload()


def _workspace_settings_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


@router.get("", response_model=ModelSettingsResponse, dependencies=[Depends(_workspace_settings_no_store)])
async def get_model_settings(
    current_user: Any = Depends(get_current_user),
) -> Dict[str, Any]:
    """Get all model settings including provider details."""
    tenant_id = _require_model_settings_tenant_uuid(current_user)
    tenant_settings = await _load_tenant_model_settings(tenant_id)
    return await _build_payload_for_tenant(tenant_settings)


def _provider_write_conflict(manager: Any, provider_id: str) -> HTTPException:
    # Refresh the manager for the next read; never silently retry a mutation
    # based on a different revision from the one originally submitted.
    try:
        manager.reload_provider_config(provider_id)
    except Exception:
        logger.warning("Provider configuration refresh unavailable")
    return HTTPException(
        status_code=409,
        detail="Provider configuration changed. Refresh settings and review before retrying.",
    )


@router.put("", response_model=ModelSettingsResponse, dependencies=[Depends(_workspace_settings_no_store)])
async def update_model_settings(
    request: ModelSettingsUpdateRequest,
    current_user: Any = Depends(get_current_user_with_session_witness),
) -> Dict[str, Any]:
    """Update primary provider, model, or specific provider settings."""

    # check if user is admin
    roles = (current_user.get("roles", []) if isinstance(current_user, dict) else getattr(current_user, "roles", []))
    if "admin" not in roles and "super_admin" not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required to update model settings",
        )

    tenant_id = _require_model_settings_tenant_uuid(current_user)
    mutates_global_infra = any(
        value is not None
        for value in (
            request.base_url,
            request.runtime_source,
            request.api_key,
            request.api_key_header,
            request.api_key_prefix,
            request.custom_headers,
            request.allow_user_model_switching,
        )
    ) or bool(request.clear_api_key)
    # A missing tenant claim never grants infrastructure mutation authority.
    # Production and multi-tenant deployments require super_admin regardless
    # of whether the authenticated principal carries a tenant UUID.
    mutates_workspace = (
        request.model is not None or request.workspace_mode is not None
        or request.chat_response_mode is not None
    )
    # Validate permissions before rejecting the mixed shape; a tenant-only
    # administrator still cannot request shared infrastructure changes.
    if mutates_global_infra:
        await _require_shared_provider_mutation(current_user)
        if mutates_workspace or request.expected_workspace_revision is not None:
            raise HTTPException(status_code=422, detail="Save workspace and provider connection settings separately")
        # Verify the authenticated tenant actually exists before touching any
        # shared provider, credential or deployment settings owner.
        await _load_tenant_model_settings(tenant_id)
    elif not mutates_workspace or request.expected_workspace_revision is None:
        raise HTTPException(status_code=422, detail="An observed workspace revision and workspace change are required")

    settings = get_settings_manager()
    provider_manager = get_provider_config_manager()

    # Vendor credentials may only be used with their documented endpoint.
    # A custom upstream must be registered under the governed custom-provider
    # workflow, never by redirecting a preconfigured vendor's bearer token.
    if request.provider == "nous" and request.base_url is not None:
        approved = OPENAI_COMPATIBLE_PROVIDER_DEFAULTS["nous"]["base_url"]
        if _discovery_url_key(request.base_url) != _discovery_url_key(approved):
            raise HTTPException(
                status_code=403,
                detail="Nous Portal API credentials require the approved Nous endpoint",
            )

    if _normalize_provider_id(request.provider) == HERMES_PROXY_PROVIDER_ID and (
        request.base_url is not None
        or request.api_key_header is not None
        or request.api_key_prefix is not None
        or request.custom_headers is not None
    ):
        raise HTTPException(status_code=403, detail="Hermes proxy connection is installation-managed")

    # Validate the selected runtime against backend-owned endpoints before
    # persisting any part of this settings update.
    effective_base_url = request.base_url
    if request.runtime_source is not None:
        if _normalize_provider_id(request.provider) != "ollama":
            raise HTTPException(status_code=400, detail="Runtime source is only supported for Ollama")
        options = await _get_ollama_runtime_options()
        option = next((item for item in options if item.source == request.runtime_source), None)
        if option is None or not option.available:
            raise HTTPException(status_code=409, detail="Selected Ollama runtime is unavailable")
        if effective_base_url is None:
            # A source-only change must replace the previous endpoint as well.
            # Resolve it from the same backend-owned, available option.
            effective_base_url = option.base_url
        if _discovery_url_key(effective_base_url, ollama=True) != _discovery_url_key(option.base_url, ollama=True):
            raise HTTPException(status_code=400, detail="Runtime source and endpoint do not match")

    # Workspace defaults are always tenant-owned. A settings request cannot
    # fall back to deployment-global preferences when identity is malformed.
    tenant_updates: Dict[str, Any] = {}
    if mutates_workspace:
        if request.workspace_mode == "inherit":
            if request.provider is not None or request.model is not None:
                raise HTTPException(status_code=422, detail="Inherit mode does not accept a provider or model")
            tenant_updates.update(provider=None, model=None)
        elif request.model is not None or request.workspace_mode == "custom" or request.provider is not None:
            if not request.provider or request.model is None:
                raise HTTPException(status_code=422, detail="Provider and model must be selected together")
            pair = parse_model_selection_pair({
                "provider": _normalize_provider_id(request.provider),
                "model": request.model.strip(),
            })
            if pair is None:
                raise HTTPException(status_code=422, detail="Invalid workspace provider/model pair")
            provider_config = provider_manager.get_provider(pair[0])
            if provider_config is None or not provider_config.enabled:
                raise HTTPException(status_code=422, detail="Workspace provider is not configured or enabled")
            tenant_updates.update(provider=pair[0], model=pair[1])
        if request.chat_response_mode is not None:
            tenant_updates["chat_response_mode"] = request.chat_response_mode

    # Validate provider-owned connection changes before publishing settings
    # aliases or touching credentials. A provider write must not be swallowed.
    # Shared configuration is committed only through its existing owners.
    # Construct companion aliases locally; never expose staged values across
    # the awaited PostgreSQL mutation below.
    auth_changes = {
        field: value for field, value in (
            ("api_key_header", request.api_key_header),
            ("api_key_prefix", request.api_key_prefix),
            ("custom_headers", request.custom_headers),
        ) if value is not None
    }
    companion_updates: Dict[str, Any] = {}
    mutates_provider_connection = any(
        value is not None
        for value in (
            request.base_url,
            request.runtime_source,
            request.api_key,
            request.api_key_header,
            request.api_key_prefix,
            request.custom_headers,
        )
    ) or bool(request.clear_api_key)
    if mutates_global_infra:
        if request.allow_user_model_switching is not None:
            companion_updates["llm_providers.allow_user_model_switching"] = bool(
                request.allow_user_model_switching
            )
    if mutates_provider_connection:
        if not request.provider:
            raise HTTPException(status_code=400, detail="Provider ID is required for connection settings")
        provider_id = _normalize_provider_id(request.provider)
        provider_config = provider_manager.get_provider(provider_id)
        if provider_config is None:
            raise HTTPException(status_code=404, detail="Unknown model provider")
        credential_secret_name = None
        if request.api_key is not None or request.clear_api_key:
            try:
                credential_secret_name = provider_manager.require_mutable_credential(
                    provider_id, api_key=request.api_key, clear=request.clear_api_key,
                )
            except ProviderCredentialConflict as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from None
            except ValueError:
                raise HTTPException(status_code=422, detail="Invalid credential operation") from None
        provider_updates: Dict[str, Any] = {}
        if effective_base_url is not None:
            _discovery_url_key(effective_base_url, ollama=provider_id == "ollama")
            if provider_config.endpoint is None:
                raise HTTPException(status_code=422, detail="Provider has no configurable endpoint")
            endpoint = deepcopy(provider_config.endpoint)
            endpoint.base_url = effective_base_url
            provider_updates["endpoint"] = endpoint
            companion_updates[f"model_providers.{provider_id}.base_url"] = effective_base_url
        if auth_changes:
            if provider_config.authentication is None:
                raise HTTPException(status_code=422, detail="Provider has no configurable authentication")
            authentication = deepcopy(provider_config.authentication)
            for field, value in auth_changes.items():
                setattr(authentication, field, value)
                companion_updates[f"model_providers.{provider_id}.{field}"] = value
            provider_updates["authentication"] = authentication
        if request.runtime_source is not None:
            companion_updates["model_providers.ollama.runtime_source"] = request.runtime_source

        if provider_updates:
            try:
                provider_manager.update_provider(provider_id, provider_updates)
            except ProviderConfigurationWriteConflict:
                raise _provider_write_conflict(provider_manager, provider_id) from None
            except ValueError:
                raise HTTPException(status_code=422, detail="Invalid provider configuration") from None
            except Exception:
                logger.warning("provider_connection_persistence_unavailable")
                raise HTTPException(status_code=503, detail="Provider connection persistence unavailable") from None
            try:
                get_registry().invalidate_provider_cache(provider_id)
            except Exception:
                logger.warning("provider_cache_invalidation_unavailable")

        if credential_secret_name is not None:
            try:
                persisted = provider_manager.mutate_provider_api_key(
                    provider_id, api_key=request.api_key, clear=request.clear_api_key,
                    expected_secret_name=credential_secret_name,
                )
            except ProviderCredentialConflict:
                raise HTTPException(
                    status_code=409,
                    detail="Credential ownership changed. Provider changes may already be committed; refresh before retrying.",
                ) from None
            except Exception:
                persisted = False
            if not persisted:
                raise HTTPException(
                    status_code=503,
                    detail="Credential persistence unavailable. Provider changes may already be committed; refresh before retrying.",
                )
            try:
                get_registry().invalidate_provider_cache(provider_id)
            except Exception:
                logger.warning("provider_cache_invalidation_unavailable")

    if companion_updates and not settings.apply_settings(companion_updates):
        raise HTTPException(
            status_code=503,
            detail="Settings persistence unavailable. Provider changes may already be committed; refresh before retrying.",
        )

    persisted_tenant_settings: Optional[Dict[str, Any]] = None
    if tenant_updates:
        from ai_karen_engine.auth.models import UserData
        from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext
        from ai_karen_engine.database.tenant_manager import save_tenant_workspace_model_settings

        try:
            principal = UserData.ensure(current_user)
            persisted_tenant_settings = await save_tenant_workspace_model_settings(
                tenant_id, tenant_updates,
                expected_revision=request.expected_workspace_revision,
                context=ChatExecutionContext(
                    user_id=principal.user_id, tenant_id=tenant_id,
                    request_id=str(uuid.uuid4()), authenticated_user=principal,
                ),
            )
        except WorkspacePreferenceConflict:
            raise HTTPException(status_code=409, detail="Workspace settings changed; refresh before saving") from None
        except WorkspacePreferenceStateError:
            raise HTTPException(status_code=503, detail="Workspace model preference state is unavailable") from None
        except PermissionError:
            raise HTTPException(status_code=403, detail="Workspace management permission denied") from None
        except LookupError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=("Active tenant not found. Shared provider changes may already be committed; refresh before retrying."
                        if mutates_global_infra else "Active tenant not found"),
            ) from None
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid workspace model preference",
            ) from None
        except Exception:
            logger.warning(
                "tenant_workspace_model_settings_write_failed",
                extra={"tenant_id": tenant_id},
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=("Tenant model settings persistence unavailable. Shared provider changes may already be committed; refresh before retrying."
                        if mutates_global_infra else "Tenant model settings persistence unavailable"),
            ) from None
    # Only connection changes invalidate deployment-wide provider state.
    if mutates_global_infra and request.provider:
        try:
            get_registry().invalidate_provider_cache(_normalize_provider_id(request.provider))
        except: pass

    if persisted_tenant_settings is None:
        persisted_tenant_settings = await _load_tenant_model_settings(tenant_id)
    return await _build_payload_for_tenant(persisted_tenant_settings)


@router.patch("/providers/{provider_id}/chat-access", response_model=ModelSettingsResponse)
async def update_provider_chat_access(
    provider_id: str,
    request: ProviderChatAccessRequest,
    current_user: Any = Depends(require_permission(Permission.ADMIN_PROVIDERS_MANAGE)),
) -> Dict[str, Any]:
    """Publish administrator-approved provider/model choices for chat selection.

    Publication is distinct from provider health, credentials, available
    inventory, and RuntimePolicy. No secret material enters this endpoint.
    """
    tenant_id = await _require_shared_provider_mutation(current_user)
    tenant_settings = await _load_tenant_model_settings(tenant_id)
    normalized_id = _normalize_provider_id(provider_id)
    manager = get_provider_config_manager()
    provider = manager.get_provider(normalized_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown model provider")
    if (request.model_id is None) != (request.model_enabled is None):
        raise HTTPException(status_code=422, detail="Model ID and selection flag are required together")
    if request.provider_enabled is None and request.chat_enabled is None and request.model_id is None:
        raise HTTPException(status_code=422, detail="Choose a provider or model control to update")

    if request.model_id is not None:
        # Only an inventory-backed or registered ID can receive a chat toggle.
        # A client must not populate arbitrary model identifiers via this route.
        known_models = {model.id for model in (provider.models or [])}
        if request.model_id not in known_models:
            if not provider.enabled:
                raise HTTPException(status_code=409, detail="Enable provider before selecting its models")
            try:
                live = await get_provider_models(normalized_id, current_user=current_user)
            except HTTPException as exc:
                raise HTTPException(status_code=409, detail="Model inventory is not verified") from exc
            known_models.update(
                model.id for model in live["models"]
                if model.source in {"provider_live", "local_runtime", "ollama_native"}
            )
            if request.model_id not in known_models:
                raise HTTPException(status_code=422, detail="Model is not in the configured or live inventory")

    try:
        AdminProviderService().persist_chat_controls(
            normalized_id,
            operator_id=(
                current_user.get("user_id") if isinstance(current_user, dict)
                else getattr(current_user, "user_id", None)
            ),
            provider_enabled=request.provider_enabled,
            chat_enabled=request.chat_enabled,
            model_id=request.model_id,
            model_enabled=request.model_enabled,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Unknown model provider") from exc
    except ProviderConfigurationWriteConflict:
        raise _provider_write_conflict(manager, normalized_id) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        logger.warning("Provider chat access persistence unavailable")
        raise HTTPException(status_code=503, detail="Provider chat access persistence unavailable") from exc

    return await _build_payload_for_tenant(tenant_settings)


@router.get("/providers/{provider_id}/models", response_model=ProviderModelsResponse)
async def get_provider_models(
    provider_id: str,
    base_url: Optional[str] = None,
    current_user: Any = Depends(get_current_user),
) -> Dict[str, Any]:
    """List models from the selected, authorized provider endpoint.

    Local Ollama installations are authoritative for Ollama's inventory.
    A configured/default model is not evidence that its weights are installed.
    """
    normalized_id = _normalize_provider_id(provider_id)
    provider_manager = get_provider_config_manager()
    provider = provider_manager.get_provider(normalized_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown model provider")
    if not provider.enabled:
        raise HTTPException(status_code=409, detail="Model provider is disabled")

    # Legacy JSON aliases are compatibility evidence, never independent
    # destination authority. Only the provider owner and the existing
    # backend-owned Ollama preview options authorize discovery destinations.
    override = _get_provider_override(normalized_id)
    saved_endpoint = override.get("base_url")
    configured_endpoint = provider.endpoint.base_url if provider.endpoint else None
    is_ollama = normalized_id == "ollama"
    gateway = normalized_id == HERMES_PROXY_PROVIDER_ID
    governed_vendor = is_workspace_openai_compatible_provider(normalized_id)
    target_url = base_url or configured_endpoint
    if gateway and (
        not hermes_proxy_configuration_matches(provider)
        or not provider_manager.get_api_key(normalized_id)
    ):
        raise HTTPException(status_code=409, detail="Hermes proxy connection is unavailable")
    if governed_vendor:
        approved = approved_workspace_openai_base_url(normalized_id)
        if (
            not approved or not target_url or not configured_endpoint
            or _discovery_url_key(target_url) != _discovery_url_key(approved)
            or _discovery_url_key(configured_endpoint) != _discovery_url_key(approved)
            or (
                saved_endpoint
                and _discovery_url_key(saved_endpoint) != _discovery_url_key(approved)
            )
        ):
            raise HTTPException(
                status_code=403,
                detail="Vendor model discovery requires the approved endpoint",
            )
    elif not base_url and saved_endpoint and (
        not configured_endpoint
        or _discovery_url_key(saved_endpoint, ollama=is_ollama)
        != _discovery_url_key(configured_endpoint, ollama=is_ollama)
    ):
        # Do not silently switch the default inventory while a legacy
        # consumer may still use the conflicting endpoint.
        raise HTTPException(
            status_code=409,
            detail="Provider connection settings disagree. Refresh settings before discovery.",
        )

    allowed_endpoints = {configured_endpoint} if configured_endpoint else set()
    if is_ollama and base_url:
        ollama_options = await _get_ollama_runtime_options()
        allowed_endpoints.update(option.base_url for option in ollama_options)

    if base_url:
        requested_key = _discovery_url_key(base_url, ollama=normalized_id == "ollama")
        authorized_keys = {
            _discovery_url_key(value, ollama=normalized_id == "ollama")
            for value in allowed_endpoints
        }
        if requested_key not in authorized_keys:
            raise HTTPException(
                status_code=403,
                detail="Model discovery requires a configured provider endpoint",
            )

    if gateway:
        target_url = configured_endpoint

    # A configured catalog entry is not evidence of provider discovery.
    live_discovery_failed = False
    workspace_inventory_verified = False
    by_id: Dict[str, ProviderModelPayload] = {
        model.id: ProviderModelPayload(
            id=model.id,
            name=model.name,
            family=model.family or "unknown",
            capabilities=list(model.capabilities or []),
            is_installed=False,
        )
        for model in (() if gateway else (provider.models or []))
    }

    # Ollama's native model inventory is the source of truth. A failure must
    # be visible instead of silently replacing the inventory with defaults.
    if normalized_id == "ollama":
        if not target_url:
            raise HTTPException(status_code=503, detail="Ollama endpoint is not configured")
        def require_current_inventory_config() -> None:
            current = provider_manager.get_provider(normalized_id)
            current_url = current.endpoint.base_url if current and current.endpoint else None
            if (
                current is not provider or not current.enabled
                or current_url != configured_endpoint
                or (
                    not base_url
                    and _get_provider_override(normalized_id).get("base_url") != saved_endpoint
                )
            ):
                raise HTTPException(status_code=409, detail="Provider configuration changed during discovery")

        require_current_inventory_config()
        try:
            names = await discover_installed_ollama_models(target_url)
        except Exception as exc:
            logger.warning("Ollama model discovery unavailable", exc_info=True)
            raise HTTPException(
                status_code=503, detail="Unable to retrieve installed Ollama models"
            ) from exc
        require_current_inventory_config()
        # Optional native residency is collected only during this existing
        # authenticated, authorized discovery journey. No hot-path chat probe.
        try:
            from ai_karen_engine.core.expression.settings import get_expression_settings

            if get_expression_settings().policies.adaptive_timeout_enabled is True:
                from ai_karen_engine.core.model_runtime.provider_registry_service import (
                    get_provider_registry_service,
                )

                tenant, actor = _consumer_key_identity(current_user)
                await asyncio.to_thread(
                    get_provider_registry_service().refresh_workload_residency,
                    tenant_id=str(tenant), user_id=actor,
                    authorized_discovery_url=target_url,
                )
        except Exception as exc:
            # Optional evidence must not change installed inventory success.
            logger.debug(
                "ollama_workload_residency_unavailable",
                extra={"error_type": type(exc).__name__},
            )
        require_current_inventory_config()
        # A provider's configured default must not masquerade as an installed
        # model when its native API reports no matching model.
        by_id = {
            name: ProviderModelPayload(
                id=name,
                name=name,
                family="ollama",
                capabilities=[],
                is_installed=True,
                source="ollama_native",
            )
            for name in names
        }
    else:
        try:
            discovered = (
                [] if gateway else await get_model_discovery_service().get_models_async(runtime=normalized_id)
            )
            for item in discovered:
                by_id[item.model_id] = ProviderModelPayload(
                    id=item.model_id,
                    name=item.display_name or item.name,
                    family=item.model_type or "unknown",
                    capabilities=list(item.capabilities),
                    size_gb=float(item.size_bytes / (1024 ** 3))
                    if item.size_bytes else None,
                    is_installed=bool(item.weights_present),
                    source="local_runtime",
                )
        except Exception:
            live_discovery_failed = True
            logger.warning("Local model discovery unavailable for %s", normalized_id, exc_info=True)

        if target_url and provider.provider_type in {ProviderType.REMOTE, ProviderType.HYBRID, ProviderType.CUSTOM}:
            from ai_karen_engine.core.model_runtime.provider_execution import (
                discover_openai_compatible_model_ids,
                discover_hermes_proxy_model_ids,
            )
            from ai_karen_engine.core.model_runtime.provider_registry_service import (
                get_provider_registry_service,
            )
            from ai_karen_engine.core.model_runtime.runtime_engine import EndpointKind

            try:
                api_key = provider_manager.get_api_key(provider.name)
                if gateway and not api_key:
                    raise RuntimeError("hermes_proxy_credential_unavailable")
                registry = None
                endpoint = None
                registration = None
                if governed_vendor and api_key:
                    registry = get_provider_registry_service()
                    endpoint = registry.get_provider_endpoint(normalized_id)
                    if (
                        endpoint is None
                        or endpoint.kind != EndpointKind.CLOUD_PROVIDER
                        or endpoint.tenant_scoped is not True
                        or not endpoint.base_url
                        or _discovery_url_key(endpoint.base_url) != _discovery_url_key(target_url)
                    ):
                        raise RuntimeError("workspace_inventory_endpoint_unverified")
                    registration = registry.capture_endpoint_registration(endpoint)
                    if registration is None:
                        raise RuntimeError("workspace_inventory_registration_unverified")

                live_models = await asyncio.to_thread(
                    discover_hermes_proxy_model_ids if gateway else discover_openai_compatible_model_ids,
                    target_url, api_key=api_key,
                )
                if registry is not None:
                    # Request-local connection evidence, never shared health.
                    current_provider = provider_manager.get_provider(normalized_id)
                    current_override = _get_provider_override(normalized_id)
                    if (
                        current_provider is None or not current_provider.enabled
                        or not current_provider.endpoint
                        or _discovery_url_key(current_provider.endpoint.base_url)
                        != _discovery_url_key(target_url)
                        or current_override.get("base_url") != saved_endpoint
                        or provider_manager.get_api_key(provider.name) != api_key
                        or registry.capture_endpoint_registration(endpoint) is not registration
                    ):
                        raise RuntimeError("workspace_inventory_observation_superseded")
                    workspace_inventory_verified = True

                for name in live_models:
                    by_id[name] = ProviderModelPayload(
                        id=name, name=name, family=normalized_id,
                        capabilities=[], is_installed=False, source="provider_live",
                    )
            except Exception as exc:
                live_discovery_failed = True
                logger.warning(
                    "remote_model_discovery_unavailable",
                    extra={"provider": normalized_id, "error_type": type(exc).__name__},
                )

    sources = {model.source for model in by_id.values()}
    if normalized_id == "ollama":
        inventory_source = "ollama_native"
        discovery_status = "ready" if by_id else "empty"
    else:
        live_sources = sources - {"configured_catalog"}
        discovery_status = (
            "ready" if live_sources else "catalog_only" if by_id else "empty"
        )
        inventory_source = (
            "mixed" if len(sources) > 1
            else next(iter(sources)) if sources else "none"
        )

    return {
        "provider": normalized_id,
        "base_url": target_url,
        "models": list(by_id.values()),
        "discovery_status": discovery_status,
        "inventory_source": inventory_source,
        "live_discovery_failed": live_discovery_failed,
        "workspace_inventory_verified": workspace_inventory_verified,
        "discovered_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get(
    "/providers/{provider_id}/connection-diagnostics",
    response_model=ProviderConnectionDiagnostics,
)
async def get_provider_connection_diagnostics(
    provider_id: str,
    probe: bool = False,
    current_user: Any = Depends(require_permission(Permission.ADMIN_PROVIDERS_MANAGE)),
) -> Dict[str, Any]:
    """Explain why a shared provider is not usable, without returning a secret.

    The transport destination stays deployment-owned: it is read from the
    operator's environment and never accepted from the request, so this route
    cannot be used to redirect a gateway token at an arbitrary host. Credential
    presence is reported as a boolean; the value never leaves the process.
    """
    normalized_id = _normalize_provider_id(provider_id)
    manager = get_provider_config_manager()
    provider = manager.get_provider(normalized_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown model provider")
    if normalized_id != HERMES_PROXY_PROVIDER_ID:
        raise HTTPException(
            status_code=404,
            detail="Connection diagnostics are available for the Hermes proxy only",
        )

    approved = approved_hermes_proxy_base_url()
    compose_hint = (
        "KARI_HERMES_PROXY_BASE_URL=http://host.docker.internal:8645/v1\n"
        "# start the proxy on the host: hermes proxy start --provider nous --host 0.0.0.0 --port 8645\n"
        "# then apply it: docker compose up -d api"
    )
    deployment = ProviderDeploymentStatus(
        env_var="KARI_HERMES_PROXY_BASE_URL",
        # Only the approved operator destination is usable; a rejected value is
        # reported as absent rather than echoed back as if it were configured.
        target=approved,
        approved=approved is not None,
        env_managed=True,
        compose_hint=compose_hint,
    )

    env_token = os.getenv(HERMES_PROXY_TOKEN_ENV)
    mutable_secret = manager.credential_secret_name(normalized_id)
    if env_token:
        credential = ProviderCredentialStatus(
            env_var=HERMES_PROXY_TOKEN_ENV,
            present=True,
            source="environment",
            editable=False,
            detail="Supplied by the deployment; remove it from the environment to manage it here.",
        )
    elif manager.get_api_key(normalized_id):
        credential = ProviderCredentialStatus(
            env_var=HERMES_PROXY_TOKEN_ENV,
            present=True,
            source="managed",
            editable=mutable_secret == HERMES_PROXY_TOKEN_ENV,
            detail="Stored in the encrypted credential store.",
        )
    else:
        credential = ProviderCredentialStatus(
            env_var=HERMES_PROXY_TOKEN_ENV,
            present=False,
            source="missing",
            editable=mutable_secret == HERMES_PROXY_TOKEN_ENV,
            detail="Paste the token printed by `hermes proxy start` in the field below.",
        )

    runtime = ProviderRuntimeStatus(
        enabled=bool(provider.enabled),
        chat_enabled=bool(getattr(provider, "chat_enabled", False)),
        configured_model_count=len(provider.models or []),
    )

    connection_probe = ProviderConnectionProbe(supported=True)
    if probe:
        api_key = manager.get_api_key(normalized_id)
        if approved is None:
            connection_probe.ran = True
            connection_probe.error_code = "deployment_target_not_approved"
        elif not api_key:
            connection_probe.ran = True
            connection_probe.error_code = "credential_missing"
        else:
            from ai_karen_engine.core.model_runtime.provider_execution import (
                ProviderExecutionError,
                discover_hermes_proxy_model_ids,
            )

            started = time.monotonic()
            try:
                live = await asyncio.to_thread(
                    discover_hermes_proxy_model_ids, approved, api_key=api_key,
                )
            except ProviderExecutionError as exc:
                connection_probe.ran = True
                code = str(exc)
                if code == "hermes_proxy_authentication_unverified":
                    connection_probe.reachable = True
                    connection_probe.authenticated = False
                    connection_probe.error_code = "authentication_rejected"
                elif code == "hermes_proxy_inventory_invalid_model":
                    connection_probe.reachable = True
                    connection_probe.authenticated = True
                    connection_probe.error_code = "inventory_invalid"
                else:
                    connection_probe.error_code = "connection_not_configured"
            except Exception as exc:  # noqa: BLE001 - classified, never re-raised
                connection_probe.ran = True
                connection_probe.error_code = "endpoint_unreachable"
                logger.warning(
                    "hermes_proxy_diagnostic_probe_failed",
                    extra={"error_type": type(exc).__name__},
                )
            else:
                connection_probe.ran = True
                connection_probe.reachable = True
                connection_probe.authenticated = True
                connection_probe.model_count = len(live)
            connection_probe.latency_ms = int((time.monotonic() - started) * 1000)

    blockers: List[str] = []
    next_actions: List[ProviderNextAction] = []
    if not deployment.approved:
        blockers.append("deployment_target_not_approved")
        next_actions.append(
            ProviderNextAction(
                code="set_deployment_target",
                message=(
                    "Set KARI_HERMES_PROXY_BASE_URL to an approved /v1 target on loopback or a "
                    "local host-gateway alias, then apply the API service environment."
                ),
            )
        )
    if not credential.present:
        blockers.append("credential_missing")
        next_actions.append(
            ProviderNextAction(
                code="store_token",
                message="Save the Hermes proxy token in this panel; it is stored encrypted.",
            )
        )
    if not runtime.enabled:
        blockers.append("provider_disabled")
        next_actions.append(
            ProviderNextAction(code="enable_provider", message="Enable provider runtime.")
        )
    if not runtime.chat_enabled:
        blockers.append("chat_publication_disabled")
        next_actions.append(
            ProviderNextAction(
                code="enable_chat_publication",
                message="Offer verified provider models in chat.",
            )
        )
    if connection_probe.ran:
        if connection_probe.error_code == "endpoint_unreachable":
            blockers.append("endpoint_unreachable")
            next_actions.append(
                ProviderNextAction(
                    code="start_proxy",
                    message=(
                        "Start the proxy where the API container can reach it: "
                        "hermes proxy start --provider nous --host 0.0.0.0 --port 8645."
                    ),
                )
            )
        elif connection_probe.error_code == "authentication_rejected":
            blockers.append("authentication_rejected")
            next_actions.append(
                ProviderNextAction(
                    code="rotate_token",
                    message="The proxy rejected this token. Re-copy the current proxy token.",
                )
            )
        elif connection_probe.error_code in {"inventory_invalid", "connection_not_configured"}:
            blockers.append(connection_probe.error_code or "inventory_invalid")
        elif connection_probe.model_count == 0:
            blockers.append("no_models")
            next_actions.append(
                ProviderNextAction(
                    code="check_subscription",
                    message="The proxy returned an empty inventory; check the upstream subscription.",
                )
            )

    return {
        "provider": normalized_id,
        "display_name": provider.display_name,
        "ready": not blockers,
        "deployment": deployment.model_dump(),
        "credential": credential.model_dump(),
        "runtime": runtime.model_dump(),
        "probe": connection_probe.model_dump(),
        "blockers": blockers,
        "next_actions": [action.model_dump() for action in next_actions],
    }


@router.post("/validate")
async def validate_provider_settings(
    request: ProviderSettingsValidationRequest,
    current_user: Any = Depends(get_current_user),
) -> Dict[str, Any]:
    """Verify a candidate API key against the configured provider, not a catalog.

    This is an administrator-managed workspace setting. A model listing, saved
    key or merely nonempty input cannot establish authenticated access.
    """
    roles = (
        current_user.get("roles", [])
        if isinstance(current_user, dict)
        else getattr(current_user, "roles", [])
    )
    if "admin" not in roles and "super_admin" not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required to validate workspace credentials",
        )

    provider_id = _normalize_provider_id(request.provider)
    unverified = {
        "valid": False,
        "status": "unverified",
        "message": "Provider credential could not be verified",
        "models_discovered": 0,
    }
    try:
        provider = get_provider_config_manager().get_provider(provider_id)
        if provider is None or not provider.enabled:
            return {**unverified, "message": "Provider is unavailable"}
        if provider.authentication.type != AuthenticationType.API_KEY:
            return {
                **unverified,
                "status": "not_required",
                "message": "This provider does not require an API key",
            }
        if not request.api_key or not request.api_key.strip():
            return {**unverified, "message": "Enter an API key to verify"}

        # Do not let submitted key material follow a user-provided base URL.
        # The auth adapter probes only the endpoint already in provider config.
        if request.base_url is not None:
            if not provider.endpoint:
                return unverified
            if _discovery_url_key(request.base_url) != _discovery_url_key(
                provider.endpoint.base_url
            ):
                return {
                    **unverified,
                    "message": "The endpoint must be configured before validating credentials",
                }

        result = await get_provider_auth_manager().validate_candidate_api_key(
            provider_id, request.api_key
        )
        verified = result.status == AuthenticationStatus.VALID
        if verified:
            return {
                "valid": True,
                "status": "verified",
                "message": "Provider authenticated the submitted API key",
                "models_discovered": 0,
            }
        if result.status in {
            AuthenticationStatus.INVALID,
            AuthenticationStatus.INSUFFICIENT_PERMISSIONS,
        }:
            state = "invalid"
            message = "Provider rejected this credential"
        elif result.status == AuthenticationStatus.RATE_LIMITED:
            state = "unverified"
            message = "Provider rate limit prevented verification"
        else:
            state = "unverified"
            message = "Provider verification is unavailable"
        return {**unverified, "status": state, "message": message}
    except HTTPException:
        # Malformed client URLs must never be used for a candidate probe.
        return {**unverified, "message": "Invalid provider validation endpoint"}
    except Exception as exc:
        # Exception strings can contain keys, authorization headers or URLs.
        logger.warning(
            "provider_credential_validation_failed",
            extra={"provider": provider_id, "error_type": type(exc).__name__},
        )
        return unverified


async def build_model_settings_payload(
    tenant_model_settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build the canonical ModelSettingsResponse dictionary."""
    settings = get_settings_manager()
    provider_manager = get_provider_config_manager()
    discovery_service = get_model_discovery_service()
    tenant_ws = tenant_model_settings if isinstance(tenant_model_settings, dict) else {}
    tenant_provider_models = (
        tenant_ws.get("provider_models")
        if isinstance(tenant_ws.get("provider_models"), dict)
        else {}
    )

    # Health has one runtime owner. Never instantiate the retired config-side
    # health manager just to build a consumer settings payload.
    from ai_karen_engine.core.model_runtime.provider_registry_service import (
        get_provider_registry_service,
    )

    canonical_registry = get_provider_registry_service()
    health_monitor = canonical_registry.health_monitor

    all_providers = provider_manager.list_providers()
    workspace_preference = workspace_model_preference(tenant_ws)
    workspace_pair = workspace_preference["model_selection"]
    application_pair = parse_model_selection_pair({
        "provider": settings.get_setting("provider"), "model": settings.get_setting("model"),
    })
    if workspace_preference["mode"] == "custom":
        active_provider_id = _normalize_provider_id(workspace_pair["provider"])
        active_model = workspace_pair["model"]
    elif application_pair is not None:
        active_provider_id = _normalize_provider_id(application_pair[0])
        active_model = application_pair[1]
    else:
        # The deployment provider can still be displayed with Automatic;
        # never combine a workspace fragment with a deployment model.
        active_provider_id = _normalize_provider_id(settings.get_setting("provider")) or "builtin_transformers"
        active_model = "auto"

    providers_payload = []
    for provider in all_providers:
        # 1. Start with known models from provider configuration
        p_models = []
        for m in (() if provider.name == HERMES_PROXY_PROVIDER_ID else (provider.models or [])):
             p_models.append(ProviderModelPayload(
                id=m.id,
                name=m.name,
                family=m.family or "unknown",
                capabilities=list(m.capabilities or []),
                is_installed=False
            ))

        # 2. Add models from discovery service if applicable
        discovery_error = None
        discovery_models = []

        try:
            discovery_models = (
                [] if provider.name == HERMES_PROXY_PROVIDER_ID
                else await discovery_service.get_models_async(runtime=provider.name)
            )
        except Exception as e:
            logger.warning(
                f"Model discovery failed for provider {provider.name}: {e}",
                exc_info=True
            )
            discovery_error = str(e)
            # Continue with empty models from discovery

        for dm in discovery_models:
            if not any(m.id == dm.model_id for m in p_models):
                p_models.append(ProviderModelPayload(
                    id=dm.model_id,
                    name=dm.display_name or dm.name,
                    family=dm.model_type or "unknown",
                    capabilities=list(dm.capabilities),
                    size_gb=float(dm.size_bytes / (1024**3)) if dm.size_bytes else None,
                    is_installed=bool(dm.weights_present),
                    source="local_runtime",
                ))

        # Project connection fields from the provider owner, not obsolete aliases.
        legacy_override = _get_provider_override(provider.name)
        override = _project_provider_settings(provider, legacy_override)
        
        # Capture the actual inference destination and registry generation before
        # the asynchronous runtime-option probes. A configured alias alone is
        # not evidence that the selected option is the inference server.
        runtime_options = None
        ollama_probe_published = False
        selected_option = None
        if provider.name == "ollama":
            from ai_karen_engine.core.model_runtime.provider_execution import (
                _resolve_base_url,
            )

            endpoint = None
            registration = None
            wire_url = None
            if provider.enabled:
                try:
                    endpoint = canonical_registry.get_provider_endpoint(
                        canonical_registry.canonicalize_provider_id(provider.name)
                    )
                    if endpoint is not None:
                        wire_url = _resolve_base_url(endpoint)
                        if wire_url:
                            registration = canonical_registry.capture_endpoint_health_registration(
                                endpoint, wire_base_url=wire_url,
                            )
                except Exception:
                    logger.warning("ollama_probe_registration_unavailable")
            runtime_options = await _get_ollama_runtime_options()
            selected_option = _match_ollama_runtime_option(override.get("base_url"), runtime_options)
            selected_source = selected_option.source if selected_option is not None else None
            override["runtime_source"] = selected_source
            try:
                current_provider = provider_manager.get_provider(provider.name)
                current_legacy_override = _get_provider_override(provider.name)
                current_override = (
                    _project_provider_settings(current_provider, current_legacy_override)
                    if current_provider is not None else {}
                )
                if (
                    endpoint is not None and registration is not None
                    and wire_url and selected_option is not None
                    and current_provider is not None and current_provider.enabled
                    and current_override.get("base_url") == override.get("base_url")
                    # Until remaining alias consumers migrate, disagreement is
                    # not evidence that the selected execution target is healthy.
                    and current_legacy_override.get("base_url") == legacy_override.get("base_url")
                    and current_legacy_override.get("runtime_source") == legacy_override.get("runtime_source")
                    and (
                        not legacy_override.get("base_url")
                        or _discovery_url_key(legacy_override["base_url"], ollama=True)
                        == _discovery_url_key(wire_url, ollama=True)
                    )
                    and _resolve_base_url(endpoint) == wire_url
                    and _discovery_url_key(selected_option.base_url, ollama=True)
                    == _discovery_url_key(wire_url, ollama=True)
                    and (
                        not override.get("base_url")
                        or _discovery_url_key(override["base_url"], ollama=True)
                        == _discovery_url_key(wire_url, ollama=True)
                    )
                ):
                    ollama_probe_published = canonical_registry.publish_endpoint_health(
                        endpoint, registration, is_healthy=bool(selected_option.available),
                        response_time=None, wire_base_url=wire_url,
                    )
            except Exception:
                logger.warning("ollama_probe_health_publication_unavailable")

        api_key_status = _get_api_key_status(provider.name, provider)

        # Read the registry-owned observed health record by canonical ID.
        # Registration and configured keys never stand in for a successful
        # provider probe. This projection cannot grant RuntimePolicy access.
        canonical_provider_id = (
            canonical_registry.canonicalize_provider_id(provider.name)
            or provider.name
        )
        health_info = health_monitor.get_provider_health(canonical_provider_id)
        health_status = health_info.health_status.value
        health_last_checked_at = (
            health_info.last_checked_at
            if health_status != "unknown" else None
        )
        is_configured = api_key_status in ["configured", "not_required"]
        # Observed endpoint health does not override credential/configuration
        # eligibility. Keep these independent facts visible to the consumer.
        healthy = health_status == "healthy" and is_configured
        degraded_reason = (
            "provider_not_configured" if not is_configured
            else "provider_health_unverified" if health_status == "unknown"
            else "provider_health_degraded" if health_status == "degraded"
            else "provider_health_unavailable" if health_status in {"unhealthy", "unavailable"}
            else None
        )
        # The subscription proxy has no shared health probe by design: its
        # connectivity evidence is the authenticated inventory read owned by
        # /providers/{id}/connection-diagnostics. Reporting "health unverified"
        # here would contradict that panel and read as a fault.
        if (
            provider.name == HERMES_PROXY_PROVIDER_ID
            and is_configured
            and health_status == "unknown"
        ):
            degraded_reason = None
        if not provider.enabled:
            health_status = "unavailable"
            healthy = False
            degraded_reason = "Provider disabled"
            
        # An unrelated or superseded option must not certify the selected
        # installation, even if the alias has an earlier healthy observation.
        if provider.name == "ollama" and provider.enabled:
            if not ollama_probe_published:
                healthy = False
                health_status = "unknown"
                health_last_checked_at = None
                degraded_reason = "Ollama selected endpoint health unverified"
            if (
                (ollama_probe_published or not override.get("base_url"))
                and (selected_option is None or not selected_option.available)
            ):
                is_configured = False
                healthy = False
                degraded_reason = "Selected Ollama runtime is unavailable"
                health_status = "unavailable"

        # Required config fields
        required_fields = []
        if provider.authentication and provider.authentication.type == AuthenticationType.API_KEY:
            required_fields.append("api_key")
        if _supports_base_url_override(provider):
            required_fields.append("base_url")

        execution_spec = get_provider_execution_spec(provider.name) or {}
        runtime_engine = str(
            execution_spec.get("runtime_engine")
            or provider.name.replace("builtin_", "")
        )
        if provider.name == "custom":
            runtime_engine = "openai_compatible"

        providers_payload.append(ProviderPayload(
            id=provider.name,
            display_name=provider.display_name,
            description=provider.description,
            type=provider.provider_type.value,
            provider_type=provider.provider_type.value,
            icon_name=provider.name if provider.name in {"openai", "gemini", "anthropic", "meta", "huggingface", "vllm", "ollama"} else "openai",
            doc_url=PROVIDER_DOC_URLS.get(provider.name, ""),
            supports_model_discovery=bool(execution_spec.get("supports_model_discovery")),
            supports_base_url_override=_supports_base_url_override(provider),
            default_base_url=provider.endpoint.base_url if provider.endpoint else None,
            requires_api_key=bool(provider.authentication and provider.authentication.type == AuthenticationType.API_KEY),
            authentication_type=provider.authentication.type if provider.authentication else None,
            api_key_status=api_key_status,
            api_key_configured=api_key_status == "configured",
            api_key_env_var=provider.authentication.api_key_env_var if provider.authentication else None,
            models=p_models,
            selected_model=_normalize_selected_model_for_provider(
                provider.name,
                tenant_provider_models.get(provider.name)
                or override.get("last_model")
                or provider.default_model,
            ),
            base_url=override.get("base_url"),
            api_key_header=str(override.get("api_key_header", provider.authentication.api_key_header if provider.authentication else "Authorization")),
            api_key_prefix=str(override.get("api_key_prefix", provider.authentication.api_key_prefix if provider.authentication else "Bearer")),
            custom_headers=override.get("custom_headers"),
            runtime_options=runtime_options,
            runtime_source=override.get("runtime_source") if provider.name == "ollama" else None,
            is_configured=is_configured,
            healthy=healthy,
            health_status=health_status,
            health_last_checked_at=health_last_checked_at,
            user_selectable=bool(provider.priority > 0),
            enabled=bool(provider.enabled),
            chat_enabled=bool(getattr(provider, 'chat_enabled', True)),
            chat_model_visibility=dict(getattr(provider, 'chat_model_visibility', {}) or {}),
            policy_allowed=True,
            policy_rejection_reason=None,
            runtime_engine=runtime_engine,
            supports_streaming=bool(provider.capabilities and "streaming" in provider.capabilities),
            supports_tools=bool(provider.capabilities and "tool_use" in provider.capabilities),
            degraded_reason=degraded_reason,
            required_config_fields=required_fields,
            safe_diagnostic_metadata={
                "connection_target": override.get("base_url") or (provider.endpoint.base_url if provider.endpoint else "internal"),
                "is_docker": is_docker(),
                "execution_family": execution_spec.get("execution_family"),
                "adapter_class": execution_spec.get("adapter_class"),
                "adapter_module": execution_spec.get("adapter_module"),
                "runtime_engine": execution_spec.get("runtime_engine") or runtime_engine,
                "execution_notes": execution_spec.get("notes"),
            }
        ))

    return {
        "workspace_preference": workspace_preference,
        "providers": providers_payload,
        "selected_provider": str(active_provider_id or "builtin_transformers"),
        "selected_model": str(active_model or "auto"),
        "active_provider": str(active_provider_id or "builtin_transformers"),
        "active_model": str(active_model or "auto"),
        "default_provider": "builtin_transformers",
        "default_model": "auto",
        "fallback_hierarchy": list(settings.get_setting("llm_providers.fallback_hierarchy") or [
            "builtin_transformers", "fallback", "openai", "gemini"
        ]),
        "chat_response_mode": tenant_ws.get("chat_response_mode") or settings.get_setting("chat_response_mode", "streaming_first"),
        "allow_user_model_switching": bool(settings.get_setting("llm_providers.allow_user_model_switching", True)),
    }


def _normalize_provider_id(pid: Any) -> str:
    """Keep registered provider IDs intact, including hyphenated IDs."""
    identifier = str(pid or "").strip().lower().replace(" ", "_")
    return resolve_provider_name(identifier)


def _project_provider_settings(provider: ProviderConfig, aliases: Dict[str, Any]) -> Dict[str, Any]:
    """Read provider-owned fields without trusting companion connection aliases."""
    projected = dict(aliases)
    endpoint = provider.endpoint
    auth = provider.authentication
    projected["base_url"] = endpoint.base_url if endpoint else None
    projected["api_key_header"] = auth.api_key_header if auth else "Authorization"
    projected["api_key_prefix"] = auth.api_key_prefix if auth else "Bearer"
    # Do not expand the existing consumer contract to expose config-only headers.
    # A stale header alias is not current configuration and must not be returned.
    if not auth or projected.get("custom_headers") != auth.custom_headers:
        projected.pop("custom_headers", None)
    return projected


def _match_ollama_runtime_option(base_url: Optional[str], options: List[RuntimeOptionPayload]) -> Optional[RuntimeOptionPayload]:
    """Identify the configured installation by endpoint, not stale source alias."""
    if not base_url:
        return None
    try:
        target = _discovery_url_key(base_url, ollama=True)
        matches = [option for option in options if _discovery_url_key(option.base_url, ollama=True) == target]
        if not matches:
            return None
        # Equivalent labels are observations of the same destination, not
        # distinct installations. Never promote conflicting observations.
        if any(option.available != matches[0].available for option in matches):
            return None
        # Prefer the container label when both aliases describe it.
        return next((option for option in matches if option.source == OLLAMA_CONTAINER_RUNTIME), matches[0])
    except (HTTPException, ValueError):
        return None


def _get_provider_override(provider_name: str) -> Dict[str, Any]:
    settings = get_settings_manager()
    return settings.get_setting(f"model_providers.{provider_name}") or {}


def _get_api_key_status(provider_name: str, provider: ProviderConfig) -> str:
    if provider.authentication and provider.authentication.type == AuthenticationType.NONE:
        return "not_required"
    # The same owner and current credential resolution are used by canonical
    # runtime execution. This is configuration presence, not authentication proof.
    return "configured" if get_provider_config_manager().get_api_key(provider_name) else "missing"


def _discovery_url_key(base_url: str, *, ollama: bool = False) -> str:
    """Compare only authorized model endpoints; reject URL credential tricks."""
    parsed = urlparse(str(base_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Invalid model discovery endpoint")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(status_code=400, detail="Invalid model discovery endpoint")
    path = parsed.path.rstrip("/")
    if ollama and path.endswith(("/v1", "/api")):
        path = path.rsplit("/", 1)[0]
    return urlunparse((parsed.scheme, parsed.netloc.lower(), path, "", "", ""))


def _normalize_base_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    url = url.strip()
    if not url:
        return None
    # Ensure scheme
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def _normalize_ollama_base_url(url: str) -> str:
    """Ollama specific normalization (ensure /v1)"""
    if not url.endswith("/v1") and not url.endswith("/v1/"):
        return url.rstrip("/") + "/v1"
    return url


def _supports_base_url_override(provider: ProviderConfig) -> bool:
    return provider.provider_type in {ProviderType.LOCAL, ProviderType.HYBRID, ProviderType.CUSTOM} or provider.name in {"openai", "azure", "vllm"}


def _normalize_selected_model_for_provider(provider_name: str, model_id: Any) -> str:
    model_id = str(model_id or "").strip()
    if not model_id:
        return ""
    # Built-in providers often use absolute paths
    return model_id


def _is_custom_provider(provider: ProviderConfig) -> bool:
    return provider.capabilities is not None and "custom_endpoint" in provider.capabilities


def _infer_family(model_id: str) -> str:
    mid = model_id.lower()
    if "llama" in mid: return "llama"
    if "gpt" in mid: return "gpt"
    if "claude" in mid: return "claude"
    if "gemini" in mid: return "gemini"
    if "phi" in mid: return "phi"
    if "qwen" in mid: return "qwen"
    return "unknown"


async def _get_ollama_runtime_options() -> List["RuntimeOptionPayload"]:
    """Detect and return available Ollama runtimes."""
    options = []
    
    # Option 1: Host Ollama
    host_url = normalize_display_base_url(DEFAULT_OLLAMA_BASE_URL)
    host_available = await _probe_ollama_health(host_url)
    options.append(RuntimeOptionPayload(
        source=OLLAMA_HOST_RUNTIME,
        label="Local Host (System Service)",
        available=host_available,
        base_url=host_url,
        status="Online" if host_available else "Not detected",
        message="Running as a service on your machine. Best for performance." if host_available else "Ensure Ollama is installed and running on your PC.",
        setup_command="curl -fsSL https://ollama.com/install.sh | sh" if not host_available else None
    ))

    # Option 2: Container Ollama
    container_url = normalize_display_base_url(DEFAULT_OLLAMA_CONTAINER_BASE_URL)
    container_available = await _probe_ollama_health(container_url)
    options.append(RuntimeOptionPayload(
        source=OLLAMA_CONTAINER_RUNTIME,
        label="Docker Container",
        available=container_available,
        base_url=container_url,
        status="Online" if container_available else "Not detected",
        message="Running inside the Kari Docker stack. Isolated and portable." if container_available else "Requires 'ollama' service in docker-compose.yml.",
        setup_command="docker compose up -d ollama" if not container_available else None
    ))

    return options


async def _probe_ollama_health(base_url: str) -> bool:
    """Observe native inventory reachability; never publish qualification."""
    from ai_karen_engine.core.model_runtime.provider_execution import (
        read_provider_inventory_json,
    )

    try:
        health_url = _discovery_url_key(base_url, ollama=True) + "/api/tags"
        payload = await asyncio.to_thread(
            read_provider_inventory_json, health_url, timeout_seconds=1.0,
        )
        return (
            isinstance(payload, dict)
            and payload.get("error") is None
            and isinstance(payload.get("models"), list)
        )
    except Exception:
        return False


def normalize_display_base_url(address: str) -> str:
    """Normalize display base URL by removing /api prefix if present."""
    cleaned = address.strip()
    # Remove /api prefix if present
    cleaned = re.sub(r'^(.+?)/api/', r'\1/', cleaned)
    # Remove trailing slash
    cleaned = re.sub(r'/$', '', cleaned)
    return cleaned


@router.post("/providers/custom", response_model=ModelSettingsResponse)
async def add_custom_openai_provider(
    request: Dict[str, Any],
    current_user: Any = Depends(get_current_user),
) -> Dict[str, Any]:
    """Register a shared provider without changing any workspace default."""
    tenant_id = await _require_shared_provider_mutation(current_user)
    tenant_settings = await _load_tenant_model_settings(tenant_id)
    name = request.get("name")
    display_name = request.get("display_name")
    base_url = request.get("base_url")
    model_id = request.get("model")
    
    if any(not isinstance(value, str) or not value.strip() for value in (name, base_url, model_id)):
        raise HTTPException(status_code=400, detail="Name, base_url, and model are required")
    # Reuse the endpoint validator; credentials and query strings cannot be
    # embedded in a registered connection URL.
    _discovery_url_key(base_url)
    normalized_name = _normalize_provider_id(name)
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", normalized_name):
        raise HTTPException(status_code=400, detail="Invalid custom provider identifier")
    provider_manager = get_provider_config_manager()
    if provider_manager.get_provider(normalized_name) is not None:
        raise HTTPException(status_code=409, detail="Provider already exists")
    settings = get_settings_manager()
    
    # Create config
    provider = ProviderConfig(
        name=normalized_name,
        display_name=display_name or name,
        description=request.get("description", f"Custom provider: {name}"),
        provider_type=ProviderType.CUSTOM,
        endpoint=ProviderEndpoint(
            base_url=base_url,
        ),
        authentication=ProviderAuthentication(
            type=AuthenticationType.API_KEY,
            api_key_env_var=custom_provider_secret_name(normalized_name),
            api_key_header=request.get("api_key_header", "Authorization"),
            api_key_prefix=request.get("api_key_prefix", "Bearer"),
        ),
        models=[
            ProviderModel(
                id=model_id,
                name=model_id,
                family=_infer_family(model_id),
                capabilities={"text"},
                supports_streaming=True,
            )
        ],
        default_model=model_id,
        capabilities={"custom_endpoint"},
    )

    try:
        provider_manager.add_provider(provider)
    except Exception:
        logger.warning("custom_provider_registration_persistence_unavailable")
        raise HTTPException(status_code=503, detail="Provider registration persistence unavailable") from None

    # Invalidate registry cache for the new provider
    try:
        from ai_karen_engine.integrations.llm_registry import get_registry
        get_registry().invalidate_provider_cache(normalized_name)
    except: pass

    companion_persisted = settings.apply_settings({
        f"model_providers.{provider.name}.base_url": base_url,
        f"model_providers.{provider.name}.api_key_header": provider.authentication.api_key_header,
        f"model_providers.{provider.name}.api_key_prefix": provider.authentication.api_key_prefix,
    })

    AdminProviderService()._audit_mutation(
        action="register_custom_provider",
        provider_id=normalized_name,
        operator_id=(current_user.get("user_id") if isinstance(current_user, dict)
                     else getattr(current_user, "user_id", None)),
    )
    if not companion_persisted:
        raise HTTPException(status_code=503, detail="Provider registered; settings persistence unavailable. Refresh before retrying.")
    return await _build_payload_for_tenant(tenant_settings)


class ProviderSettingsValidationResponse(BaseModel):
    provider: str
    valid: bool
    message: str
    models_discovered: Optional[int] = None


class OllamaPullRequest(BaseModel):
    model: str
    base_url: Optional[str] = None
