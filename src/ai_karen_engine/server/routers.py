"""Canonical FastAPI router and authentication composition for AI KAREN.

This module is the single application-level router registry. Route modules own
request schemas and thin ingress handlers; this registry owns mounting and the
global authenticated-request boundary. Installation-wide model orchestration is
additionally admin-scoped here so a normal consumer session cannot mutate the
shared runtime.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass
from typing import Any, Iterable

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from ai_karen_engine.api_routes.training.data import router as training_data_router
from ai_karen_engine.api_routes.agents.runtime import router as agent_runtime_router
from ai_karen_engine.api_routes.artifacts import router as artifacts_router
from ai_karen_engine.api_routes.voice import router as voice_router
from ai_karen_engine.api_routes.auth.auth import router as auth_router
from ai_karen_engine.api_routes.auth.privacy import router as privacy_router
from ai_karen_engine.api_routes.automation.approvals import router as approvals_router
from ai_karen_engine.api_routes.automation.cron import router as automation_cron_router
from ai_karen_engine.api_routes.automation.jobs import router as automation_jobs_router
from ai_karen_engine.api_routes.automation.providers import router as automation_providers_router
from ai_karen_engine.api_routes.automation.scheduler import router as scheduler_router
from ai_karen_engine.api_routes.automation.stats import router as automation_stats_router
from ai_karen_engine.api_routes.automation.tasks import router as tasks_router
from ai_karen_engine.api_routes.automation.timers import router as personal_timer_router
from ai_karen_engine.api_routes.chat.conversation import router as conversation_router
from ai_karen_engine.api_routes.chat.copilot import router as copilot_router
from ai_karen_engine.api_routes.chat.runtime import router as chat_runtime_router
from ai_karen_engine.api_routes.chat.websocket import router as websocket_router
from ai_karen_engine.api_routes.channels.operator import router as whatsapp_operator_router
from ai_karen_engine.api_routes.channels.identity import router as whatsapp_identity_router
from ai_karen_engine.api_routes.channels.identity import telegram_router as telegram_identity_router
from ai_karen_engine.api_routes.channels.personal_consent import router as personal_channel_consent_router
from ai_karen_engine.api_routes.channels.retention import router as channel_status_retention_router
from ai_karen_engine.api_routes.channels.webhooks import (
    is_native_channel_webhook_path,
    is_personal_pairing_callback_path,
    router as native_channel_webhook_router,
)
from ai_karen_engine.api_routes.content.communications import router as communications_center_router
from ai_karen_engine.api_routes.extensions.extensions import router as extensions_router
from ai_karen_engine.api_routes.memory.control import router as memory_control_router
from ai_karen_engine.api_routes.memory.memory import router as memory_router
from ai_karen_engine.api_routes.planner import router as personal_planner_router
from ai_karen_engine.api_routes.planner import write_router as personal_planner_write_router
from ai_karen_engine.api_routes.calendar.events import router as personal_calendar_router
from ai_karen_engine.api_routes.calendar.events import write_router as personal_calendar_write_router
from ai_karen_engine.api_routes.models.model_orchestrator import (
    get_current_user as model_orchestrator_current_user,
)
from ai_karen_engine.api_routes.models.model_orchestrator import router as model_orchestrator_router
from ai_karen_engine.api_routes.models.orchestrator import router as ai_router
from ai_karen_engine.api_routes.models.organization import router as model_organization_router
from ai_karen_engine.api_routes.models.providers import public_router as provider_public_router
from ai_karen_engine.api_routes.models.providers import router as provider_router
from ai_karen_engine.api_routes.models.runtime_api import router as runtime_catalog_router
from ai_karen_engine.api_routes.models.settings import router as model_settings_router
from ai_karen_engine.api_routes.monitoring.analytics import router as analytics_router
from ai_karen_engine.api_routes.monitoring.audit import router as audit_router
from ai_karen_engine.api_routes.monitoring.health import router as health_router
from ai_karen_engine.api_routes.monitoring.performance import router as performance_router
from ai_karen_engine.api_routes.monitoring.validation import router as validation_metrics_router
from ai_karen_engine.api_routes.plugins.plugins import public_router as plugin_public_router
from ai_karen_engine.api_routes.plugins.plugins import router as plugin_router
from ai_karen_engine.api_routes.plugins.store import router as plugin_store_router
from ai_karen_engine.api_routes.public.public import router as public_router
from ai_karen_engine.api_routes.shared.error_response import router as error_response_router
from ai_karen_engine.api_routes.system.events import router as events_router
from ai_karen_engine.api_routes.system.settings import router as settings_router
from ai_karen_engine.api_routes.system.system import router as system_router
from ai_karen_engine.api_routes.tools.code_execution import router as code_execution_router
from ai_karen_engine.api_routes.tools.tools import router as tool_router
from ai_karen_engine.api_routes.users.persona import router as user_persona_router
from ai_karen_engine.api_routes.users.profile import router as user_profile_router
from ai_karen_engine.api_routes.users.progress import router as user_progress_router
from ai_karen_engine.api_routes.users.users import router as users_router
from ai_karen_engine.auth.auth_middleware import AuthenticationError, get_auth_middleware
from ai_karen_engine.core.security.auth_config import (
    DevelopmentIdentityConfigurationError,
    auth_config,
)
from ai_karen_engine.extensions.platform.api_routes.ui_materialization_routes import (
    router as ui_materialization_router,
)

logger = logging.getLogger(__name__)


def _principal_roles(principal: Any) -> set[str]:
    if isinstance(principal, dict):
        raw_roles = principal.get("roles") or []
    else:
        raw_roles = getattr(principal, "roles", []) or []
    return {str(role).strip().lower() for role in raw_roles if str(role).strip()}


async def require_runtime_admin(request: Request) -> Any:
    """Fail closed for installation-wide runtime/model management."""
    principal = getattr(request.state, "user", None)
    if not principal:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _principal_roles(principal).intersection({"admin", "super_admin"}):
        raise HTTPException(
            status_code=403,
            detail="Administrator access is required for runtime model management",
        )
    return principal


@dataclass(frozen=True)
class RouterSpec:
    """Declarative router registration contract."""

    router: APIRouter
    prefix: str = ""
    tags: tuple[str, ...] = ()
    dependencies: tuple[Any, ...] = ()


CORE_ROUTERS: tuple[RouterSpec, ...] = (
    RouterSpec(training_data_router, tags=("training-data",)),
    RouterSpec(auth_router, "/api", ("authentication",)),
    RouterSpec(native_channel_webhook_router, tags=("communication-channels",)),
    RouterSpec(personal_channel_consent_router, tags=("communication-channels",)),
    RouterSpec(whatsapp_operator_router, tags=("communication-channels",)),
    RouterSpec(whatsapp_identity_router, tags=("communication-channels",)),
    RouterSpec(telegram_identity_router, tags=("communication-channels",)),
    RouterSpec(channel_status_retention_router, tags=("communication-channels",)),
    RouterSpec(events_router, "/api/events", ("events",)),
    RouterSpec(websocket_router, "/api/ws", ("websocket",)),
    RouterSpec(analytics_router, "/api/analytics", ("analytics",)),
    RouterSpec(
        communications_center_router,
        "/api/communications-center",
        ("communications-center",),
    ),
    RouterSpec(privacy_router, "/api", ("privacy",)),
    RouterSpec(ai_router, "/api/ai", ("ai",)),
    RouterSpec(agent_runtime_router, tags=("agent-runtime",)),
    RouterSpec(tasks_router, tags=("tasks",)),
    RouterSpec(personal_timer_router, tags=("personal-timers",)),
    RouterSpec(approvals_router, tags=("approvals",)),
    RouterSpec(automation_jobs_router, "/api", ("automation-jobs",)),
    RouterSpec(automation_providers_router, "/api", ("automation-providers",)),
    RouterSpec(automation_cron_router, "/api", ("automation-cron",)),
    RouterSpec(automation_stats_router, "/api", ("automation-stats",)),
    RouterSpec(memory_router, "/api/memory", ("memory",)),
    RouterSpec(memory_control_router, "/api", ("memory-control",)),
    RouterSpec(user_persona_router, "/api/personas", ("personas",)),
    RouterSpec(copilot_router, "/api/copilot", ("copilot",)),
    RouterSpec(conversation_router, "/api/conversations", ("conversations",)),
    RouterSpec(artifacts_router, "/api/artifacts", ("artifacts",)),
    RouterSpec(voice_router),
    RouterSpec(plugin_router, "/api/plugins", ("plugins",)),
    RouterSpec(plugin_store_router, "/api", ("plugin-store",)),
    RouterSpec(plugin_public_router, tags=("plugins-public",)),
    RouterSpec(tool_router, "/api/tools", ("tools",)),
    RouterSpec(audit_router, "/api/audit", ("audit",)),
    RouterSpec(extensions_router, "/api/extensions", ("extensions",)),
    RouterSpec(ui_materialization_router, tags=("ui-materialization",)),
    RouterSpec(code_execution_router, "/api/code", ("code",)),
    RouterSpec(chat_runtime_router, "/api", ("chat-runtime",)),
    RouterSpec(provider_router, "/api/providers", ("providers",)),
    RouterSpec(runtime_catalog_router, "/api", ("runtime",)),
    RouterSpec(provider_public_router, "/api/public/providers", ("public-providers",)),
    RouterSpec(user_profile_router, "/api/profiles", ("profiles",)),
    RouterSpec(user_progress_router, "/api", ("progress",)),
    RouterSpec(users_router, "/api", ("users",)),
    RouterSpec(error_response_router, "/api", ("error-response",)),
    RouterSpec(health_router, "/api", ("health",)),
    RouterSpec(scheduler_router, tags=("scheduler",)),
    RouterSpec(public_router, tags=("public",)),
    RouterSpec(
        model_orchestrator_router,
        tags=("model-orchestrator",),
        dependencies=(Depends(require_runtime_admin),),
    ),
    RouterSpec(validation_metrics_router, tags=("validation-metrics",)),
    RouterSpec(performance_router, tags=("performance",)),
    RouterSpec(model_organization_router, tags=("model-organization",)),
    RouterSpec(settings_router),
    RouterSpec(system_router, "/api/system", ("system",)),
    RouterSpec(model_settings_router, "/api", ("model-settings",)),
)


OPTIONAL_ROUTERS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "ai_karen_engine.api_routes.content.multimodal",
        "router",
        "",
        ("multimodal",),
    ),
    (
        "ai_karen_engine.api_routes.models.ai",
        "router",
        "",
        ("ai-enhancement",),
    ),
    (
        "ai_karen_engine.monitoring.extensions.extension_monitoring_api",
        "monitoring_router",
        "",
        ("extension-monitoring",),
    ),
)


def _http_error(exc: HTTPException) -> JSONResponse:
    """Translate authentication boundary failures without leaking internals."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=dict(exc.headers or {}),
    )


def configure_authentication_middleware(app: FastAPI) -> None:
    """Install the fail-closed global authenticated-request boundary."""
    auth_middleware = get_auth_middleware()
    # Only delegate preflights when an actual inner CORS middleware will
    # terminate them. Never grant a session exemption to an OPTIONS handler.
    cors_installed = any(item.cls is CORSMiddleware for item in app.user_middleware)

    async def authenticate_and_dispatch(request: Request, call_next):
        path = request.url.path

        if (
            cors_installed
            and request.method == "OPTIONS"
            and "origin" in request.headers
            and "access-control-request-method" in request.headers
        ):
            return await call_next(request)

        if auth_config.should_bypass_auth():
            try:
                request.state.user = auth_config.get_dev_user_context()
            except DevelopmentIdentityConfigurationError as exc:
                return _http_error(
                    HTTPException(status_code=503, detail=str(exc))
                )
            return await call_next(request)

        if (
            auth_middleware.is_public_endpoint(path, request.method)
            or is_native_channel_webhook_path(path, request.method)
            or is_personal_pairing_callback_path(path, request.method)
        ):
            return await call_next(request)

        try:
            authenticate_request = getattr(
                auth_middleware,
                "authenticate_request",
                None,
            )
            if callable(authenticate_request):
                user_data = await authenticate_request(request)
            else:
                user_data = await auth_middleware.get_current_user(request)
            request.state.user = user_data
        except HTTPException as exc:
            logger.warning(
                "Authentication rejected request",
                extra={
                    "method": request.method,
                    "path": path,
                    "status_code": exc.status_code,
                },
            )
            return _http_error(exc)
        except AuthenticationError as exc:
            status_code = int(getattr(exc, "status_code", 401))
            message = str(getattr(exc, "message", str(exc)))
            logger.warning(
                "Authentication rejected request",
                extra={
                    "method": request.method,
                    "path": path,
                    "status_code": status_code,
                },
            )
            return _http_error(HTTPException(status_code=status_code, detail=message))
        except Exception:
            logger.exception(
                "Authentication service unavailable",
                extra={"method": request.method, "path": path},
            )
            return _http_error(
                HTTPException(
                    status_code=503,
                    detail="Authentication service unavailable",
                )
            )

        return await call_next(request)

    @app.middleware("http")
    async def canonical_authentication(request: Request, call_next):
        response = await authenticate_and_dispatch(request, call_next)
        # Apply at the existing authenticated ingress boundary, not solely
        # in the route: middleware and dependency rejection precede handlers.
        if request.url.path.rstrip("/") == "/api/communications-center/inbox/wait":
            response.headers["Cache-Control"] = "no-store"
        return response


def _include_specs(app: FastAPI, specs: Iterable[RouterSpec]) -> None:
    for spec in specs:
        app.include_router(
            spec.router,
            prefix=spec.prefix,
            tags=list(spec.tags) if spec.tags else None,
            dependencies=list(spec.dependencies) if spec.dependencies else None,
        )


def _include_optional_routers(app: FastAPI) -> None:
    for module_name, attribute, prefix, tags in OPTIONAL_ROUTERS:
        try:
            module = importlib.import_module(module_name)
            candidate = getattr(module, attribute, None)
        except ImportError:
            logger.info("Optional router unavailable: %s", module_name)
            continue

        if not isinstance(candidate, APIRouter):
            logger.warning(
                "Optional router has invalid contract: %s.%s",
                module_name,
                attribute,
            )
            continue
        app.include_router(candidate, prefix=prefix, tags=list(tags))


def wire_routers(app: FastAPI, settings: Any) -> None:
    """Mount canonical routers exactly once and install authentication."""
    configure_authentication_middleware(app)
    app.dependency_overrides[model_orchestrator_current_user] = require_runtime_admin
    _include_specs(app, CORE_ROUTERS)
    if settings.enable_personal_planner_read_api:
        app.include_router(personal_planner_router)
    if settings.enable_personal_planner_write_api:
        app.include_router(personal_planner_write_router)
    if settings.enable_personal_calendar_read_api:
        app.include_router(personal_calendar_router)
    if settings.enable_personal_calendar_write_api:
        app.include_router(personal_calendar_write_router)
    app.state.calendar_write_enabled = settings.enable_personal_calendar_write_api
    _include_optional_routers(app)
    logger.info("Canonical API routers registered")


__all__ = [
    "CORE_ROUTERS",
    "RouterSpec",
    "configure_authentication_middleware",
    "require_runtime_admin",
    "wire_routers",
]
