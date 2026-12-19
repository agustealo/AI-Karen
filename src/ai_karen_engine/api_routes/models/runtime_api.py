"""
Unified Runtime API Routes

Provides a single source of truth for LLM providers, models, and execution status.
Consumed by both settings and chat interfaces to ensure architectural alignment.
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone

from ai_karen_engine.auth.session import get_current_user
from ai_karen_engine.config.llm_provider_config import is_workspace_openai_compatible_provider
from ai_karen_engine.api_routes.models.settings import (
    _discovery_url_key,
    get_model_settings,
    get_provider_models,
)
from ai_karen_engine.utils.dependency_checks import import_fastapi, import_pydantic

APIRouter, Depends, HTTPException = import_fastapi("APIRouter", "Depends", "HTTPException")
BaseModel, Field = import_pydantic("BaseModel", "Field")

logger = logging.getLogger("kari.runtime_api")

router = APIRouter(prefix="/runtime", tags=["runtime"])


class ProviderHealthInfo(BaseModel):
    status: str
    source: str = "registry"
    latency_ms: Optional[float] = None
    last_checked_at: Optional[datetime] = None


class RuntimeModel(BaseModel):
    id: str
    label: str
    available: bool = False
    chat_enabled: bool = True
    source: str = "configured_catalog"
    default: bool = False
    capabilities: List[str] = Field(default_factory=list)


class RuntimeProvider(BaseModel):
    id: str
    label: str
    provider_label: Optional[str] = None
    category: str  # builtin, local, external, custom
    enabled: bool
    chat_enabled: bool = True
    configured: bool
    healthy: bool
    runtime_engine: str
    transport: str
    compatibility_profile: Optional[str] = None
    default_model: Optional[str] = None
    selected_model: Optional[str] = None
    api_key_env_var: Optional[str] = None
    api_key_header: Optional[str] = None
    api_key_prefix: Optional[str] = None
    default_base_url: Optional[str] = None
    base_url: Optional[str] = None
    docs_url: Optional[str] = None
    required_config_fields: List[str] = Field(default_factory=list)
    safe_diagnostic_metadata: Dict[str, Any] = Field(default_factory=dict)
    models: List[RuntimeModel]
    health: ProviderHealthInfo
    degradation_reason: Optional[str] = None
    allowed_for_current_user: bool = True
    requires_api_key: bool = False
    requires_base_url: bool = False
    runtime_config_hash: Optional[str] = None
    errors: List[Dict[str, str]] = Field(default_factory=list)


class RuntimeProviderCatalog(BaseModel):
    providers: List[RuntimeProvider]
    default_provider: str
    default_model: str
    fallback_order: List[str]
    catalog_version: str = "1.0.0"
    runtime_config_hash: Optional[str] = None
    errors: List[Dict[str, str]] = Field(default_factory=list)




def _build_bootstrap_runtime_catalog(error: Optional[Exception] = None) -> RuntimeProviderCatalog:
    # Never reflect raw backend exception text into a consumer-facing catalog:
    # provider errors may embed credentials, tokens or endpoint query strings.
    error_message = "Provider settings unavailable; model availability is unverified."
    providers = [
        RuntimeProvider(
            id="builtin_transformers",
            label="Transformers",
            provider_label="Transformers",
            category="builtin",
            enabled=True,
            configured=False,
            healthy=False,
            runtime_engine="transformers",
            transport="process",
            default_model="auto",
            selected_model=None,
            models=[],
            health=ProviderHealthInfo(status="degraded", last_checked_at=datetime.now(timezone.utc)),
            degradation_reason="Provider settings unavailable; model availability is unverified.",
            requires_api_key=False,
            requires_base_url=False,
        ),
    ]
    return RuntimeProviderCatalog(
        providers=providers,
        default_provider="builtin_transformers",
        default_model="auto",
        fallback_order=["builtin_transformers"],
        catalog_version="bootstrap",
        errors=[{"error_type": "settings_payload_failed", "message": error_message}],
    )

@router.get("/providers", response_model=RuntimeProviderCatalog)
async def get_runtime_provider_catalog(
    current_user: Any = Depends(get_current_user),
):
    """
    Get the canonical provider and model catalog for the entire runtime.
    This is the ONE TRUE SOURCE for provider/model selection UI.
    """
    try:
        settings_response = await get_model_settings(current_user=current_user)
        runtime_config_hash = None

        catalog_providers = []
        for provider_obj in settings_response.get("providers", []):
            # Ensure we are working with a dictionary even if it's a Pydantic model
            provider = provider_obj.model_dump() if hasattr(provider_obj, "model_dump") else (provider_obj.dict() if hasattr(provider_obj, "dict") else provider_obj)

            provider_type = str(provider.get("provider_type") or provider.get("type") or "external").lower()
            provider_id = str(provider.get("id") or "")
            if provider_id == "ollama" or provider_type == "local":
                category = "local"
            elif provider_type == "builtin":
                category = "builtin"
            elif provider_type == "custom":
                category = "custom"
            else:
                category = "external"

            safe_metadata = provider.get("safe_diagnostic_metadata") or {}
            # Use resolver's runtime_engine metadata instead of loose heuristics
            runtime_engine = str(
                safe_metadata.get("runtime_engine")
                or provider.get("runtime_engine")
                or provider_id
            )
            # Only strip "builtin_" prefix if it's still there for backward compatibility
            if runtime_engine.startswith("builtin_"):
                runtime_engine = runtime_engine.replace("builtin_", "")
            transport = "process" if category == "builtin" else "http"
            raw_models = provider.get("models") or []
            discovery_error = None
            if provider_id == "ollama":
                # Reuse the authenticated Settings inventory admission path.
                # A stale projection cannot authorize an alternate destination
                # or certify inventory observed against another endpoint.
                raw_models = []
                if provider.get("enabled", True) is True:
                    try:
                        expected = provider.get("default_base_url")
                        if not expected:
                            raise ValueError("Missing configured inventory endpoint")
                        live_inventory = await get_provider_models(
                            provider_id, current_user=current_user,
                        )
                        actual = live_inventory.get("base_url")
                        if (
                            not actual
                            or _discovery_url_key(actual, ollama=True)
                            != _discovery_url_key(expected, ollama=True)
                            or live_inventory.get("inventory_source") != "ollama_native"
                            or live_inventory.get("live_discovery_failed") is True
                        ):
                            raise ValueError("Ollama inventory projection superseded")
                        raw_models = live_inventory.get("models") or []
                    except Exception as exc:
                        discovery_error = "Ollama installed-model inventory unavailable"
                        logger.warning(
                            "runtime_catalog_ollama_inventory_failed",
                            extra={"provider_id": provider_id, "error_type": type(exc).__name__},
                        )
            # Chat availability is grounded in both a healthy configured
            # provider and an actual model inventory, not a static catalog.
            # Reuse the same live discovery implementation as Settings.
            eligible = (
                provider.get("enabled", True) is True
                and provider.get("chat_enabled", True) is True
                and provider.get("is_configured") is True
                and discovery_error is None
                and provider.get("user_selectable", True) is not False
                and provider.get("policy_allowed", True) is not False
            )
            scoped_cloud = (
                category == "external"
                and is_workspace_openai_compatible_provider(provider_id)
            )
            connection_verified = False
            connection_checked_at = None
            provider_ready = (
                eligible
                and not scoped_cloud
                and provider.get("healthy") is True
                and provider.get("health_status", "healthy") == "healthy"
            )
            if (eligible and scoped_cloud) or (
                provider_ready and category in {"external", "custom"}
            ):
                try:
                    live_inventory = await asyncio.wait_for(
                        get_provider_models(provider_id, current_user=current_user),
                        timeout=5.0,
                    )
                    raw_models = live_inventory.get("models") or []
                    if scoped_cloud:
                        # Evidence for this catalog request only, not shared
                        # provider health or authorization to execute inference.
                        connection_verified = (
                            live_inventory.get("workspace_inventory_verified") is True
                            and bool(live_inventory.get("discovered_at"))
                        )
                        if connection_verified:
                            connection_checked_at = live_inventory["discovered_at"]
                            provider_ready = True
                        else:
                            discovery_error = "Workspace provider inventory unverified"
                    elif live_inventory.get("live_discovery_failed") is True:
                        provider_ready = False
                        discovery_error = "Live provider model inventory unavailable"
                except Exception as exc:
                    raw_models = []
                    provider_ready = False
                    discovery_error = "Live provider model inventory unavailable"
                    logger.warning(
                        "runtime_catalog_remote_inventory_failed",
                        extra={"provider_id": provider_id, "error_type": type(exc).__name__},
                    )

            model_visibility = provider.get("chat_model_visibility") or {}
            models = []
            for model_obj in raw_models:
                model = model_obj.model_dump() if hasattr(model_obj, "model_dump") else (model_obj.dict() if hasattr(model_obj, "dict") else model_obj)
                if model.get("id"):
                    models.append(RuntimeModel(
                        id=str(model.get("id") or ""),
                        label=str(model.get("name") or model.get("label") or model.get("id") or ""),
                        available=bool(
                            provider_ready
                            and model_visibility.get(str(model.get("id") or ""), True) is not False
                            and (
                                model.get("source") == "provider_live"
                                or (
                                    model.get("is_installed") is True
                                    and model.get("source") in {"local_runtime", "ollama_native"}
                                )
                            )
                        ),
                        source=str(model.get("source") or "configured_catalog"),
                        chat_enabled=model_visibility.get(str(model.get("id") or ""), True) is not False,
                        default=str(model.get("id") or "") == str(provider.get("selected_model") or ""),
                        capabilities=list(model.get("capabilities") or []),
                    ))

            selected_manual_model = str(provider.get("selected_model") or "").strip()
            if (
                category == "custom"
                and provider.get("is_configured", False)
                and selected_manual_model
                and not any(model.id == selected_manual_model for model in models)
            ):
                # A saved manual model may differ from the static catalog.
                # Only the configured endpoint can contribute this entry.
                models.append(RuntimeModel(
                    id=selected_manual_model,
                    label=selected_manual_model,
                    # Configured manual IDs are useful for setup but not
                    # confirmed as runnable until live model discovery.
                    available=False,
                    source="manual_configured",
                    default=True,
                    capabilities=list(safe_metadata.get("capabilities") or ["chat"]),
                ))

            catalog_providers.append(RuntimeProvider(
                id=provider_id,
                label=str(provider.get("display_name") or provider_id),
                provider_label=str(provider.get("display_name") or provider_id),
                category=category,
                enabled=bool(provider.get("enabled", True)),
                chat_enabled=bool(provider.get("chat_enabled", True)),
                configured=bool(provider.get("is_configured", False)),
                healthy=provider_ready and discovery_error is None,
                runtime_engine=runtime_engine,
                transport=transport,
                compatibility_profile=safe_metadata.get("compatibility_profile"),
                default_model=provider.get("selected_model") or provider.get("default_model"),
                selected_model=provider.get("selected_model") if (
                    category == "custom" or any(model.id == provider.get("selected_model") for model in models)
                ) else (models[0].id if models else None),
                api_key_env_var=provider.get("api_key_env_var"),
                api_key_header=provider.get("api_key_header"),
                api_key_prefix=provider.get("api_key_prefix"),
                default_base_url=provider.get("default_base_url"),
                base_url=provider.get("base_url"),
                docs_url=provider.get("doc_url"),
                required_config_fields=list(provider.get("required_config_fields") or []),
                safe_diagnostic_metadata=safe_metadata,
                models=models,
                health=ProviderHealthInfo(
                    status=(
                        # A failed model inventory query must not erase a
                        # previously observed unavailable/unhealthy provider.
                        "healthy" if connection_verified
                        else str(provider.get("health_status"))
                        if provider.get("health_status") in {"unavailable", "unhealthy"}
                        else "degraded" if discovery_error is not None
                        else "unknown" if scoped_cloud
                        else str(provider.get("health_status") or "unknown")
                    ),
                    source="workspace_inventory" if connection_verified else "registry",
                    latency_ms=None,
                    last_checked_at=(
                        connection_checked_at if connection_verified
                        else None if scoped_cloud
                        else provider.get("health_last_checked_at")
                    ),
                ),
                degradation_reason=(
                    "Chat selection disabled by administrator"
                    if provider.get("chat_enabled", True) is False
                    else discovery_error or (
                        None if connection_verified else provider.get("degraded_reason")
                    )
                ),
                allowed_for_current_user=bool(provider.get("user_selectable", True) and provider.get("policy_allowed", True)),
                requires_api_key=bool(provider.get("api_key_env_var") or provider.get("requires_api_key")),
                requires_base_url=bool(provider.get("supports_base_url_override")),
                runtime_config_hash=runtime_config_hash,
            ))

        # The administrator's saved choice is the active application default.
        # A registry fallback is not the user's selected model.
        default_provider = settings_response.get("selected_provider") or settings_response.get("default_provider") or "builtin_transformers"
        selected = next((item for item in catalog_providers if item.id == default_provider), None)
        selectable_models = [
            model.id for model in (selected.models if selected else [])
            if model.available is True
        ]
        default_model = (
            selected.selected_model
            if selected and selected.selected_model in selectable_models
            else selectable_models[0] if selectable_models
            else "auto"
        )
        fallback_order = settings_response.get("fallback_hierarchy") or ["builtin_transformers", "openai", "gemini"]

        if not catalog_providers:
            return _build_bootstrap_runtime_catalog()

        return RuntimeProviderCatalog(
            providers=catalog_providers,
            default_provider=default_provider,
            default_model=default_model,
            fallback_order=fallback_order,
            runtime_config_hash=runtime_config_hash,
        )
    except HTTPException:
        # Invalid tenant identity and unavailable tenant storage are not defaults.
        raise
    except Exception as e:
        logger.error(
            "runtime_provider_catalog_failed",
            extra={"error_type": type(e).__name__},
        )
        return _build_bootstrap_runtime_catalog(e)


@router.get("/model-library/my-downloads")
async def get_my_model_downloads(
    limit: int = 50,
    current_user=Depends(get_current_user),
):
    """Read-only tenant-scoped model acquisition history, never admin job data."""
    from fastapi import HTTPException
    from ai_karen_engine.core.model_runtime.model_download_control_service import (
        get_model_download_control_service,
    )

    user_id = str(getattr(current_user, "user_id", "") or "").strip()
    tenant_id = str(getattr(current_user, "tenant_id", "") or "").strip()
    if (
        not getattr(current_user, "is_active", False)
        or not getattr(current_user, "is_verified", False)
        or not user_id or not tenant_id or tenant_id == "default"
    ):
        raise HTTPException(status_code=403, detail="Verified tenant and user required")
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
    try:
        jobs = await get_model_download_control_service().list_owned_jobs(
            tenant_id=tenant_id, user_id=user_id, limit=limit
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Model library unavailable") from exc
    except Exception as exc:
        logger.error(
            "model_library_owned_history_unavailable",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Model download history temporarily unavailable"
        ) from exc
    return {"jobs": jobs, "total": len(jobs), "scope": "authenticated_user"}


@router.get("/model-library/my-downloads/{job_id}")
async def get_my_model_download(
    job_id: str,
    current_user=Depends(get_current_user),
):
    """Read one owned job. Foreign, missing and legacy rows have the same 404."""
    from fastapi import HTTPException
    from ai_karen_engine.core.model_runtime.model_download_control_service import (
        get_model_download_control_service,
    )

    user_id = str(getattr(current_user, "user_id", "") or "").strip()
    tenant_id = str(getattr(current_user, "tenant_id", "") or "").strip()
    if (
        not getattr(current_user, "is_active", False)
        or not getattr(current_user, "is_verified", False)
        or not user_id or not tenant_id or tenant_id == "default"
    ):
        raise HTTPException(status_code=403, detail="Verified tenant and user required")
    if not job_id or len(job_id) > 128:
        raise HTTPException(status_code=404, detail="Model job unavailable")
    try:
        job = await get_model_download_control_service().get_owned_job(
            job_id=job_id, tenant_id=tenant_id, user_id=user_id
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Model job unavailable") from exc
    except Exception as exc:
        logger.error(
            "model_library_owned_job_unavailable",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Model download history temporarily unavailable"
        ) from exc
    if job is None:
        raise HTTPException(status_code=404, detail="Model job unavailable")
    return job


@router.post("/model-library/my-downloads/{job_id}/{action}")
async def control_my_model_download(
    job_id: str,
    action: str,
    current_user=Depends(get_current_user),
):
    """Control only caller-owned jobs via canonical durable state transitions."""
    from fastapi import HTTPException
    from ai_karen_engine.core.model_runtime.model_download_control_service import (
        get_model_download_control_service,
    )

    user_id = str(getattr(current_user, "user_id", "") or "").strip()
    tenant_id = str(getattr(current_user, "tenant_id", "") or "").strip()
    if (
        not getattr(current_user, "is_active", False)
        or not getattr(current_user, "is_verified", False)
        or not user_id or not tenant_id or tenant_id == "default"
    ):
        raise HTTPException(status_code=403, detail="Verified tenant and user required")
    if not job_id or len(job_id) > 128 or action not in ("cancel", "pause", "resume"):
        raise HTTPException(status_code=404, detail="Model job unavailable")
    try:
        job = await get_model_download_control_service().control_owned_job(
            action=action, job_id=job_id, tenant_id=tenant_id, user_id=user_id
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="Model job unavailable") from exc
    except Exception as exc:
        logger.error(
            "model_library_owned_control_unavailable",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=503, detail="Model download service temporarily unavailable"
        ) from exc
    if job is None:
        raise HTTPException(status_code=404, detail="Model job unavailable or action unavailable")
    return job
