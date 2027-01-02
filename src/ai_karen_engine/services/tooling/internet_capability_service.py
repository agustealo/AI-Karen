"""
Internet Capability Service.

Karen-grade live internet intelligence pipeline.

Responsibilities:
- Validate and normalize a live-search request.
- Enforce prompt-first retrieval planning.
- Use centralized search/crawl clients instead of brittle plugin imports.
- Execute search, crawl, rank, citation, and diagnostics.
- Return a stable, UI-safe, orchestrator-safe response contract.
- Preserve graceful degraded behavior when search/crawl providers fail.

This service does NOT:
- Decide final assistant wording.
- Bypass RBAC.
- Directly call LLM providers.
- Persist chat messages.
- Own route-level HTTP concerns.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple
from urllib.parse import parse_qs, unquote, urldefrag, urljoin, urlparse

from prometheus_client import Counter, Histogram

from ..search.evidence_graph_projection import (
    MAX_EVIDENCE_PASSAGE_CHARS, MAX_EVIDENCE_PASSAGES, MAX_EVIDENCE_SOURCES, project_search_evidence_graph,
)
from ..search.search_query_planner import SearchQueryPlanner
from ..search.search_result_processor import SearchResultProcessor
from ..search.structured_extraction import (
    PageExtraction, SemanticExtractionUnqualified, extract_page, extraction_spec,
)
from ..search.web_search_provider_registry import WebSearchProviderRegistry
from ..search.web_search_client import (
    WebSearchClient, normalize_search_time_range, reported_publication_date,
)
from ...config.config_manager import get_config_value
from ...core.runtime.contracts import ActionExecutionGate, AuthorizedExecutionPlan, ExecutionBudget, ExecutionBudgetMeter, ExecutionContext
from ...core.runtime.policy.runtime_policy import PolicyEvaluationRequest, RuntimePolicyEnforcer
from ...integrations.web.crawl4ai_integration import Crawl4AIIntegration

logger = logging.getLogger(__name__)


INTERNET_SEARCH_REQUESTS = Counter(
    "karen_internet_capability_requests_total",
    "Total internet capability requests.",
    ["mode", "status", "degraded"],
)

INTERNET_SEARCH_LATENCY = Histogram(
    "karen_internet_capability_latency_seconds",
    "Internet capability request latency in seconds.",
    ["mode", "degraded"],
)

INTERNET_SEARCH_SOURCES = Histogram(
    "karen_internet_capability_sources_count",
    "Number of live sources returned by internet capability.",
    ["mode", "degraded"],
)


@dataclass(frozen=True)
class InternetExecutionContext:
    """
    Runtime context supplied by orchestrator/plugin layer.

    user_id/tenant_id/session_id are optional here because this capability can be
    used by admin diagnostics and internal workers, but callers that have identity
    context should always provide it.
    """

    user_id: Optional[str] = None
    tenant_id: Optional[str] = None
    session_id: Optional[str] = None
    conversation_id: Optional[str] = None
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    source: str = "internet_capability"
    role: str = "user"
    permissions: Sequence[str] = field(default_factory=tuple)
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InternetSearchRequest:
    """
    Stable internal request model.

    The API/plugin layer may pass dictionaries, but this service normalizes to
    this model before executing.
    """

    query: str
    mode: Optional[str] = None
    requested_mode: Optional[str] = None
    max_urls: Optional[int] = None
    depth: Optional[int] = None
    freshness_bias: Optional[float] = None
    query_strategy: Optional[str] = None
    max_subqueries: Optional[int] = None
    docs_product: Optional[str] = None
    docs_version: Optional[str] = None
    docs_target_doc_types: Tuple[str, ...] = ()
    market_ticker: Optional[str] = None
    market_company: Optional[str] = None
    prefer_recent: Optional[bool] = None
    prefer_official_sources: Optional[bool] = None
    allow_forum_results: Optional[bool] = None
    allowed_domains: Optional[List[str]] = None
    blocked_domains: Optional[List[str]] = None
    time_range: Optional[str] = None
    published_after: Optional[str] = None
    published_before: Optional[str] = None
    bypass_cache: bool = False
    timeout_seconds: float = 30.0
    crawl_concurrency: int = 5
    crawl_enabled: bool = False
    crawl_max_pages: Optional[int] = None
    crawl_max_depth: Optional[int] = None
    crawl_allowed_domains: Optional[List[str]] = None
    crawl_blocked_domains: Optional[List[str]] = None
    sources: Optional[List[str]] = None
    content_limits: Optional[Dict[str, Any]] = None
    extraction: Optional[Dict[str, Any]] = None

    @classmethod
    def from_payload(
        cls,
        query: str,
        payload: Optional[Mapping[str, Any]] = None,
    ) -> "InternetSearchRequest":
        safe_payload = dict(payload or {})
        normalized_query = " ".join((query or "").split())

        if not normalized_query:
            raise ValueError("Internet search query cannot be empty.")

        max_urls = safe_payload.get("max_urls")
        if max_urls is not None:
            max_urls = max(1, min(int(max_urls), 25))

        crawl_concurrency = safe_payload.get("crawl_concurrency", 5)
        crawl_concurrency = max(1, min(int(crawl_concurrency), 10))

        timeout_seconds = safe_payload.get("timeout_seconds", 30.0)
        timeout_seconds = max(3.0, min(float(timeout_seconds), 90.0))

        # Mode handlers have always emitted these structured policies. Read
        # them here, at the canonical request-normalization boundary, rather
        # than adding another runtime strategy adapter or trusting UI hints
        # as user, tenant, or capability authority.
        def nested_policy(name: str) -> Mapping[str, Any]:
            value = safe_payload.get(name)
            return value if isinstance(value, Mapping) else {}

        search_profile = nested_policy("search_profile")
        domain_policy = nested_policy("domain_policy")
        time_policy = nested_policy("time_policy")
        crawl_policy = nested_policy("crawl")
        research_plan = nested_policy("research_plan")
        docs_hints = nested_policy("docs_hints")
        market_profile = nested_policy("market_profile")
        raw_subqueries = safe_payload.get("max_subqueries", research_plan.get("max_subqueries"))
        if raw_subqueries is not None and (
            isinstance(raw_subqueries, bool) or not isinstance(raw_subqueries, int)
            or not 1 <= raw_subqueries <= 5
        ):
            raise ValueError("max_subqueries must be an integer between 1 and 5.")

        # Keep retrieval selectors distinct; a version token and a product
        # name carry different ranking meaning. Neither is proof of authority.
        def retrieval_hint(value: Any, kind: str) -> Optional[str]:
            if value is None:
                return None
            if not isinstance(value, str) or len(value) > 160:
                raise ValueError(f"{kind} query hints must be bounded strings.")
            return " ".join(value.split()) or None

        raw_doc_types = docs_hints.get("target_doc_types") or []
        if not isinstance(raw_doc_types, (list, tuple)):
            raise ValueError("Documentation type hints must be a list.")
        doc_types = tuple(dict.fromkeys(
            hint for value in raw_doc_types[:5]
            if (hint := retrieval_hint(value, "Documentation")) is not None
        ))
        search_mode = safe_payload.get("mode")
        crawl_enabled = bool(crawl_policy.get("enabled", safe_payload.get("crawl_enabled", False)))
        raw_pages = crawl_policy.get("max_pages", safe_payload.get("crawl_max_pages"))
        raw_depth = crawl_policy.get("max_depth", safe_payload.get("crawl_max_depth"))
        # Assistant-facing general search must acquire at least a bounded slice
        # of the discovered pages: discovery snippets alone can be shown but
        # never synthesized or cited. Explicit crawl policy still wins.
        if (
            str(search_mode) == "general"
            and not crawl_policy
            and "crawl_enabled" not in safe_payload
        ):
            crawl_enabled = True
            if raw_pages is None:
                # One fresh page is enough to ground a chat answer and leaves
                # the shared external-request budget headroom for discovery
                # plus an in-page redirect chain. Additional pages remain an
                # explicit crawl policy.
                raw_pages = 1
            if raw_depth is None:
                # Fetch the discovered result pages themselves. Same-site link
                # expansion is an explicit crawl policy, not a chat default.
                raw_depth = 0
        # The authorized external-request budget remains the final limit.
        crawl_pages = max(1, min(int(raw_pages), 25)) if raw_pages is not None else None
        crawl_depth = max(0, min(int(raw_depth), 5)) if raw_depth is not None else (
            1 if crawl_enabled else 0
        )
        extraction = safe_payload.get("extraction")
        if isinstance(extraction, Mapping):
            extraction = dict(extraction)
            schema = extraction.get("schema")
            if isinstance(schema, str) and schema.strip():
                if len(schema) > 16_384:
                    raise ValueError("Extraction schema exceeds the supported size.")
                try:
                    parsed_schema = json.loads(schema)
                except json.JSONDecodeError as exc:
                    raise ValueError("Extraction schema must be valid JSON.") from exc
                if not isinstance(parsed_schema, (dict, list)):
                    raise ValueError("Extraction schema must be an object or field list.")
                extraction["schema"] = parsed_schema
            elif isinstance(schema, str):
                extraction["schema"] = None

        cache_enabled = crawl_policy.get("use_cache")
        bypass_cache = (not cache_enabled) if isinstance(cache_enabled, bool) else bool(
            safe_payload.get("bypass_cache", False)
        )

        def policy_option(key: str, policy: Mapping[str, Any]) -> Any:
            return safe_payload.get(key, policy.get(key))

        return cls(
            query=normalized_query,
            mode=safe_payload.get("mode"),
            requested_mode=safe_payload.get("requested_mode"),
            max_urls=max_urls,
            depth=safe_payload.get("depth"),
            freshness_bias=safe_payload.get("freshness_bias"),
            query_strategy=safe_payload.get("query_strategy"),
            max_subqueries=raw_subqueries,
            docs_product=retrieval_hint(docs_hints.get("product"), "Documentation"),
            docs_version=retrieval_hint(docs_hints.get("version"), "Documentation"),
            docs_target_doc_types=doc_types,
            market_ticker=(retrieval_hint(market_profile.get("ticker"), "Market") or "").upper() or None,
            market_company=retrieval_hint(market_profile.get("company_name"), "Market"),
            prefer_recent=policy_option("prefer_recent", search_profile),
            prefer_official_sources=policy_option("prefer_official_sources", search_profile),
            allow_forum_results=policy_option("allow_forum_results", search_profile),
            allowed_domains=_normalize_domain_list(policy_option("allowed_domains", domain_policy)),
            blocked_domains=_normalize_domain_list(policy_option("blocked_domains", domain_policy)),
            time_range=normalize_search_time_range(policy_option("time_range", time_policy)),
            published_after=policy_option("published_after", time_policy),
            published_before=policy_option("published_before", time_policy),
            bypass_cache=bypass_cache,
            timeout_seconds=timeout_seconds,
            crawl_concurrency=crawl_concurrency,
            crawl_enabled=crawl_enabled,
            crawl_max_pages=crawl_pages,
            crawl_max_depth=crawl_depth,
            crawl_allowed_domains=_normalize_domain_list(crawl_policy.get("include_domains")),
            crawl_blocked_domains=_normalize_domain_list(crawl_policy.get("exclude_domains")),
            sources=safe_payload.get("sources"),
            content_limits=safe_payload.get("content_limits"),
            extraction=extraction,
        )

    def strategy_overrides(self) -> Dict[str, Any]:
        values: Dict[str, Any] = {
            "max_urls": self.max_urls,
            "depth": self.depth,
            "freshness_bias": self.freshness_bias,
            "query_strategy": self.query_strategy,
            "prefer_recent": self.prefer_recent,
            "prefer_official_sources": self.prefer_official_sources,
            "allow_forum_results": self.allow_forum_results,
            "allowed_domains": self.allowed_domains,
            "blocked_domains": self.blocked_domains,
            "time_range": self.time_range,
            "published_after": self.published_after,
            "published_before": self.published_before,
            "crawl_enabled": self.crawl_enabled,
            "crawl_max_pages": self.crawl_max_pages,
            "crawl_max_depth": self.crawl_max_depth,
            "sources": self.sources,
            "content_limits": self.content_limits,
        }
        return {key: value for key, value in values.items() if value is not None}


class SearchResultItem(Protocol):
    url: str


class SearchResponse(Protocol):
    results: Sequence[SearchResultItem]


class AsyncSearchClient(Protocol):
    async def __aenter__(self) -> "AsyncSearchClient":
        ...

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        ...

    async def search(
        self,
        query: str,
        max_results: int,
        time_range: Optional[str] = None,
        **kwargs: Any,
    ) -> SearchResponse:
        ...


class InternetCapabilityService:
    """
    Karen internet intelligence engine.

    Canonical pipeline:
    1. Normalize request.
    2. Classify mode.
    3. Generate prompt-first query plan.
    4. Acquire candidate URLs.
    5. Crawl pages.
    6. Process, rank, denoise.
    7. Build citations/sources/results.
    8. Return stable diagnostics.
    """

    def __init__(
        self,
        *,
        planner: Optional[SearchQueryPlanner] = None,
        crawler: Optional[Crawl4AIIntegration] = None,
        processor: Optional[SearchResultProcessor] = None,
        search_client: Optional[AsyncSearchClient] = None,
        search_client_factory: Optional[Any] = None,
        provider_registry: Optional[WebSearchProviderRegistry] = None,
        search_settings: Optional[Mapping[str, Any]] = None,
        policy_enforcer: Optional[RuntimePolicyEnforcer] = None,
        action_gate: Optional[ActionExecutionGate] = None,
        default_max_urls: int = 5,
        max_expanded_queries: int = 5,
        article_service: Optional[Any] = None,
    ) -> None:
        self.planner = planner or SearchQueryPlanner()
        self.crawler = crawler or Crawl4AIIntegration()
        self.processor = processor or SearchResultProcessor()
        self.article_service = article_service
        self.search_client = search_client
        self.search_client_factory = search_client_factory
        if provider_registry is not None:
            self.provider_registry = provider_registry
        else:
            manifest_search = dict(search_settings or {})
            runtime_search = get_config_value("search", {})
            runtime_search = (
                dict(runtime_search)
                if isinstance(runtime_search, Mapping)
                else {}
            )

            # Manifest settings are plugin bootstrap defaults. Central runtime
            # config is the operator authority and overrides them per provider.
            configured_search: Dict[str, Any] = {
                name: dict(value)
                for name, value in manifest_search.items()
                if isinstance(value, Mapping)
            }
            for name, value in runtime_search.items():
                if not isinstance(value, Mapping):
                    continue
                configured_search.setdefault(name, {}).update(dict(value))

            self.provider_registry = WebSearchProviderRegistry(
                settings={"search": configured_search}
            )
        self.policy_enforcer = policy_enforcer
        self.action_gate = action_gate
        self.default_max_urls = max(1, min(int(default_max_urls), 25))
        self.max_expanded_queries = max(1, min(int(max_expanded_queries), 5))

    async def execute(
        self,
        query: str,
        config_override: Optional[Dict[str, Any]] = None,
        context: Optional[ExecutionContext] = None,
        authorized_plan: Optional[AuthorizedExecutionPlan] = None,
        *,
        execution_meter: Optional[ExecutionBudgetMeter] = None,
    ) -> Dict[str, Any]:
        """
        Execute a full live internet intelligence cycle.

        This method intentionally preserves the old signature:
            execute(query, config_override=None)

        It adds optional context/plan for RBAC/audit/telemetry integration without
        breaking existing plugin callers.
        """

        start_time = time.perf_counter()
        request = InternetSearchRequest.from_payload(query, config_override)
        execution_context = self._normalize_context(context)

        mode = self._resolve_mode(request)
        if mode is None:
            return {
                "query": request.query,
                "mode": None,
                "status": "error",
                "success": False,
                "can_execute": False,
                "reason": "Search mode is unsupported or the request is not eligible for public search.",
                "sources": [],
                "results": [],
                "citations": [],
            }
        strategy = self._resolve_strategy(mode, request)
        expanded_queries = self._plan_discovery_queries(request, mode)

        degraded = False
        warnings: List[str] = []
        urls: List[str] = []
        crawl_results: List[Dict[str, Any]] = []
        processed_chunks: List[Dict[str, Any]] = []
        search_providers: List[str] = []
        discovered_sources: List[Dict[str, Any]] = []
        research_hits: List[List[str]] = []
        crawl_attempts: List[str] = []
        crawl_elapsed_ms = 0
        effective_timeout = request.timeout_seconds

        logger.info(
            "internet_capability.started",
            extra={
                "correlation_id": execution_context.correlation_id,
                "request_id": execution_context.request_id,
                "user_id": execution_context.user_id,
                "tenant_id": execution_context.tenant_id,
                "mode": mode,
                "query": request.query,
            },
        )

        try:
            await self._authorize(execution_context, authorized_plan)
            if execution_meter is not None and (
                not isinstance(execution_meter, ExecutionBudgetMeter)
                or authorized_plan is None
                or execution_meter.budget is not authorized_plan.budget
                or not execution_meter.retains_initial_budget_limits()
                or not authorized_plan.matches_execution_scope(
                    user_id=execution_context.user_id,
                    tenant_id=execution_context.tenant_id,
                    session_id=execution_context.session_id,
                    policy_decision_id=execution_context.policy_decision_id,
                )
            ):
                raise PermissionError("Invalid search execution meter.")
            budget = execution_context.budget or (authorized_plan.budget if authorized_plan else None)
            if budget is not None and budget.max_external_requests <= 0:
                raise PermissionError("External request budget exhausted.")

            if mode == "structured_extract":
                try:
                    extraction_spec(request.extraction)
                except ValueError as exc:
                    return {
                        "query": request.query, "mode": mode, "status": "error",
                        "success": False, "can_execute": False, "reason": str(exc),
                        **({"error_code": "semantic_extraction_unqualified"}
                           if isinstance(exc, SemanticExtractionUnqualified) else {}),
                        "sources": [], "results": [], "citations": [], "extractedData": None,
                    }

            if mode == "weather":
                from ..search.weather_observation_provider import fetch_weather_observation
                try:
                    observation = await fetch_weather_observation(
                        request.query,
                        **({"execution_meter": execution_meter} if execution_meter is not None else {}),
                    )
                    return {
                        "query": request.query,
                        "mode": "weather",
                        "status": "ok",
                        "extractedData": observation,
                        "sources": [{"url": observation["source_url"], "title": "Open-Meteo forecast",
                                     "snippet": "Live forecast data for " + observation["location"]}],
                        "results": [],
                        "citations": [{"url": observation["source_url"], "title": "Open-Meteo"}],
                        "provider": "open_meteo",
                        "metadata": {
                            "provider": "open_meteo",
                            "degraded": False,
                            "correlation_id": execution_context.correlation_id,
                            "request_id": execution_context.request_id,
                        },
                    }
                except PermissionError:
                    # Preserve canonical execution denial, not provider failure.
                    raise
                except ValueError as exc:
                    # Missing or invalid place is an input requirement, not a
                    # failed weather observation. Never retry through web search.
                    return {
                        "query": request.query, "mode": "weather",
                        "status": "needs_location", "success": False,
                        "can_execute": False,
                        "reason": str(exc),
                        "missing_requirements": ["location.current"],
                        "results": [], "sources": [], "citations": [],
                        "extractedData": None, "provider": "open_meteo",
                        "metadata": {
                            "provider": "open_meteo", "degraded": False,
                            "correlation_id": execution_context.correlation_id,
                            "request_id": execution_context.request_id,
                        },
                    }
                except Exception as exc:
                    logger.warning(
                        "internet_capability.weather_unavailable",
                        extra={
                            "correlation_id": execution_context.correlation_id,
                            "request_id": execution_context.request_id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    return {
                        "query": request.query, "mode": "weather", "status": "error",
                        "results": [], "sources": [], "citations": [],
                        "extractedData": None, "provider": "open_meteo",
                        "error": "Live weather provider did not return a usable forecast",
                        "metadata": {
                            "provider": "open_meteo", "degraded": True,
                            "error_type": type(exc).__name__,
                            "correlation_id": execution_context.correlation_id,
                            "request_id": execution_context.request_id,
                        },
                    }

            effective_timeout = self._effective_timeout(request, budget)
            acquisition_deadline = start_time + effective_timeout
            discovery_timeout = await self._remaining_acquisition_timeout(
                acquisition_deadline, execution_meter,
            )
            effective_max_urls = self._effective_max_urls(strategy, request, budget)

            urls, search_providers = await asyncio.wait_for(
                self._get_relevant_urls(
                    expanded_queries,
                    strategy,
                    request,
                    effective_max_urls,
                    provider_sink=search_providers,
                    discovery_sink=discovered_sources,
                    mode=mode,
                    warning_sink=warnings,
                    **({"research_hits": research_hits} if mode == "deep_research" else {}),
                    **({"execution_meter": execution_meter} if execution_meter is not None else {}),
                ),
                timeout=discovery_timeout,
            )

            if not urls:
                degraded = True
                warnings.append("No URLs were returned by the search provider.")
                return self._build_response(
                    request=request,
                    mode=mode,
                    strategy=strategy,
                    expanded_queries=expanded_queries,
                    urls=[],
                    crawl_results=[],
                    processed_chunks=[],
                    start_time=start_time,
                    degraded=True,
                    warnings=warnings,
                    execution_context=execution_context,
                    search_providers=search_providers,
                    discovered_sources=discovered_sources,
                    research_hits=research_hits,
                    crawl_attempts=crawl_attempts,
                    crawl_elapsed_ms=crawl_elapsed_ms,
                    status="no_results",
                )

            page_budget = effective_max_urls
            if mode == "deep_research" and execution_meter is not None:
                page_budget = min(page_budget, max(
                    0, execution_meter.budget.max_external_requests - execution_meter.external_requests,
                ))

            crawl_timeout = await self._remaining_acquisition_timeout(
                acquisition_deadline, execution_meter,
            )
            crawl_started = time.perf_counter()
            try:
                crawl_results = await asyncio.wait_for(
                    self._crawl_many(
                        urls, request, page_budget=page_budget,
                        attempt_sink=crawl_attempts,
                        **({"execution_meter": execution_meter} if execution_meter is not None else {}),
                    ),
                    timeout=crawl_timeout,
                )
            finally:
                crawl_elapsed_ms = int((time.perf_counter() - crawl_started) * 1000)

            # The deadline forbids new acquisition work; it does not invalidate
            # pages that already completed before the deadline. Discarding a
            # completed crawl would silently downgrade answered search to
            # discovery snippets even though authorized page evidence exists.
            try:
                await self._remaining_acquisition_timeout(acquisition_deadline, execution_meter)
            except asyncio.TimeoutError:
                degraded = True
                warnings.append(
                    "Internet acquisition deadline elapsed after page collection; "
                    "completed pages were retained."
                )
                if not crawl_results:
                    raise

            if len(crawl_attempts) > len(crawl_results):
                degraded = True
                warnings.append(
                    f"{len(crawl_attempts) - len(crawl_results)} crawl attempts did not return usable pages."
                )

            if not crawl_results:
                degraded = True
                warnings.append("Search returned URLs, but no pages could be crawled.")

            crawl_degraded = not getattr(self.crawler, "available", True)
            if crawl_degraded:
                degraded = True
                warnings.append(
                    "Crawl4AI is not installed or unavailable; content fetch is degraded."
                )
            else:
                if mode == "structured_extract" and crawl_results:
                    crawl_results = await self._apply_extraction(crawl_results, request)

            processed_chunks = self.processor.process(crawl_results, request.query)
            await self._persist_article_documents(crawl_results, execution_context)

            return self._build_response(
                request=request,
                mode=mode,
                strategy=strategy,
                expanded_queries=expanded_queries,
                urls=urls,
                crawl_results=crawl_results,
                processed_chunks=processed_chunks,
                start_time=start_time,
                degraded=degraded,
                warnings=warnings,
                execution_context=execution_context,
                search_providers=search_providers,
                discovered_sources=discovered_sources,
                research_hits=research_hits,
                crawl_attempts=crawl_attempts,
                crawl_elapsed_ms=crawl_elapsed_ms,
            )

        except asyncio.TimeoutError:
            degraded = True
            if not urls and discovered_sources:
                # Only previously selected discovery receipts survived.
                urls = [source["url"] for source in discovered_sources]
            warnings.append(
                "Internet acquisition stopped at its original time or execution budget limit."
            )
            logger.warning(
                "internet_capability.timeout",
                extra={
                    "correlation_id": execution_context.correlation_id,
                    "request_id": execution_context.request_id,
                    "mode": mode,
                    "query": request.query,
                },
            )
            return self._build_response(
                request=request,
                mode=mode,
                strategy=strategy,
                expanded_queries=expanded_queries,
                urls=urls,
                crawl_results=crawl_results,
                processed_chunks=processed_chunks,
                start_time=start_time,
                degraded=True,
                warnings=warnings,
                execution_context=execution_context,
                search_providers=search_providers,
                discovered_sources=discovered_sources,
                research_hits=research_hits,
                crawl_attempts=crawl_attempts,
                crawl_elapsed_ms=crawl_elapsed_ms,
            )

        except PermissionError as exc:
            degraded = True
            warnings.append(str(exc))
            logger.warning(
                "internet_capability.permission_denied",
                extra={
                    "correlation_id": execution_context.correlation_id,
                    "request_id": execution_context.request_id,
                    "mode": mode,
                    "query": request.query,
                },
            )
            return self._build_response(
                request=request,
                mode=mode,
                strategy=strategy,
                expanded_queries=expanded_queries,
                urls=[],
                crawl_results=[],
                processed_chunks=[],
                start_time=start_time,
                degraded=True,
                warnings=warnings,
                execution_context=execution_context,
                search_providers=search_providers,
                discovered_sources=discovered_sources,
                research_hits=research_hits,
                crawl_attempts=crawl_attempts,
                crawl_elapsed_ms=crawl_elapsed_ms,
                status="permission_denied",
            )

        except Exception as exc:
            degraded = True
            warnings.append("Internet capability failed unexpectedly.")
            logger.exception(
                "internet_capability.failed",
                extra={
                    "correlation_id": execution_context.correlation_id,
                    "request_id": execution_context.request_id,
                    "mode": mode,
                    "query": request.query,
                    "error": str(exc),
                },
            )
            return self._build_response(
                request=request,
                mode=mode,
                strategy=strategy,
                expanded_queries=expanded_queries,
                urls=urls,
                crawl_results=crawl_results,
                processed_chunks=processed_chunks,
                start_time=start_time,
                degraded=True,
                warnings=warnings,
                execution_context=execution_context,
                search_providers=search_providers,
                discovered_sources=discovered_sources,
                research_hits=research_hits,
                crawl_attempts=crawl_attempts,
                crawl_elapsed_ms=crawl_elapsed_ms,
                status="error",
            )

    async def _get_relevant_urls(
        self,
        queries: Sequence[str],
        strategy: Mapping[str, Any],
        request: InternetSearchRequest,
        max_urls: int,
        provider_sink: Optional[List[str]] = None,
        discovery_sink: Optional[List[Dict[str, Any]]] = None,
        execution_meter: Optional[ExecutionBudgetMeter] = None,
        *,
        mode: Optional[str] = None,
        warning_sink: Optional[List[str]] = None,
        research_hits: Optional[List[List[str]]] = None,
    ) -> Tuple[List[str], List[str]]:
        """Discover bounded, source-diverse URLs through the configured registry.

        The resolved CORTEX mode selects a supported provider filter, not a
        second classifier. Keep incremental selected snippets for timeout
        recovery; do not retain every rejected or over-limit candidate.
        """
        if max_urls <= 0:
            return [], []

        effective_mode = mode or request.mode
        prefer_recent = strategy.get("prefer_recent")
        news_category = effective_mode in {"news", "stock_market"}
        rank_recent = prefer_recent is True or (prefer_recent is None and news_category)
        client = self._resolve_search_client()
        records: Dict[str, Dict[str, Any]] = {}
        publication_times: Dict[str, datetime] = {}
        providers = provider_sink if provider_sink is not None else []
        selected_urls: List[str] = []
        observed_now = datetime.now(timezone.utc)
        is_research = effective_mode == "deep_research"
        hits = research_hits if research_hits is not None else []
        preserve_for_crawl = 0
        if execution_meter is not None:
            # Scheduling constraint, not a new grant: every search mode must
            # leave page-acquisition capacity. Provider aggregation can spend
            # one external request per failed candidate before any crawl runs;
            # without this reservation a churning provider list consumed the
            # whole meter and the search ended as an unavailable capability.
            remaining = max(0, execution_meter.budget.max_external_requests - execution_meter.external_requests)
            preserve_for_crawl = min(
                max_urls if not is_research else 2,
                max(0, remaining - 1),
            )

        query_limit = min(self.max_expanded_queries, request.max_subqueries or self.max_expanded_queries)
        if is_research and execution_meter is None:
            # Do not widen legacy diagnostic traffic without an issued meter.
            query_limit = min(query_limit, 2)
        planned_queries = list(queries)[:query_limit]
        for index, search_query in enumerate(planned_queries):
            scheduling_constraint: Dict[str, int] = {}
            if execution_meter is not None:
                remaining = execution_meter.budget.max_external_requests - execution_meter.external_requests
                available = remaining - preserve_for_crawl
                if execution_meter.exhausted or available <= 0:
                    break
                if is_research:
                    # Give distinct planned angles an opportunity before one
                    # query monopolizes discovery through provider aggregation.
                    share = max(1, available // (len(planned_queries) - index))
                    scheduling_constraint["preserve_external_requests"] = remaining - share
                else:
                    # General search needs only one discovery pass; every other
                    # external request belongs to bounded page acquisition.
                    scheduling_constraint["preserve_external_requests"] = preserve_for_crawl
            query_hits: List[str] = []
            if is_research:
                # Append before awaiting: a timed-out/cancelled query is
                # attempted but must not be counted as returned evidence.
                hits.append(query_hits)
            try:
                async with client as active_client:
                    response = await active_client.search(
                        query=search_query,
                        max_results=max_urls,
                        time_range=strategy.get("time_range"),
                        **({"category": "news"} if news_category else {}),
                        **scheduling_constraint,
                        **({"execution_meter": execution_meter} if execution_meter is not None else {}),
                    )

                if warning_sink is not None and getattr(response, "error_code", None) == "search_provider_filter_unavailable":
                    warning = "No eligible search provider supports the requested category or time filter."
                    if warning not in warning_sink:
                        warning_sink.append(warning)
                provider = str(getattr(response, "provider", "") or "").strip()
                contributed = False
                rows = getattr(response, "results", None)
                # Acceptance budget counts only rows that pass URL policy;
                # malformed provider rows (e.g. hostless Google News
                # redirects) must never consume discovery slots.
                accepted = 0
                for result in rows[: max_urls * 4] if isinstance(rows, Sequence) else ():
                    if accepted >= max_urls:
                        break
                    try:
                        url = self._normalize_url(getattr(result, "url", None))
                        if not url or not self._is_url_allowed(url, strategy):
                            continue
                    except (TypeError, ValueError):
                        continue
                    accepted += 1
                    contributed = True
                    if is_research and url not in query_hits:
                        query_hits.append(url)
                    if url in records:
                        continue
                    reported, timestamp = reported_publication_date(
                        getattr(result, "published_date", None), now=observed_now,
                    )
                    if timestamp is not None:
                        publication_times[url] = timestamp
                    title = getattr(result, "title", None)
                    snippet = getattr(result, "snippet", None)
                    records[url] = {
                        "url": url,
                        "title": title[:300] if isinstance(title, str) and title.strip() else urlparse(url).netloc,
                        "snippet": snippet[:2000] if isinstance(snippet, str) else "",
                        "publishedDate": reported,
                        "evidence_level": "search_snippet",
                        "search_provider": provider or "unknown",
                    }
                if contributed and provider and provider not in {"none", "unknown"} and provider not in providers:
                    providers.append(provider)
                ranked_urls = list(records)
                if rank_recent:
                    oldest = datetime.min.replace(tzinfo=timezone.utc)
                    ranked_urls.sort(
                        key=lambda url: (url in publication_times, publication_times.get(url, oldest)),
                        reverse=True,
                    )
                if effective_mode in {"docs", "stock_market"}:
                    selected_urls = self._select_affinity_tiers(
                        ranked_urls, records, request, effective_mode, max_urls,
                    )
                elif is_research:
                    selected_urls = self._select_research_urls(hits, ranked_urls, max_urls)
                else:
                    selected_urls = self._select_domain_diverse_urls(ranked_urls, max_urls)
                if discovery_sink is not None:
                    # Mutate the caller-owned sink only after a completed query,
                    # so an outer acquisition timeout preserves bounded evidence.
                    discovery_sink[:] = [records[url] for url in selected_urls]

            except Exception as exc:
                logger.warning(
                    "internet_capability.search_query_failed",
                    extra={"error_type": type(exc).__name__},
                )

        if warning_sink is not None and selected_urls:
            if effective_mode == "docs" and request.docs_version and not any(
                self._hint_strength(records[url], request.docs_version, version=True)
                for url in selected_urls
            ):
                warning_sink.append("Selected discovery results do not mention the requested documentation version; version unverified.")
            if effective_mode == "stock_market" and (request.market_ticker or request.market_company) and not any(
                self._hint_strength(records[url], request.market_ticker, ticker=True)
                or self._hint_strength(records[url], request.market_company)
                for url in selected_urls
            ):
                warning_sink.append("Selected discovery results do not mention the requested market target; relevance unverified.")
        return selected_urls, list(dict.fromkeys(providers))

    @staticmethod
    def _select_research_urls(
        query_hits: Sequence[Sequence[str]], ranked_urls: Sequence[str], limit: int,
    ) -> List[str]:
        """Round-robin query coverage, preferring different observed hosts.

        A query returning a shared URL does not create a second source.
        Provider order remains authoritative within each query bucket.
        """
        selected: List[str] = []
        used: set[str] = set()
        hosts: set[str] = set()

        def add_one(candidates: Sequence[str], *, distinct_host: bool) -> bool:
            for url in candidates:
                host = (urlparse(url).hostname or "").lower().removeprefix("www.")
                if url in used or not host or (distinct_host and host in hosts):
                    continue
                selected.append(url)
                used.add(url)
                hosts.add(host)
                return True
            return False

        if limit <= 0:
            return selected
        # Cover each completed query with a distinct host when possible.
        # Repeated links from different queries never multiply sources.
        represented: set[int] = set()
        for distinct_host in (True, False):
            for index, candidates in enumerate(query_hits):
                if len(selected) >= limit:
                    return selected
                if index not in represented and add_one(candidates, distinct_host=distinct_host):
                    represented.add(index)

        # Fill remaining slots in provider order with diversity first.
        for distinct_host in (True, False):
            while len(selected) < limit:
                before = len(selected)
                add_one(ranked_urls, distinct_host=distinct_host)
                if len(selected) == before:
                    break
        return selected

    @staticmethod
    def _matches_retrieval_hint(
        text: str, hint: Optional[str], *, version: bool = False, ticker: bool = False,
    ) -> bool:
        """Match a literal selector, not an arbitrary substring or regex."""
        if not hint:
            return False
        if version:
            # Match 1.2 or v1.2 without treating 1.20, 1.2.3 or 1.2-rc as 1.2.
            numeric = re.fullmatch(r"v?(\d+(?:\.\d+)*)(.*)", hint, re.IGNORECASE)
            if numeric:
                literal = re.escape(numeric.group(1) + numeric.group(2))
                return re.search(rf"(?<![\w.])v?{literal}(?![\w+-]|\.[\w])", text, re.IGNORECASE) is not None
        if ticker:
            # Avoid treating everyday words such as "a", "on", or "it"
            # as an explicit ticker mention.
            literal = re.escape(hint.removeprefix("$"))
            return bool(literal and re.search(rf"(?<!\w)\$?{literal}(?![\w]|\.[\w])", text))
        literal = r"[\s_/-]+".join(re.escape(part) for part in hint.split())
        return re.search(rf"(?<!\w){literal}(?!\w)", text, re.IGNORECASE) is not None

    @classmethod
    def _hint_strength(
        cls, record: Mapping[str, Any], hint: Optional[str], *, version: bool = False, ticker: bool = False,
    ) -> int:
        """Discovery affinity only: title/path beats a mention in a snippet.

        Ignore arbitrary URL query strings and never certify a publisher or
        version using unverified provider text.
        """
        parsed = urlparse(str(record.get("url") or ""))
        identity = " ".join((parsed.hostname or "", unquote(parsed.path), str(record.get("title") or "")))
        if cls._matches_retrieval_hint(identity, hint, version=version, ticker=ticker):
            return 2
        if cls._matches_retrieval_hint(str(record.get("snippet") or ""), hint, version=version, ticker=ticker):
            return 1
        return 0

    @classmethod
    def _select_affinity_tiers(
        cls,
        ranked_urls: Sequence[str],
        records: Mapping[str, Mapping[str, Any]],
        request: InternetSearchRequest,
        mode: str,
        limit: int,
    ) -> List[str]:
        """Preserve discovery/provider order within equally relevant tiers.

        Domain diversity must not displace a better explicit version/product
        match with unrelated evidence from a different host.
        """
        def affinity(url: str) -> Tuple[int, ...]:
            row = records[url]
            if mode == "docs":
                product = cls._hint_strength(row, request.docs_product)
                version = cls._hint_strength(row, request.docs_version, version=True)
                doc_type = max(
                    (cls._hint_strength(row, hint) for hint in request.docs_target_doc_types),
                    default=0,
                )
                return (int(product > 0), int(version > 0), product, version, doc_type)
            ticker = cls._hint_strength(row, request.market_ticker, ticker=True)
            company = cls._hint_strength(row, request.market_company)
            return (int(ticker > 0) + int(company > 0), max(ticker, company))

        tiers: Dict[Tuple[int, ...], List[str]] = {}
        for url in ranked_urls:
            tiers.setdefault(affinity(url), []).append(url)

        selected: List[str] = []
        for key in sorted(tiers, reverse=True):
            selected.extend(cls._select_domain_diverse_urls(tiers[key], limit - len(selected)))
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def _select_domain_diverse_urls(urls: Sequence[str], limit: int) -> List[str]:
        """Prefer distinct source hosts before repeating any host.

        Keep provider-ranked order within each pass. The second pass fills
        remaining slots from the original ranking, so scarce-domain queries
        retain useful results rather than losing evidence.
        """
        if limit <= 0:
            return []
        selected: List[str] = []
        seen: set[str] = set()
        for url in urls:
            hostname = (urlparse(url).hostname or "").lower().removeprefix("www.")
            if hostname and hostname not in seen:
                selected.append(url)
                seen.add(hostname)
                if len(selected) == limit:
                    return selected
        selected_set = set(selected)
        for url in urls:
            if url not in selected_set:
                selected.append(url)
                if len(selected) == limit:
                    break
        return selected

    async def _crawl_many(
        self,
        urls: Sequence[str],
        request: InternetSearchRequest,
        *,
        page_budget: Optional[int] = None,
        attempt_sink: Optional[List[str]] = None,
        execution_meter: Optional[ExecutionBudgetMeter] = None,
    ) -> List[Dict[str, Any]]:
        """Bounded same-site traversal using the canonical Crawl4AI acquisition path.

        Normal search fetches every authorized seed as before. Explicit deep
        crawl reserves some capacity for links. Every URL is still revalidated
        by Crawl4AI against its network, redirect, and robots protections.
        """
        if not urls:
            return []

        limit = max(0, min(25 if page_budget is None else page_budget, 25))
        if limit == 0:
            return []
        if request.crawl_enabled:
            limit = min(limit, request.crawl_max_pages or 5)
        max_depth = (request.crawl_max_depth or 0) if request.crawl_enabled else 0
        search_policy = request.strategy_overrides()
        crawl_policy = {
            "allowed_domains": request.crawl_allowed_domains,
            "blocked_domains": request.crawl_blocked_domains,
        }

        def allowed(url: str) -> bool:
            return self._is_url_allowed(url, search_policy) and (
                not request.crawl_enabled or self._is_url_allowed(url, crawl_policy)
            )

        seeds = list(dict.fromkeys(
            canonical for url in urls
            if (canonical := self._normalize_url(url)) and allowed(canonical)
        ))
        if not seeds:
            return []

        seed_limit = min(len(seeds), (limit + 1) // 2) if max_depth else limit
        pending = seeds[:seed_limit]
        seen = set(pending)
        seed_hosts = {(urlparse(url).hostname or "").lower() for url in pending}
        succeeded: List[Dict[str, Any]] = []
        attempts = 0
        # Acquisition never executes an extraction DSL or model. The canonical
        # deterministic extractor evaluates validated field rules on fetched pages.
        extraction_strategy = None

        for depth in range(max_depth + 1):
            batch = pending[:limit - attempts]
            if not batch:
                break
            if execution_meter is not None and not isinstance(self.crawler, Crawl4AIIntegration):
                raise PermissionError("Crawler cannot enforce the original execution meter.")
            attempts += len(batch)
            if attempt_sink is not None:
                attempt_sink.extend(batch)

            if not extraction_strategy and hasattr(self.crawler, "fetch_many"):
                fetched = await self.crawler.fetch_many(
                    batch, bypass_cache=request.bypass_cache, depth=depth,
                    **({"execution_meter": execution_meter} if execution_meter is not None else {}),
                )
            else:
                semaphore = asyncio.Semaphore(request.crawl_concurrency)

                async def fetch_one(url: str) -> Any:
                    async with semaphore:
                        try:
                            return await self.crawler.fetch_url(
                                url,
                                bypass_cache=request.bypass_cache,
                                extraction_strategy=extraction_strategy,
                                **({"execution_meter": execution_meter} if execution_meter is not None else {}),
                            )
                        except Exception as exc:
                            logger.warning(
                                "internet_capability.crawl_url_failed",
                                extra={"url": url, "error_type": type(exc).__name__},
                            )
                            return None

                fetched = await asyncio.gather(*(fetch_one(url) for url in batch))

            successful = []
            for page in self._normalize_crawl_results(fetched):
                destination = self._normalize_url(
                    str(page.get("final_url") or page.get("url") or "")
                )
                # Redirects are followed inside the crawler. Never promote a
                # redirected page to evidence or link discovery unless the
                # final destination passes the caller's restrictions.
                if not destination or not allowed(destination):
                    continue
                if request.crawl_enabled and (
                    (urlparse(destination).hostname or "").lower() not in seed_hosts
                ):
                    continue
                page["depth"] = depth
                # All fetched evidence belongs to the admitted final destination,
                # not merely the seed URL. Discovery retains the original link.
                page["url"] = destination
                successful.append(page)
            succeeded.extend(successful)

            if depth >= max_depth or attempts >= limit:
                break

            pending = []
            for page in successful:
                links = page.get("links") or []
                if not isinstance(links, list):
                    continue
                for link in links[:100]:
                    if not isinstance(link, dict):
                        continue
                    href = link.get("url") or link.get("href")
                    if not isinstance(href, str):
                        continue
                    absolute = self._normalize_url(urldefrag(urljoin(
                        str(page.get("final_url") or page.get("url") or ""), href
                    )).url)
                    if not absolute or absolute in seen or not allowed(absolute):
                        continue
                    parsed = urlparse(absolute)
                    if parsed.username or (parsed.hostname or "").lower() not in seed_hosts:
                        continue
                    seen.add(absolute)
                    pending.append(absolute)
                    if len(pending) + attempts >= limit:
                        break
                if len(pending) + attempts >= limit:
                    break
        return succeeded

    def _build_response(
        self,
        *,
        request: InternetSearchRequest,
        mode: str,
        strategy: Mapping[str, Any],
        expanded_queries: Sequence[str],
        urls: Sequence[str],
        crawl_results: Sequence[Dict[str, Any]],
        processed_chunks: Sequence[Dict[str, Any]],
        start_time: float,
        degraded: bool,
        warnings: Sequence[str],
        execution_context: ExecutionContext,
        search_providers: Sequence[str] = (),
        discovered_sources: Sequence[Dict[str, Any]] = (),
        research_hits: Sequence[Sequence[str]] = (),
        status: str = "ok",
        crawl_attempts: Sequence[str] = (),
        crawl_elapsed_ms: int = 0,
    ) -> Dict[str, Any]:
        execution_time_ms = int((time.perf_counter() - start_time) * 1000)

        # The selected source records, not raw crawler output, own the public
        # evidence boundary. A ranked passage can never create a new source.
        sources = (
            self._build_sources(crawl_results, ranked_chunks=processed_chunks)
            if status != "permission_denied" else []
        )
        source_urls = {item["url"] for item in sources}
        if status != "permission_denied":
            for discovered in discovered_sources:
                url = self._normalize_url(discovered.get("url"))
                if not url or url in source_urls:
                    continue
                snippet = self.processor.clean_excerpt(discovered.get("snippet") or "", 1000)
                title = self.processor.clean_excerpt(discovered.get("title") or "", 300)
                sources.append({
                    **self._source_identity(len(sources), url),
                    "url": url,
                    "title": title or urlparse(url).netloc,
                    "domain": urlparse(url).netloc,
                    "snippet": snippet,
                    "content": snippet,
                    "publishedDate": discovered.get("publishedDate"),
                    "search_provider": discovered.get("search_provider") or "unknown",
                    "evidence_level": "search_snippet",
                })
                source_urls.add(url)
        results = self._build_results(processed_chunks, sources)
        if not sources and not results and status == "ok":
            status = "no_results"
        # Read-only provenance projection over this already-authorized response.
        # Never treat the resulting graph as persisted memory or inferred claims.
        evidence_graph = project_search_evidence_graph(sources, results)
        citations = self._generate_citations(sources, results)
        research_insight = None
        if mode == "deep_research" and status != "permission_denied":
            research_insight, research_warning = self._research_coverage(
                expanded_queries, research_hits, sources, results,
            )
            if research_warning:
                warnings = [*warnings, research_warning]

        aggregated_extracted_data = None
        if mode == "structured_extract" and status != "permission_denied":
            try:
                spec = extraction_spec(request.extraction)
            except ValueError:
                spec = None
            if spec is not None:
                requested_fields = [rule.name for rule in spec.rules]
                records = []
                for source in sources:
                    fields = source.get("extracted_data")
                    if source.get("evidence_level") != "fetched_page" or fields is None:
                        continue
                    records.append({
                        "source_id": source["id"], "source_url": source["url"],
                        "fields": fields,
                        "missing_fields": [name for name in requested_fields if name not in fields],
                    })
                matched = sum(bool(record["fields"]) for record in records)
                extraction_status = (
                    "unavailable" if not records else "no_match" if not matched else
                    "complete" if len(records) == len(crawl_results)
                    and len(crawl_attempts) <= len(crawl_results)
                    and all(not record["missing_fields"] for record in records)
                    else "partial"
                )
                aggregated_extracted_data = {
                    "status": extraction_status, "method": spec.method,
                    "requested_fields": requested_fields, "records": records,
                    "pages_attempted": len(crawl_attempts), "pages_fetched": len(crawl_results),
                }
                if extraction_status != "complete":
                    degraded = True
                    warnings = [*warnings, (
                        "Structured extraction is incomplete: "
                        f"{matched} of {len(crawl_results)} fetched pages yielded attributable fields "
                        f"({extraction_status})."
                    )]

        diagnostics = self._build_diagnostics(
            mode=mode,
            strategy=strategy,
            execution_time_ms=execution_time_ms,
            urls_found=len(urls),
            pages_crawled=len(crawl_results),
            chunks_produced=len(processed_chunks),
            source_count=len(sources),
            degraded=degraded,
            warnings=list(warnings),
            status=status,
        )

        response = {
            "query": request.query,
            "mode": mode,
            "status": status,
            "summary": self._build_summary(
                query=request.query,
                mode=mode,
                sources=sources,
                results=results,
                execution_time_ms=execution_time_ms,
                degraded=degraded,
                warnings=list(warnings),
            ),
            "sources": sources or [],
            "evidenceGraph": evidence_graph,
            "citations": citations or [],
            "results": results or [],
            "extractedData": aggregated_extracted_data or None,
            "insights": ([research_insight] if research_insight else []) + self._build_insights(
                mode=mode,
                sources=sources,
                results=results,
                urls_found=len(urls),
                pages_crawled=len(crawl_results),
                degraded=degraded,
            ),
            "diagnostics": diagnostics,
            "crawl": {
                "enabled": bool(crawl_attempts) or request.crawl_enabled,
                "engine": "crawl4ai" if getattr(self.crawler, "available", False) else "unavailable",
                "status": "degraded" if degraded else "ok",
                "pages_requested": len(crawl_attempts),
                "pages_succeeded": len(crawl_results),
                "pages_failed": max(0, len(crawl_attempts) - len(crawl_results)),
                "latency_ms": crawl_elapsed_ms,
                "capabilities": {
                    "deep_traversal": any(page.get("depth", 0) > 0 for page in crawl_results),
                },
                "degraded": degraded,
                "degradation_reason": "; ".join(warnings[:2]) if degraded else None,
            },
            "metadata": {
                "execution_time_ms": execution_time_ms,
                "urls_found": len(urls),
                "pages_crawled": len(crawl_results),
                "chunks_produced": len(processed_chunks),
                "mode": mode,
                "strategy_used": dict(strategy),
                "expanded_queries": list(expanded_queries)[:5],
                "source_count": len(sources),
                "degraded": degraded,
                "provider": self._provider_name(search_providers),
                "search_providers": list(search_providers),
                "crawl_provider": "crawl4ai",
                "correlation_id": execution_context.correlation_id,
                "request_id": execution_context.request_id,
            },
            "provider": self._provider_name(search_providers),
            # Keep legacy response keys, but never embed full crawler HTML/markdown
            # or duplicate large processed passages into the public API response.
            # Evidence is already available through bounded sources and results.
            "liveSearch": {
                "mode": mode,
                "query": request.query,
                "expanded_queries": list(expanded_queries)[:5],
                "urls": list(urls)[:25],
                "crawl_results": [],
                "processed_chunks": [],
            },
            "live_search": {
                "mode": mode,
                "query": request.query,
                "expanded_queries": list(expanded_queries)[:5],
                "urls": list(urls)[:25],
                "crawl_results": [],
                "processed_chunks": [],
            },
            "execution_time_ms": execution_time_ms,
        }

        degraded_label = str(bool(degraded)).lower()
        INTERNET_SEARCH_REQUESTS.labels(
            mode=mode,
            status=status,
            degraded=degraded_label,
        ).inc()
        INTERNET_SEARCH_LATENCY.labels(
            mode=mode,
            degraded=degraded_label,
        ).observe(execution_time_ms / 1000)
        INTERNET_SEARCH_SOURCES.labels(
            mode=mode,
            degraded=degraded_label,
        ).observe(len(sources))

        logger.info(
            "internet_capability.completed",
            extra={
                "correlation_id": execution_context.correlation_id,
                "request_id": execution_context.request_id,
                "mode": mode,
                "status": status,
                "degraded": degraded,
                "source_count": len(sources),
                "execution_time_ms": execution_time_ms,
            },
        )

        return response

    def _resolve_mode(self, request: InternetSearchRequest) -> Optional[str]:
        from ai_karen_engine.core.cortex.routing_intents import resolve_search_mode

        requested = request.mode if request.mode is not None else request.requested_mode
        return resolve_search_mode(request.query, requested)

    def _resolve_strategy(
        self,
        mode: str,
        request: InternetSearchRequest,
    ) -> Dict[str, Any]:
        strategy = dict(self.planner.get_retrieval_strategy(mode) or {})
        strategy.update(request.strategy_overrides())

        if "max_urls" not in strategy or strategy["max_urls"] is None:
            strategy["max_urls"] = self.default_max_urls

        strategy["max_urls"] = max(1, min(int(strategy["max_urls"]), 25))
        return strategy

    def _plan_discovery_queries(self, request: InternetSearchRequest, mode: str) -> List[str]:
        """Apply user-selected hints and caps before the existing discovery path.

        Preserve the original question in the response. The configured host
        cap remains authoritative even if a mode requests more subqueries.
        This is deterministic query planning, not a claim of model reasoning.
        """
        query = request.query
        hints: Sequence[Tuple[Optional[str], bool, bool]] = ()
        if mode == "docs":
            hints = (
                (request.docs_product, False, False),
                (request.docs_version, True, False),
                *((term, False, False) for term in request.docs_target_doc_types),
            )
        elif mode == "stock_market":
            hints = ((request.market_ticker, False, True), (request.market_company, False, False))
        for term, version, ticker in hints:
            if term and not self._matches_retrieval_hint(query, term, version=version, ticker=ticker):
                query = f"{query} {term}"
        limit = min(self.max_expanded_queries, request.max_subqueries or self.max_expanded_queries)
        return self._generate_queries(query, research=mode == "deep_research", limit=limit)[:limit]

    def _generate_queries(self, query: str, *, research: bool = False, limit: int = 5) -> List[str]:
        generated = (
            self.planner.generate_queries(query, research=True, limit=limit)
            if research else self.planner.generate_queries(query)
        ) or [query]
        normalized = []
        for item in generated:
            value = " ".join(str(item or "").split())
            if value:
                normalized.append(value)
        return list(dict.fromkeys(normalized)) or [query]

    def _resolve_search_client(self) -> AsyncSearchClient:
        if self.search_client is not None:
            return self.search_client

        if self.search_client_factory is not None:
            client = self.search_client_factory()
            if client is None:
                raise RuntimeError("Configured search_client_factory returned None.")
            return client

        if self.provider_registry is not None:
            return WebSearchClient(registry=self.provider_registry)

        # Canonical production default. The client owns a fresh canonical
        # registry only when the runtime did not inject one explicitly.
        return WebSearchClient()

    async def _authorize(
        self,
        context: ExecutionContext,
        plan: Optional[AuthorizedExecutionPlan] = None,
    ) -> None:
        if self.policy_enforcer is not None:
            request = PolicyEvaluationRequest(
                user_id=context.user_id,
                tenant_id=context.tenant_id,
                session_id=context.session_id,
                correlation_id=context.correlation_id,
                roles=[],
                permissions=list(context.allowed_capabilities),
                action="web_search",
                requested_capabilities=["web.search"],
                forbidden_capabilities=[],
                risk_signals={},
            )
            decision = await self.policy_enforcer.evaluate(request)
            if not decision.allowed:
                raise PermissionError(
                    f"Web capability denied by runtime policy: {decision.reason_codes}"
                )
            return

        if plan is not None and not plan.degraded_allowed and plan.degradation_state and plan.degradation_state.degraded:
            raise PermissionError("Execution plan does not allow degraded web capability.")

        if not context.allowed_capabilities:
            return

        allowed = {
            "internet:search",
            "web:search",
            "capability:internet",
            "plugin:intelligent-search",
            "intelligent-search",
            "web.search",
            "web_search",
            "search",
            "web.fetch.public",
            "web.scrape.public",
            "web.crawl.public",
            "web.extract.structured",
            "web.screenshot",
        }

        if not any(cap in allowed for cap in context.allowed_capabilities):
            raise PermissionError("Web capability is not permitted for this context.")

    def _normalize_context(self, context: Optional[ExecutionContext]) -> ExecutionContext:
        if isinstance(context, ExecutionContext):
            return context
        if isinstance(context, InternetExecutionContext):
            return ExecutionContext(
                request_id=context.request_id,
                correlation_id=context.correlation_id,
                user_id=context.user_id or "anonymous",
                tenant_id=context.tenant_id or "default",
                session_id=context.session_id,
                conversation_id=context.conversation_id,
                allowed_capabilities=list(context.permissions),
                audit_context=dict(context.metadata),
            )
        return ExecutionContext(
            request_id=str(uuid.uuid4()),
            correlation_id=str(uuid.uuid4()),
            user_id="anonymous",
            tenant_id="default",
        )

    def _effective_timeout(
        self,
        request: InternetSearchRequest,
        budget: Optional[ExecutionBudget],
    ) -> float:
        requested = max(3.0, min(float(request.timeout_seconds), 90.0))
        if budget is None:
            return requested
        remaining_ms = budget.max_duration_ms
        remaining_seconds = max(0.0, remaining_ms / 1000.0)
        return min(requested, remaining_seconds)

    @staticmethod
    async def _remaining_acquisition_timeout(
        deadline: float, meter: Optional[ExecutionBudgetMeter],
    ) -> float:
        """Bound each new acquisition stage by the same original deadlines."""
        remaining = deadline - time.perf_counter()
        if meter is not None:
            if not meter.retains_initial_budget_limits():
                raise PermissionError("External execution budget changed.")
            meter_remaining = await meter.remaining_duration_ms()
            remaining = min(deadline - time.perf_counter(), meter_remaining / 1000.0)
        if remaining <= 0:
            raise asyncio.TimeoutError("Internet acquisition budget exhausted.")
        return remaining

    def _effective_max_urls(
        self,
        strategy: Mapping[str, Any],
        request: InternetSearchRequest,
        budget: Optional[ExecutionBudget],
    ) -> int:
        requested = int(strategy.get("max_urls") or request.max_urls or self.default_max_urls)
        requested = max(1, min(requested, 25))
        if budget is None:
            return requested
        return min(requested, max(0, budget.max_external_requests))

    async def _apply_extraction(
        self,
        crawl_results: List[Dict[str, Any]],
        request: InternetSearchRequest,
    ) -> List[Dict[str, Any]]:
        try:
            spec = extraction_spec(request.extraction)
        except ValueError:
            spec = None

        extracted_results = []
        for page in crawl_results:
            result = dict(page)
            # Never elevate arbitrary crawler-native output into a field receipt.
            result.pop("extracted_content", None)
            result.pop("_structured_extraction", None)
            if spec is not None:
                try:
                    record = extract_page(result, spec)
                except ImportError:
                    # Optional parser unavailable; do not fabricate extracted data.
                    logger.warning("Structured extraction parser unavailable", extra={"method": spec.method})
                else:
                    result["_structured_extraction"] = record
                    if record.fields:
                        result["extracted_content"] = {
                            name: field["value"] for name, field in record.fields.items()
                        }
            extracted_results.append(result)
        return extracted_results

    async def _extract_llm_fallback(
        self,
        text: str,
        schema: Any,
        instruction: str,
    ) -> Optional[Dict[str, Any]]:
        """Compatibility fence: acquisition cannot authorize model execution."""
        logger.info("Structured model extraction requires the governed ChatRuntime.")
        return None

    def _normalize_crawl_results(
        self,
        results: Any,
    ) -> List[Dict[str, Any]]:
        if not results:
            return []

        normalized: List[Dict[str, Any]] = []

        for item in results:
            if item is None:
                continue
            if isinstance(item, dict):
                if item.get("success") is False:
                    continue
                normalized.append({
                    key: value for key, value in item.items()
                    if key not in {"_structured_extraction", "extracted_content"}
                })
                continue

            if getattr(item, "success", True) is False:
                continue

            value = {
                "url": getattr(item, "url", ""),
                "final_url": getattr(item, "final_url", ""),
                "title": getattr(item, "title", ""),
                "markdown": getattr(item, "markdown", ""),
                "text": getattr(item, "text", ""),
                "html": getattr(item, "html", ""),
                "cleaned_html": getattr(item, "cleaned_html", ""),
                "links": getattr(item, "links", []) or [],
                "media": getattr(item, "media", {}) or {},
                "metadata": getattr(item, "metadata", {}) or {},
                "extracted_content": getattr(item, "extracted_content", None),
                "success": getattr(item, "success", True),
                "status_code": getattr(item, "status_code", None),
                "elapsed_ms": getattr(item, "elapsed_ms", 0.0),
                "depth": getattr(item, "depth", 0),
            }
            normalized.append(value)

        return normalized

    @staticmethod
    def _source_identity(index: int, url: str) -> Dict[str, str]:
        """One response-local identity shared by sources, passages and citations."""
        return {
            "id": f"source_{index}",
            "evidence_id": f"evidence_{index}_{hashlib.md5(url.encode()).hexdigest()[:8]}",
        }

    def _generate_citations(
        self,
        sources: Sequence[Dict[str, Any]],
        results: Sequence[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Project retrieved references from delivered fetched evidence only.

        This is not the runtime's answer-claim citation validator. Discovery
        snippets remain source cards and cannot become fetched citations.
        """
        ranked_by_source: Dict[str, str] = {}
        for result in results:
            metadata = result.get("metadata") or {}
            if metadata.get("evidence_level") == "fetched_page" and result.get("content"):
                ranked_by_source.setdefault(metadata["source_id"], result["content"])

        citations: List[Dict[str, Any]] = []
        for source in sources:
            if source.get("evidence_level") != "fetched_page":
                continue
            excerpt = ranked_by_source.get(source["id"]) or source.get("content") or ""
            if not excerpt.strip():
                continue
            citations.append({
                "id": f"citation_{len(citations)}",
                "sourceId": source["id"],
                "evidence_id": source["evidence_id"],
                "url": source["url"],
                "title": source["title"],
                "snippet": self._summarize_text(excerpt, 240),
                "index": len(citations),
                "metadata": {
                    "source": "web_search",
                    "domain": source["domain"],
                    "evidence_level": "fetched_page",
                },
            })
        return citations

    async def _persist_article_documents(
        self,
        crawl_results: Sequence[Dict[str, Any]],
        context: ExecutionContext,
    ) -> None:
        """Attach a real ID only after tenant-governed persistence succeeds."""
        if self.article_service is None:
            return
        tenant_id = str(context.tenant_id or "")
        user_id = str(context.user_id or "")
        if not tenant_id or tenant_id == "default" or not user_id or user_id == "anonymous":
            return
        for result in list(crawl_results)[:10]:
            document = str(result.get("markdown") or result.get("text") or "")
            url = self._normalize_url(result.get("url"))
            if not url or not document:
                continue
            metadata = result.get("metadata") or {}
            title = str(metadata.get("title") or result.get("title") or url)
            try:
                saved = await self.article_service.save(
                    tenant_id=tenant_id, user_id=user_id,
                    source_url=url, title=title, document=document,
                )
                result["article_id"] = saved.artifact_id
            except Exception:
                logger.exception(
                    "internet_capability.article_persistence_failed",
                    extra={"correlation_id": context.correlation_id, "url": url},
                )

    def _build_sources(
        self,
        crawl_results: Sequence[Dict[str, Any]],
        *, ranked_chunks: Sequence[Dict[str, Any]] = (),
    ) -> List[Dict[str, Any]]:
        sources: List[Dict[str, Any]] = []
        seen_urls = set()

        # Acquisition is bounded to 25 pages. The source-first workspace shows
        # the leading cards, so prioritize ranked document revisions even when
        # every acquired page fits; fill remaining slots in acquisition order.
        candidates = list(crawl_results)[:25]
        ranked_by_revision = {}
        if ranked_chunks:
            priority = {}
            for chunk in ranked_chunks:
                url = self._normalize_url(chunk.get("url"))
                if url:
                    identity = (url, chunk.get("content_hash"))
                    priority.setdefault(identity, len(priority))
                    if isinstance(chunk.get("content"), str) and chunk["content"].strip():
                        ranked_by_revision.setdefault(identity, chunk["content"])
            candidates.sort(key=lambda row: priority.get((
                self._normalize_url(row.get("url")),
                hashlib.sha256(self.processor.document_text(row).encode()).hexdigest(),
            ), len(priority)))

        for result in candidates:
            if len(sources) >= MAX_EVIDENCE_SOURCES:
                break
            url = self._normalize_url(result.get("url"))
            if not url or url in seen_urls:
                continue

            metadata = result.get("metadata", {}) or {}
            title = (
                metadata.get("title")
                or metadata.get("og:title")
                or result.get("title")
                or urlparse(url).netloc
            )
            clean_passages = self.processor._chunk([result])
            extraction = result.get("_structured_extraction")
            extracted_fields = extraction.fields if isinstance(extraction, PageExtraction) else None
            if not clean_passages and not extracted_fields:
                continue
            seen_urls.add(url)
            preview_source = (
                clean_passages[0]["content"] if clean_passages else
                next(iter(extracted_fields.values()))["evidence"]
            )
            readable_content = self.processor.readable_preview(result)
            # Keep the actual document separate from the ranked excerpt. Bounded
            # inline content is a preview, never silently described as complete.
            document = self.processor.document_text(result)
            max_inline_chars = 32000
            article_complete = bool(document) and len(document) <= max_inline_chars
            article_body = document[:max_inline_chars]
            bounded_markdown = article_body if article_complete else None
            content_hash = hashlib.sha256(document.encode()).hexdigest()
            preview_source = ranked_by_revision.get((url, content_hash), preview_source)

            sources.append(
                {
                    **self._source_identity(len(sources), url),
                    "url": url,
                    "canonical_url": url,
                    "evidence_level": "fetched_page",
                    "title": title,
                    "domain": urlparse(url).netloc,
                    "snippet": self._summarize_text(preview_source, 220),
                    "content": self._summarize_text(preview_source, 1000),
                    "readable_content": readable_content,
                    "full_content": bounded_markdown,
                    "markdown": bounded_markdown,
                    "article_preview": article_body if not article_complete else None,
                    "article_complete": article_complete,
                    "article_char_count": len(document),
                    "content_ref": f"content:{content_hash}",
                    "article_id": result.get("article_id"),
                    "content_hash": content_hash,
                    "extracted_data": extracted_fields,  # Only bounded, locally validated field receipts.
                    "publishedDate": reported_publication_date(
                        metadata.get("published_date") or metadata.get("article:published_time")
                    )[0],
                    "links": [],
                    "media": {},
                }
            )

        return sources

    def _build_results(
        self,
        processed_chunks: Sequence[Dict[str, Any]],
        sources: Sequence[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Bind every result to a delivered source; retain ranking only when observed."""
        fetched = {
            source["url"]: source for source in sources
            if source.get("evidence_level") == "fetched_page"
        }
        results: List[Dict[str, Any]] = []

        def row(source: Dict[str, Any], *, item_id: str, content: str, title: str) -> Dict[str, Any]:
            level = source["evidence_level"]
            return {
                "id": item_id,
                "title": title,
                "url": source["url"],
                "domain": source["domain"],
                "snippet": self._summarize_text(content, 280),
                "content": content[:MAX_EVIDENCE_PASSAGE_CHARS],
                "evidence_level": level,
                "metadata": {
                    "source_id": source["id"],
                    "evidence_id": source["evidence_id"],
                    "evidence_level": level,
                    **({"content_hash": source["content_hash"],
                        "passage_sha256": hashlib.sha256(content[:MAX_EVIDENCE_PASSAGE_CHARS].encode()).hexdigest()}
                       if level == "fetched_page" else {}),
                    **({"provider": source["search_provider"]}
                       if level == "search_snippet" else {}),
                },
            }

        for chunk in processed_chunks:
            if len(results) >= MAX_EVIDENCE_PASSAGES:
                break
            url = self._normalize_url(chunk.get("url"))
            source = fetched.get(url)
            content = chunk.get("content")
            if (
                source is None or chunk.get("content_hash") != source.get("content_hash")
                or not isinstance(content, str) or not content.strip()
                or len(content) > MAX_EVIDENCE_PASSAGE_CHARS
            ):
                continue
            item = row(
                source, item_id=chunk.get("chunk_id", f"chunk_{len(results)}"),
                content=content, title=self._chunk_title(content, source["url"], len(results)),
            )
            score = chunk.get("score")
            if type(score) in (int, float) and -1e9 <= score <= 1e9 and math.isfinite(score):
                item["score"] = score
                if chunk.get("ranking_basis") in ("passage_lexical", "source_context"):
                    item["metadata"]["ranking_basis"] = chunk["ranking_basis"]
            results.append(item)

        # A discovery title or a readable source preview is useful in the
        # absence of ranked passages, but has no observed lexical score.
        if not results:
            for source in sources[:MAX_EVIDENCE_PASSAGES]:
                content = source.get("content") or source.get("snippet") or source.get("title") or ""
                if content.strip():
                    results.append(row(
                        source, item_id=f"preview_{source['id']}", content=content,
                        title=source["title"],
                    ))
        return results

    def _build_summary(
        self,
        *,
        query: str,
        mode: str,
        sources: Sequence[Dict[str, Any]],
        results: Sequence[Dict[str, Any]],
        execution_time_ms: int,
        degraded: bool,
        warnings: Sequence[str],
    ) -> str:
        if not sources:
            if degraded and warnings:
                return (
                    f"Live search for '{query}' completed in degraded mode. "
                    f"No source cards were produced. Reason: {warnings[0]}"
                )
            return f"No live sources were found for '{query}'."

        # A retrieval response MUST NOT impersonate the runtime's sourced
        # synthesis. Display sources separately and keep these user-facing
        # status words free of repeated snippets, raw markdown and URLs.
        fetched_count = sum(
            item.get("evidence_level") == "fetched_page" for item in sources
        )
        if fetched_count:
            return (
                f"Found {fetched_count} fetched source"
                f"{'s' if fetched_count != 1 else ''} for this search. "
                "Research evidence is ready, but Karen has not generated an answer."
            )
        return (
            f"Found {len(sources)} discovery link"
            f"{'s' if len(sources) != 1 else ''}, but no fetched passages. "
            "These links are not a generated or verified answer."
        )

    @staticmethod
    def _research_coverage(
        planned: Sequence[str], hits: Sequence[Sequence[str]], sources: Sequence[Mapping[str, Any]],
        results: Sequence[Mapping[str, Any]] = (),
    ) -> Tuple[str, Optional[str]]:
        """Describe observed acquisition, not completeness or claim support."""
        attempted = len(hits)
        with_links = sum(bool(urls) for urls in hits)
        fetched = {str(source.get("url")) for source in sources if source.get("evidence_level") == "fetched_page"}
        with_fetched = sum(bool(fetched.intersection(urls)) for urls in hits)
        direct = {
            str(result.get("url")) for result in results
            if result.get("url") in fetched
            and result.get("evidence_level") == "fetched_page"
            and isinstance(result.get("metadata"), Mapping)
            and result["metadata"].get("ranking_basis") == "passage_lexical"
            and type(result.get("score")) in (int, float)
            and math.isfinite(result["score"]) and result["score"] > 0
        }
        with_direct = sum(bool(direct.intersection(urls)) for urls in hits)
        insight = (
            f"Research discovery: {attempted}/{len(planned)} planned searches attempted; "
            f"{with_links} returned eligible links; {with_fetched} linked to at least one fetched source; "
            f"{with_direct} linked to a selected lexical passage. "
            "Coverage does not establish complete research or verified claims."
        )
        warning = None
        if attempted < len(planned) or with_links < attempted or with_fetched < len(planned):
            warning = "Research coverage is partial; some planned angles lack fetched source evidence."
        elif with_direct < len(planned):
            warning = "Research coverage is partial; some planned angles lack selected lexical passages."
        return insight, warning

    def _build_insights(
        self,
        *,
        mode: str,
        sources: Sequence[Dict[str, Any]],
        results: Sequence[Dict[str, Any]],
        urls_found: int,
        pages_crawled: int,
        degraded: bool,
    ) -> List[str]:
        insights = [
            f"Search mode: {mode}.",
            f"Discovered {urls_found} candidate URLs and crawled {pages_crawled} pages.",
            f"Prepared {len(results)} result cards from available search evidence.",
        ]

        if sources:
            primary = sources[0].get("domain") or sources[0].get("title") or "unknown"
            insights.append(f"Primary source domain: {primary}.")

        if degraded:
            insights.append("Pipeline completed with degraded internet capability.")

        return insights

    def _build_diagnostics(
        self,
        *,
        mode: str,
        strategy: Mapping[str, Any],
        execution_time_ms: int,
        urls_found: int,
        pages_crawled: int,
        chunks_produced: int,
        source_count: int,
        degraded: bool = False,
        warnings: Optional[List[str]] = None,
        status: str = "ok",
    ) -> Dict[str, Any]:
        return {
            "status": status,
            "mode": mode,
            "strategy": strategy.get("query_strategy")
            or strategy.get("strategy")
            or "default",
            "latencyMs": execution_time_ms,
            "sourceCount": source_count,
            "urlsFound": urls_found,
            "pagesCrawled": pages_crawled,
            "chunksProduced": chunks_produced,
            "degraded": degraded,
            "warnings": warnings or [],
        }

    def _is_url_allowed(
        self,
        url: str,
        strategy: Mapping[str, Any],
    ) -> bool:
        parsed = urlparse(url)
        # netloc includes ports and userinfo; domain restrictions apply to the
        # actual hostname, regardless of those URL decorations.
        domain = (parsed.hostname or "").lower().removeprefix("www.")

        if parsed.scheme not in {"http", "https"} or not domain:
            return False

        blocked_domains = {
            value.lower().removeprefix("www.")
            for value in strategy.get("blocked_domains", []) or []
        }
        allowed_domains = {
            value.lower().removeprefix("www.")
            for value in strategy.get("allowed_domains", []) or []
        }

        if blocked_domains and any(domain == blocked or domain.endswith(f".{blocked}") for blocked in blocked_domains):
            return False

        if allowed_domains:
            return any(domain == allowed or domain.endswith(f".{allowed}") for allowed in allowed_domains)

        return True

    def _summarize_text(self, text: str, limit: int) -> str:
        normalized = " ".join((text or "").split())
        if len(normalized) <= limit:
            return normalized
        return normalized[: max(0, limit - 1)].rstrip() + "…"

    def _chunk_title(self, content: str, url: str, idx: int) -> str:
        for line in (content or "").splitlines():
            normalized = line.strip().lstrip("#").strip()
            if normalized:
                return normalized[:100]
        return urlparse(url).netloc or f"Result {idx + 1}"

    def _normalize_url(self, url: Optional[str]) -> Optional[str]:
        if not url:
            return None

        normalized = str(url).strip()
        if not normalized:
            return None

        if normalized.startswith("//"):
            normalized = f"https:{normalized}"

        parsed = urlparse(normalized)

        if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
            target = parse_qs(parsed.query).get("uddg", [None])[0]
            if target:
                return unquote(target)

        if parsed.scheme not in {"http", "https"}:
            return None

        return normalized

    def _provider_name(self, search_providers: Sequence[str] = ()) -> str:
        providers = list(dict.fromkeys(search_providers))
        if not providers:
            return "none"
        if len(providers) == 1:
            return providers[0]
        return "multi_search"


def _normalize_domain_list(value: Any) -> Optional[List[str]]:
    if value is None:
        return None

    if isinstance(value, str):
        raw_values = [item.strip() for item in value.split(",")]
    elif isinstance(value, Iterable):
        raw_values = [str(item).strip() for item in value]
    else:
        return None

    normalized = [
        item.lower().removeprefix("https://").removeprefix("http://").removeprefix("www.")
        for item in raw_values
        if item
    ]

    return list(dict.fromkeys(normalized)) or None
