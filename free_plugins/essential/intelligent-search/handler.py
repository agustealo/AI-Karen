import logging
from typing import Any, Dict

from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService,
    InternetExecutionContext,
)
from ai_karen_engine.core.cortex.routing_intents import resolve_capability_decision
from ai_karen_engine.extensions.contracts import ExtensionExecutionContext
from ai_karen_engine.core.runtime.contracts import ExecutionContext
from ai_karen_engine.services.database.repositories.repository_factory import (
    get_runtime_search_article_service,
)

from ai_karen_engine.extensions.platform.core.host.base import (
    ExtensionBase,
    ExtensionContext,
    HookContext,
    HookPoint,
)

from .handlers.general_handler import GeneralHandler
from .handlers.news_handler import NewsHandler
from .handlers.docs_handler import DocsHandler
from .handlers.deep_research_handler import DeepResearchHandler
from .handlers.structured_extract_handler import StructuredExtractHandler
from .handlers.weather_handler import WeatherHandler
from .handlers.stock_market_handler import StockMarketHandler

logger = logging.getLogger(__name__)

MODE_HANDLER_MAP = {
    "general": GeneralHandler,
    "news": NewsHandler,
    "docs": DocsHandler,
    "deep_research": DeepResearchHandler,
    "structured_extract": StructuredExtractHandler,
    "weather": WeatherHandler,
    "stock_market": StockMarketHandler,
}


class WebSearchDispatcher(ExtensionBase):
    """
    Main dispatcher for web search plugin.

    Handles mode resolution and delegates to appropriate handler.
    """

    def __init__(self, manifest: Any, context: ExtensionContext):
        super().__init__(manifest, context)
        self._handlers: Dict[str, Any] = {}
        self._default_mode = "general"
        self._internet_service: InternetCapabilityService | None = None

    async def initialize(self) -> None:
        self.logger.info(
            "Initializing web search dispatcher",
            extra={
                "extension_name": getattr(
                    self.manifest, "name", self.__class__.__name__
                ),
                "available_modes": list(MODE_HANDLER_MAP.keys()),
                "default_mode": self._default_mode,
            },
        )

        try:
            self._default_mode = self._read_manifest_setting("default_mode") or "general"
            # Search provider defaults/configuration are owned by the canonical
            # search registry plus central runtime config. Do not create a
            # second provider-config authority from legacy manifest metadata.
            self._internet_service = InternetCapabilityService(
                article_service=get_runtime_search_article_service()
            )

            # Pre-initialize handlers to set up search clients
            for mode, handler_class in MODE_HANDLER_MAP.items():
                try:
                    handler = handler_class(self.manifest, self.context)
                    await handler.initialize()
                    self._handlers[mode] = handler
                    self.logger.debug(f"Handler for mode '{mode}' initialized")
                except Exception as e:
                    self.logger.error(f"Failed to initialize handler for mode '{mode}': {e}")

            self.logger.info(
                "Web search handlers initialization complete",
                extra={
                    "initialized_handlers": list(self._handlers.keys()),
                    "failed_count": len(MODE_HANDLER_MAP) - len(self._handlers),
                },
            )
        except Exception as e:
            self.logger.error(f"Critical error during web search dispatcher initialization: {e}")

    async def shutdown(self) -> None:
        self.logger.debug(
            "Shutting down web search dispatcher",
            extra={
                "extension_name": getattr(
                    self.manifest, "name", self.__class__.__name__
                ),
                "handler_count": len(self._handlers),
            },
        )

        # Shutdown all handlers
        for mode, handler in self._handlers.items():
            try:
                await handler.shutdown()
            except Exception as e:
                self.logger.warning(
                    f"Error shutting down handler {mode}: {e}",
                    extra={"mode": mode, "error": str(e)},
                )

        self._handlers.clear()

    def get_status(self) -> Dict[str, Any]:
        """Return the current status of the extension."""
        initialized = bool(self._handlers)
        all_modes_ready = len(self._handlers) == len(MODE_HANDLER_MAP)
        internet_ready = self._internet_service is not None
        return {
            "status": (
                "ready" if all_modes_ready and internet_ready
                else "degraded" if initialized else "unavailable"
            ),
            "initialized": initialized,
            "version": getattr(self.manifest, "version", "unknown"),
            "handler_count": len(self._handlers),
            "expected_handler_count": len(MODE_HANDLER_MAP),
            "internet_service_initialized": internet_ready,
            "live_search_verified": False,
        }

    async def execute_hook(
        self,
        hook_point: HookPoint,
        context: HookContext,
    ) -> Dict[str, Any]:
        if not self.supports_hook_point(hook_point):
            return {
                "success": False,
                "can_execute": False,
                "error": f"Unsupported hook point: {hook_point.value}",
                "hook_point": hook_point.value,
                "plugin_id": self._get_manifest_id(),
            }

        payload = self._extract_hook_payload(context)
        result = await self.run(self._extract_params(payload))
        return {
            "success": bool(
                result.get("success") is not False
                and result.get("status") != "error"
                and (result.get("can_execute", False) or result.get("sources"))
            ),
            "hook_point": hook_point.value,
            "result": result,
            "mode": result.get("mode"),
        }

    async def run(
        self, params: Dict[str, Any], execution_context: ExtensionExecutionContext | None = None
    ) -> Dict[str, Any]:
        safe_params = params if isinstance(params, dict) else {}
        context = safe_params.get("context")
        context = context if isinstance(context, dict) else {}
        mode = self._resolve_mode(safe_params)
        query = self._effective_mode_query(safe_params.get("query"), mode, context)
        handler = self._get_handler(mode)

        if not handler:
            return {
                "success": False,
                "can_execute": False,
                "error": f"Unknown mode: {mode}",
                "plugin_id": self._get_manifest_id(),
                "mode": mode,
                "query": query,
            }

        if not query:
            missing = "location" if mode == "weather" else "query"
            return {
                "success": False,
                "can_execute": False,
                "status": "needs_location" if mode == "weather" else "needs_query",
                "reason": f"Provide a {missing} to search.",
                "missing_requirements": ["location.current"] if mode == "weather" else ["query"],
                "plugin_id": self._get_manifest_id(),
                "mode": mode,
                "query": "",
                "results": [],
                "sources": [],
                "citations": [],
            }

        try:
            authority = (
                execution_context.runtime_authority("intelligent-search")
                if isinstance(execution_context, ExtensionExecutionContext)
                else None
            )
            standalone = (
                execution_context.standalone_search_authority(
                    "intelligent-search", payload=safe_params, transition="started",
                )
                if isinstance(execution_context, ExtensionExecutionContext) else None
            )
            if isinstance(execution_context, ExtensionExecutionContext) and authority is None:
                raise PermissionError("Governed search authority is required")
            if authority is not None and (
                self._internet_service is None or (standalone is None and mode != "general")
            ):
                raise PermissionError("Governed search acquisition is unavailable")
            prepared = await handler.prepare(query, context)

            if self._internet_service:
                try:
                    # Only the canonical executor's typed context may carry
                    # user, tenant and permission authority into search.
                    trusted_context = (
                        InternetExecutionContext(
                            user_id=execution_context.user_id,
                            tenant_id=execution_context.tenant_id,
                            session_id=execution_context.session_id,
                            conversation_id=execution_context.conversation_id,
                            correlation_id=execution_context.correlation_id,
                            request_id=execution_context.request_id,
                            permissions=tuple(execution_context.allowed_capabilities),
                        )
                        if isinstance(execution_context, ExtensionExecutionContext)
                        else None
                    )
                    authority_options = {}
                    if authority is not None:
                        plan, meter = authority
                        trusted_context = ExecutionContext(
                            user_id=execution_context.user_id,
                            tenant_id=execution_context.tenant_id,
                            session_id=execution_context.session_id,
                            conversation_id=execution_context.conversation_id,
                            correlation_id=execution_context.correlation_id,
                            request_id=execution_context.request_id,
                            policy_decision_id=plan.policy_decision_id,
                            allowed_capabilities=list(plan.allowed_capabilities),
                            budget=plan.budget,
                        )
                        authority_options = {"authorized_plan": plan, "execution_meter": meter}
                    internet_result = await self._internet_service.execute(
                        query,
                        config_override={
                            **prepared,
                            # UI crawl limits are untrusted request options, not
                            # execution identity or provider authorization.
                            **({"crawl": safe_params["crawl"]} if isinstance(safe_params.get("crawl"), dict) else {}),
                            "mode": mode,
                            "requested_mode": mode,
                        },
                        context=trusted_context,
                        **authority_options,
                    )
                    if internet_result.get("status") == "error" or internet_result.get("success") is False:
                        internet_result["can_execute"] = False
                        internet_result["success"] = False
                        internet_result.setdefault("sources", [])
                        internet_result.setdefault("results", [])
                        return internet_result

                    if internet_result.get("sources") or internet_result.get("results"):
                        internet_result.setdefault("mode", mode)
                        internet_result["can_execute"] = True
                        internet_result.setdefault("provider", "unknown")
                        internet_result.setdefault("results", [])
                        internet_result.setdefault("sources", [])
                        internet_result.setdefault("extractedData", None)
                        metadata = internet_result.get("metadata")
                        if isinstance(metadata, dict):
                            metadata.setdefault("provider", "unknown")
                        return internet_result

                    self.logger.info(
                        "InternetCapabilityService returned no live results for mode %s",
                        mode,
                    )
                    # A strategy-only handler is not a live search fallback.
                    # Preserve the real diagnostics and expose the empty result.
                    internet_result["can_execute"] = False
                    internet_result["success"] = False
                    internet_result.setdefault("sources", [])
                    internet_result.setdefault("results", [])
                    internet_result.setdefault("status", "no_results")
                    return internet_result
                except Exception as exc:
                    self.logger.warning(
                        "InternetCapabilityService failed for mode %s",
                        mode,
                        extra={"error": str(exc), "query": query},
                    )
                    return {
                        "success": False,
                        "can_execute": False,
                        "status": "error",
                        "error": str(exc),
                        "plugin_id": self._get_manifest_id(),
                        "mode": mode,
                        "query": query,
                        "sources": [],
                        "results": [],
                    }

            result = await handler.execute(prepared, query)
            result.setdefault("mode", mode)
            result["can_execute"] = bool(result.get("sources") or result.get("results"))

        except Exception as exc:
            self.logger.warning(
                "Live internet capability execution failed; returning error response",
                extra={"error": str(exc), "mode": mode, "query": query},
            )
            return {
                "success": False,
                "can_execute": False,
                "error": str(exc),
                "plugin_id": self._get_manifest_id(),
                "mode": mode,
                "query": query,
            }

        return result

    @staticmethod
    def _effective_mode_query(query: Any, mode: str, context: Dict[str, Any]) -> str:
        """Derive only missing queries from explicitly selected mode fields.

        Never synthesize market prices or source data. The same effective query
        reaches both the mode strategy and canonical internet execution owner.
        """
        normalized = " ".join(query.split()) if isinstance(query, str) else ""
        if normalized:
            return normalized

        if mode == "weather":
            location = context.get("location")
            if isinstance(location, str) and location.strip():
                return f"weather in {' '.join(location.split())[:120]}"

        if mode == "stock_market":
            for key in ("ticker", "company_name"):
                target = context.get(key)
                if isinstance(target, str) and target.strip():
                    return f"{' '.join(target.split())[:120]} stock market news"

        return ""

    def _resolve_mode(self, params: Dict[str, Any]) -> str:
        mode = params.get("mode")

        if mode == "auto":
            mode = None

        if mode is not None:
            # Explicit selection is a request contract, not a hint. Reject
            # unsupported modes rather than silently executing General search.
            return (
                mode.strip().lower().replace("-", "_")
                if isinstance(mode, str) and mode.strip()
                else "invalid_explicit_mode"
            )

        if "context" in params and isinstance(params["context"], dict):
            context_mode = params["context"].get("mode")
            if context_mode == "auto":
                context_mode = None
            if context_mode is not None:
                return (
                    context_mode.strip().lower().replace("-", "_")
                    if isinstance(context_mode, str) and context_mode.strip()
                    else "invalid_explicit_mode"
                )

        # With no explicit user-selected mode, reuse CORTEX's canonical
        # capability decision rather than a second plugin keyword classifier.
        # Only modes this plugin can execute are translated here. Other
        # capabilities remain under their own runtime execution authority.
        decision = resolve_capability_decision(str(params.get("query") or ""))
        if decision.intent == "search.weather":
            return "weather"

        manifest_default = self._read_manifest_setting("default_mode")
        if manifest_default:
            normalized = manifest_default.lower().replace("-", "_")
            if normalized in MODE_HANDLER_MAP:
                return normalized

        return self._default_mode

    def _get_handler(self, mode: str):
        # Handlers are pre-initialized in initialize()
        if mode not in MODE_HANDLER_MAP:
            return None

        return self._handlers.get(mode)

    def _extract_hook_payload(self, context: HookContext) -> Dict[str, Any]:
        data = getattr(context, "data", None)
        if isinstance(data, dict):
            return data
        return {}

    def _extract_params(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return payload or {}

    def _get_manifest_id(self) -> str:
        return (
            getattr(self.manifest, "id", None)
            or getattr(self.manifest, "plugin_id", None)
            or getattr(self.manifest, "name", None)
            or self.__class__.__name__
        )

    def _get_manifest_name(self) -> str:
        return (
            getattr(self.manifest, "name", None)
            or getattr(self.manifest, "id", None)
            or self.__class__.__name__
        )

    def _read_manifest_setting(self, field_name: str) -> Any:
        settings = getattr(self.manifest, "settings", None)
        if isinstance(settings, dict):
            return settings.get(field_name)
        return None


class MainExtension(WebSearchDispatcher):
    """Entry point for ExtensionLoader."""

    pass
