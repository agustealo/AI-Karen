"""
Web Search Tool for AI-Karen
Production-ready web search tool using InternetCapabilityService.
"""

import logging
from typing import Any, Dict, List, Optional

from ai_karen_engine.services.tooling.tool_service import BaseTool, ToolMetadata, ToolCategory, ToolParameter, List
from ai_karen_engine.services.tooling.internet_capability_service import InternetCapabilityService
from ai_karen_engine.core.runtime.contracts import (
    ActionExecutionGate,
    AuthorizedExecutionPlan,
    ExecutionContext,
    ExecutionBudgetMeter,
)
# Compatibility exports; the package catalog owns production discovery.
from ai_karen_engine.tools import get_production_tools, register_production_tools  # noqa: F401

logger = logging.getLogger(__name__)


class WebSearchTool(BaseTool):
    """Web search and internet intelligence tool plugin."""

    def __init__(self):
        super().__init__()
        self._service = None

    def _get_service(self):
        if self._service is None:
            # Both governed search entrypoints use the same configured,
            # scoped article authority. Resolve it lazily after tool admission
            # so discovery does not initialize persistence on rejected calls.
            from ai_karen_engine.services.database.repositories.repository_factory import (
                get_runtime_search_article_service,
            )

            self._service = InternetCapabilityService(
                article_service=get_runtime_search_article_service(),
            )
        return self._service

    def _create_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="web_search",
            description="Search the live internet for information, news, documentation, and data.",
            category=ToolCategory.CORE,
            version="1.0.0",
            author="AI Karen",
            parameters=[
                ToolParameter(
                    name="query",
                    type=str,
                    description="The search query or question to research",
                    required=True
                ),
                ToolParameter(
                    name="mode",
                    type=str,
                    description="Search mode: general, news, docs, deep_research, weather, stock_market",
                    required=False,
                    default="general"
                ),
                ToolParameter(
                    name="max_urls",
                    type=int,
                    description="Maximum number of sources to crawl",
                    required=False,
                    default=5
                ),
                ToolParameter(
                    name="allowed_domains",
                    type=list,
                    description="Restrict results to these domains",
                    required=False,
                    validation_rules={"min_length": 1, "max_length": 50},
                ),
                ToolParameter(
                    name="blocked_domains",
                    type=list,
                    description="Exclude these domains",
                    required=False,
                    validation_rules={"min_length": 1, "max_length": 50},
                ),
                ToolParameter(
                    name="time_range",
                    type=str,
                    description="Provider search time range",
                    required=False,
                    validation_rules={"min_length": 1, "max_length": 32},
                ),
                ToolParameter(
                    name="prefer_recent",
                    type=bool,
                    description="Prefer recently published sources",
                    required=False,
                ),
                ToolParameter(
                    name="docs_hints",
                    type=dict,
                    description="Documentation product, version and target document types",
                    required=False,
                ),
                ToolParameter(
                    name="max_subqueries",
                    type=int,
                    description="Bounded deep research query count",
                    required=False,
                ),
            ],
            return_type=dict,
            examples=[
                {
                    "description": "General search",
                    "parameters": {"query": "latest news about SpaceX Starship"}
                },
                {
                    "description": "Documentation search",
                    "parameters": {"query": "FastAPI background tasks", "mode": "docs"}
                }
            ],
            tags=["search", "internet", "web", "research", "news"],
            timeout=60
        )

    async def _execute(self, parameters: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Any:
        query = parameters["query"]
        mode = parameters.get("mode", "general")
        max_urls = parameters.get("max_urls", 5)
        config_override = {"mode": mode, "max_urls": max_urls}
        for key in ("allowed_domains", "blocked_domains"):
            if key not in parameters:
                continue
            domains = parameters[key]
            if not isinstance(domains, list) or not 1 <= len(domains) <= 50 or any(
                not isinstance(domain, str) or not domain.strip() or len(domain) > 253
                for domain in domains
            ):
                raise ValueError(f"Invalid {key} restriction")
            config_override[key] = domains
        for key in ("time_range", "prefer_recent"):
            if key in parameters:
                config_override[key] = parameters[key]
        if "docs_hints" in parameters:
            if mode != "docs" or not isinstance(parameters["docs_hints"], dict):
                raise ValueError("Documentation hints require docs mode")
            config_override["docs_hints"] = parameters["docs_hints"]
        if "max_subqueries" in parameters:
            count = parameters["max_subqueries"]
            if mode != "deep_research" or type(count) is not int or not 1 <= count <= 5:
                raise ValueError("Invalid deep research subquery limit")
            config_override["max_subqueries"] = count
        if mode == "weather" and any(
            key in config_override
            for key in ("allowed_domains", "blocked_domains", "time_range", "prefer_recent")
        ):
            raise ValueError("Weather observations do not support web source restrictions")

        # A serialized tool request, even from an authenticated HTTP caller,
        # is not the original RuntimePolicy grant. Standalone consumers use
        # the governed Search plugin ingress; no child grant is minted here.
        from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionContext

        raw_context = dict(context or {})
        authorized_plan = raw_context.get("authorized_plan")
        meter = raw_context.get("execution_meter")
        runtime_context = raw_context.get("runtime_search_context")
        if (
            not isinstance(authorized_plan, AuthorizedExecutionPlan)
            or not isinstance(meter, ExecutionBudgetMeter)
            or not isinstance(runtime_context, ChatExecutionContext)
            or not runtime_context.is_runtime_model_plan_authorized(authorized_plan, meter)
            or "web_search" not in authorized_plan.allowed_tools
            or "web.search" not in authorized_plan.allowed_capabilities
            or raw_context.get("policy_decision_id") != authorized_plan.policy_decision_id
            or any(
                raw_context.get(key) != getattr(runtime_context, key)
                for key in (
                    "user_id", "tenant_id", "session_id", "correlation_id",
                    "request_id", "conversation_id",
                )
            )
        ):
            raise PermissionError("Original runtime search authority required; use Chat or Search workspace.")
        runtime_context.require_authenticated_user()
        if not await ActionExecutionGate.authorize(authorized_plan, "web_search"):
            raise PermissionError("Runtime search execution denied.")
        if (
            meter.exhausted
            or meter.tool_calls <= 0
            or await meter.remaining_admitted_duration_ms() <= 0
        ):
            raise PermissionError("Original search execution budget exhausted.")

        execution_context = ExecutionContext(
            request_id=runtime_context.request_id,
            correlation_id=runtime_context.correlation_id,
            user_id=runtime_context.user_id,
            tenant_id=runtime_context.tenant_id,
            session_id=runtime_context.session_id,
            conversation_id=runtime_context.conversation_id,
            policy_decision_id=authorized_plan.policy_decision_id,
            allowed_capabilities=list(authorized_plan.allowed_capabilities),
            budget=authorized_plan.budget,
        )

        service = self._get_service()
        result = await service.execute(
            query,
            config_override=config_override,
            context=execution_context,
            authorized_plan=authorized_plan,
            execution_meter=meter,
        )

        return result
