from __future__ import annotations

"""Application lifecycle ownership for the canonical Runtime services.

The FastAPI lifespan is the process lifecycle boundary. Runtime composition,
ChatRuntime, ChatRuntimeControlPlane, and long-lived model-download worker are
attached to ``app.state`` here so startup owns the live service graph and
shutdown drains workers before database teardown.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

logger = logging.getLogger(__name__)

_RUNTIME_ATTACHED_STATE_KEY = "_canonical_runtime_attached"
_RUNTIME_SHUTDOWN_STATE_KEY = "_canonical_runtime_shutdown"
_REDIS_LIFESPAN_OWNED_KEY = "_canonical_redis_lifespan_owned"


async def initialize_application_redis(app: FastAPI) -> None:
    """Initialize the one canonical Redis manager before runtime composition.

    A failed required Redis connection leaves /ready unready. Optional
    Communications invalidation alone does not change global readiness;
    its transport fails closed and the inbox retains canonical polling.
    Neither path replaces Redis with a second local in-process store.
    """
    from ai_karen_engine.core.runtime.operational_health import (
        OperationalHealthService,
    )

    settings = getattr(app.state, "settings", None)
    environment = str(getattr(settings, "environment", "development"))
    if not OperationalHealthService.redis_lifecycle_enabled(environment=environment):
        return
    if getattr(app.state, _REDIS_LIFESPAN_OWNED_KEY, False):
        return

    try:
        from ai_karen_engine.platform.memory.redis import get_redis_manager

        manager = get_redis_manager()
        # Track ownership as soon as the manager is acquired, including when
        # a connection attempt fails. This keeps partial pools cleanup-safe.
        app.state.redis_connection_manager = manager
        setattr(app.state, _REDIS_LIFESPAN_OWNED_KEY, True)
        ready = await asyncio.wait_for(manager.is_healthy(), timeout=3.0)
        if not ready:
            ready = await asyncio.wait_for(manager.initialize(), timeout=5.0)
        logger.info(
            "Canonical Redis runtime startup inspected",
            extra={"component": "redis", "status": "ready" if ready else "degraded"},
        )
    except Exception as exc:
        # Required consumers still gate readiness through the same manager.
        # Optional hints fail closed without blocking unrelated requests.
        # Do not expose Redis URLs, credentials, or exception messages.
        logger.warning(
            "Canonical Redis runtime startup degraded",
            extra={"component": "redis", "error_type": type(exc).__name__},
        )


async def shutdown_application_redis(app: FastAPI) -> None:
    """Close only the Redis singleton owned by this application lifespan."""
    if not getattr(app.state, _REDIS_LIFESPAN_OWNED_KEY, False):
        return
    try:
        from ai_karen_engine.platform.memory.redis import shutdown_redis_manager

        await shutdown_redis_manager()
    except Exception as exc:
        logger.warning(
            "Canonical Redis runtime shutdown degraded",
            extra={"component": "redis", "error_type": type(exc).__name__},
        )
    finally:
        app.state.redis_connection_manager = None
        setattr(app.state, _REDIS_LIFESPAN_OWNED_KEY, False)


async def initialize_application_channel_host(app: FastAPI) -> None:
    """Attach explicitly opted-in channel transport dependencies, never activate tenants."""
    from ai_karen_engine.config.channels import load_channel_host_settings
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        get_direct_capability_executor,
    )

    settings = load_channel_host_settings()
    # Keep the public provider webhook entirely unavailable by default.
    app.state.channel_ingress_service = None
    app.state.channel_host_services = None
    get_direct_capability_executor().bind_channel_host(None)
    if not settings.enabled:
        return

    import httpx

    from ai_karen_engine.extensions.plugin_kernel import PluginKernel
    from ai_karen_engine.persistence.repositories.channel_repository import (
        SqlChannelRepository,
    )
    from ai_karen_engine.services.channels.host import ChannelHostServices
    from ai_karen_engine.services.identity_vault.credential_vault_service import (
        CredentialVaultService,
    )

    existing_kernel = getattr(app.state, "plugin_kernel", None)
    existing_vault = getattr(app.state, "credential_vault_service", None)
    if existing_kernel is not None and not isinstance(existing_kernel, PluginKernel):
        raise RuntimeError("Canonical PluginKernel ownership is invalid")
    if existing_vault is not None and not isinstance(
        existing_vault, CredentialVaultService
    ):
        raise RuntimeError("Canonical Identity Vault ownership is invalid")
    kernel = existing_kernel or PluginKernel(PluginKernel.canonical_extensions_root())
    vault = existing_vault or CredentialVaultService()
    client = httpx.AsyncClient(
        timeout=settings.http_timeout_seconds,
        trust_env=False,
        follow_redirects=False,
    )
    host = ChannelHostServices(
        settings=settings, kernel=kernel, vault=vault,
        repository=SqlChannelRepository(), http_client=client,
        chat_runtime=getattr(app.state, "chat_runtime", None),
        owns_kernel=existing_kernel is None,
        owns_vault=existing_vault is None,
    )
    await host.initialize()
    if (host.ingress is None or host.activation is None
            or host.execution is None or host.delivery is None):
        await host.shutdown()
        raise RuntimeError("Configured channel host did not attach its services")

    # Mount only after every configured adapter is verified and bound. HTTP
    # requests never select a plugin, vault actor, model, or generic executor.
    app.state.plugin_kernel = kernel
    app.state.credential_vault_service = vault
    app.state._channel_host_owns_kernel = existing_kernel is None
    app.state._channel_host_owns_vault = existing_vault is None
    app.state.channel_host_services = host
    app.state.channel_ingress_service = host.ingress
    get_direct_capability_executor().bind_channel_host(host)
    logger.info(
        "Canonical channel host attached",
        extra={"installed_transports": len(settings.installations),
               "tenant_connections_auto_started": 0},
    )


async def _warm_postgres_connection_pool(
    *, concurrency: int = 4, timeout_seconds: float = 5.0
) -> bool:
    """Establish bounded initial asyncpg connections on the canonical PostgresEngine.

    Prevents cold-pool first-request NeuroRecall 300ms cancellation storms after
    process restart without relaxing recall budgets or adding a second pool.
    Never performs model inference or blocks application startup on DB outage.
    """
    import asyncio
    from sqlalchemy import text
    from ai_karen_engine.persistence.postgres import get_postgres_engine

    async def _ping() -> None:
        engine = get_postgres_engine()
        async with engine.get_async_session() as session:
            await session.execute(text("SELECT 1"))

    try:
        async with asyncio.timeout(timeout_seconds):
            # TaskGroup cancels and awaits all sibling pings if one fails.
            # gather() alone propagates early failures but leaves siblings
            # running after this bounded startup check returns.
            async with asyncio.TaskGroup() as group:
                for _ in range(max(1, concurrency)):
                    group.create_task(_ping())
        logger.info(
            "postgres_pool_warmup_ready",
            extra={"connections": max(1, concurrency)},
        )
        return True
    except Exception as exc:
        logger.warning(
            "postgres_pool_warmup_degraded",
            extra={"error_type": type(exc).__name__},
        )
        return False


async def initialize_application_runtime(app: FastAPI) -> None:
    """Attach canonical Runtime services to the application lifecycle."""
    if getattr(app.state, _RUNTIME_ATTACHED_STATE_KEY, False) and not getattr(
        app.state, _RUNTIME_SHUTDOWN_STATE_KEY, False
    ):
        return

    from ai_karen_engine.config.model_download import load_model_download_worker_settings
    from ai_karen_engine.core.langgraph_orchestrator import (
        create_orchestrator,
        set_default_orchestrator,
    )
    from ai_karen_engine.core.model_runtime.model_download_control_service import (
        get_model_download_control_service,
    )
    from ai_karen_engine.core.model_runtime.model_download_worker import ModelDownloadWorker
    from ai_karen_engine.core.runtime.chat_runtime import get_chat_runtime
    from ai_karen_engine.core.runtime.chat_runtime_control_plane import (
        get_chat_runtime_control_plane,
    )
    from ai_karen_engine.core.runtime.composition import get_runtime_composition
    from ai_karen_engine.integrations.memory.profile_service import get_profile_service

    # Publish enabled provider records before the runtime or extension layer
    # can ask for a provider. The registry projection is the execution view:
    # disabled, uncredentialed or mismatched records publish nothing, so a
    # restart never resurrects an unqualified endpoint.
    from ai_karen_engine.core.model_runtime.provider_registry_service import (
        get_provider_registry_service,
    )

    try:
        published = get_provider_registry_service().sync_persisted_provider_endpoints()
        logger.info(
            "Provider registry startup sync: %s",
            ", ".join(endpoint.provider_id for endpoint in published) or "none",
        )
    except Exception as exc:
        logger.warning(
            "Provider registry startup sync degraded",
            extra={"error_type": type(exc).__name__},
        )

    composition = get_runtime_composition()
    workflow_orchestrator = create_orchestrator(profile_service=get_profile_service())
    set_default_orchestrator(workflow_orchestrator)
    control_plane = await get_chat_runtime_control_plane()
    if not getattr(control_plane, "_initialized", False):
        await control_plane.initialize()
    await _warm_postgres_connection_pool()
    chat_runtime = get_chat_runtime()

    model_download_service = get_model_download_control_service()
    await model_download_service.initialize()
    model_download_worker = ModelDownloadWorker(
        model_download_service,
        load_model_download_worker_settings(),
    )
    await model_download_worker.start()

    app.state.runtime_composition = composition
    app.state.workflow_orchestrator = workflow_orchestrator
    app.state.chat_runtime = chat_runtime
    app.state.chat_runtime_control_plane = control_plane
    app.state.model_download_control_service = model_download_service
    app.state.model_download_worker = model_download_worker
    setattr(app.state, _RUNTIME_SHUTDOWN_STATE_KEY, False)
    try:
        await initialize_application_channel_host(app)
    except BaseException:
        # Startup failure must not leak the already-started model download worker.
        await shutdown_application_runtime(app)
        raise
    # This is the canonical production lifespan. The older startup helper's
    # optional voice hook is not invoked through create_application_lifespan.
    # Register only explicitly opted-in, locally healthy engines here.
    from ai_karen_engine.services.voice_runtime import configure_local_voice_runtime

    try:
        await configure_local_voice_runtime()
    except Exception as exc:
        # Transcription remains an optional host-configured engine. Synthesis
        # must be authorized through the chosen governed modality owner;
        # the retired Piper implementation must not be initialized here.
        logger.warning(
            "Optional local voice transcription initialization unavailable",
            extra={"voice_mode": "transcription", "error_type": type(exc).__name__},
        )

    setattr(app.state, _RUNTIME_ATTACHED_STATE_KEY, True)

    logger.info("Canonical application Runtime services attached")


async def shutdown_application_runtime(app: FastAPI) -> None:
    """Stop application-owned Runtime and database resources exactly once."""
    if getattr(app.state, _RUNTIME_SHUTDOWN_STATE_KEY, False):
        return

    # Revoke ingress synchronously before any transport or database teardown.
    # Old public routes then return 503 even during shutdown/draining.
    app.state.channel_ingress_service = None
    from ai_karen_engine.core.runtime.direct_capability_executor import (
        get_direct_capability_executor,
    )
    get_direct_capability_executor().bind_channel_host(None)
    host = getattr(app.state, "channel_host_services", None)
    app.state.channel_host_services = None
    if host is not None:
        try:
            await host.shutdown()
        except Exception as exc:
            logger.warning(
                "Channel host shutdown degraded",
                extra={"error_type": type(exc).__name__},
            )

    if getattr(app.state, "_channel_host_owns_kernel", False):
        app.state.plugin_kernel = None
    if getattr(app.state, "_channel_host_owns_vault", False):
        app.state.credential_vault_service = None
    app.state._channel_host_owns_kernel = False
    app.state._channel_host_owns_vault = False

    # Revoke both local engines and wait for in-flight model inference before
    # process resources are torn down. No voice capability survives shutdown.
    try:
        from ai_karen_engine.services.voice_runtime import shutdown_local_voice_runtime

        await shutdown_local_voice_runtime()
    except Exception as exc:
        logger.warning(
            "Local voice shutdown degraded",
            extra={"error_type": type(exc).__name__},
        )

    model_download_worker = getattr(app.state, "model_download_worker", None)
    if model_download_worker is not None:
        try:
            await model_download_worker.stop()
        except Exception as exc:
            logger.warning("Model download worker shutdown degraded: %s", exc)

    control_plane = getattr(app.state, "chat_runtime_control_plane", None)
    if control_plane is not None:
        try:
            await control_plane.shutdown()
        except Exception as exc:
            logger.warning("Runtime ControlPlane shutdown degraded: %s", exc)

    try:
        from ai_karen_engine.services.database.database_config import get_database_config

        settings = getattr(app.state, "settings", None)
        database_config = get_database_config(settings)
        await database_config.cleanup()
    except Exception as exc:
        logger.warning("Database cleanup degraded during application shutdown: %s", exc)

    setattr(app.state, _RUNTIME_SHUTDOWN_STATE_KEY, True)
    logger.info("Canonical application Runtime services shut down")


def create_application_lifespan(settings: Any):
    """Create the canonical app lifespan around existing service startup."""
    from ai_karen_engine.config.database import require_database_recovery_not_held
    from ai_karen_engine.server.startup import on_shutdown, on_startup

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Outside the cleanup/degraded startup boundary: nothing was acquired.
        require_database_recovery_not_held()
        from ai_karen_engine.core.runtime.operational_health import (
            OperationalHealthService,
        )

        # The explicit application environment must also validate cached Medusa
        # configuration before any startup side effects or request admission.
        OperationalHealthService.redis_durability_required(
            environment=str(getattr(settings, "environment", "development")),
        )
        try:
            # Register existing declarative capability contracts before any
            # extension or request can reference them. No model is loaded.
            from ai_karen_engine.core.ai_runtime.default_capabilities import register_default_capabilities

            register_default_capabilities()
            await on_startup(settings, app)
            # One Redis singleton, initialized before memory or session users
            # are attached to the application Runtime.
            await initialize_application_redis(app)
            await initialize_application_runtime(app)
            yield
        finally:
            try:
                await shutdown_application_runtime(app)
            finally:
                try:
                    await shutdown_application_redis(app)
                finally:
                    await on_shutdown(app)

    return lifespan


__all__ = [
    "create_application_lifespan",
    "initialize_application_redis",
    "shutdown_application_redis",
    "initialize_application_channel_host",
    "initialize_application_runtime",
    "shutdown_application_runtime",
]
