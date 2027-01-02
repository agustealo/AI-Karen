"""
Web search client with support for multiple search providers.

This module now delegates provider selection to WebSearchProviderRegistry.
Provider configurations are sourced from central defaults and caller settings.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote_plus, urlsplit

import aiohttp
from bs4 import BeautifulSoup

from ai_karen_engine.services.search.web_search_provider_registry import (
    WebSearchProviderDescriptor,
    WebSearchProviderRegistry,
)

logger = logging.getLogger(__name__)


# These are the common coarse provider windows, not exact publication-date
# guarantees. Normalize only equivalent public inputs; never silently widen.
_SEARCH_TIME_RANGES = {
    "d": "d", "day": "d", "1d": "d", "24h": "d",
    "w": "w", "week": "w", "1w": "w", "7d": "w",
    "m": "m", "month": "m",
    "y": "y", "year": "y", "1y": "y",
}


def normalize_search_time_range(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        normalized = _SEARCH_TIME_RANGES.get(value.strip().casefold())
        if normalized is not None:
            return normalized
    raise ValueError("Unsupported search time range; choose day, week, month or year.")


def normalize_result_url(value: object) -> Optional[str]:
    """Return an absolute http(s) URL or None for unusable engine links.

    Search engines occasionally emit relative redirect wrappers (for example
    Brave's ``/go/v1/<token>`` links). They are not fetchable sources, so they
    must be rejected at the provider boundary rather than downstream.
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("//"):
        text = f"https:{text}"
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return text


def canonical_result_url(value: object) -> Optional[str]:
    """Return the comparison key for a result URL, or None when unusable.

    One owner for "is this the same source": fragments and a trailing slash must
    not turn one article into two admission slots.
    """
    normalized = normalize_result_url(value)
    if normalized is None:
        return None
    return urlsplit(normalized)._replace(fragment="").geturl().rstrip("/")


def result_url_diagnostics(
    provider: str, *, rejected: int = 0, duplicates: int = 0,
) -> List[str]:
    """Describe why provider rows were dropped before the result limit.

    A provider response that loses rows to URL admission must say so: silently
    returning fewer results is indistinguishable from a provider with no hits.
    """
    notes: List[str] = []
    if rejected:
        notes.append(
            f"{provider}: {rejected} result URL(s) were not absolute http(s) links "
            "and were dropped before the result limit"
        )
    if duplicates:
        notes.append(
            f"{provider}: {duplicates} duplicate result URL(s) were collapsed "
            "before the result limit"
        )
    return notes


def reported_publication_date(
    value: object, *, now: Optional[datetime] = None,
) -> tuple[Optional[str], Optional[datetime]]:
    """Accept bounded ISO dates or timezone-qualified timestamps, not guesses."""
    if not isinstance(value, str) or not value or len(value) > 64:
        return None, None
    try:
        if len(value) == 10:
            parsed = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return None, None
            parsed = parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None, None
    if parsed > (now if now is not None else datetime.now(timezone.utc)):
        return None, None
    return value, parsed


@dataclass
class SearchResult:
    """Individual search result"""
    title: str
    url: str
    snippet: str
    content: Optional[str] = None
    published_date: Optional[str] = None
    source: Optional[str] = None


@dataclass
class SearchResponse:
    """Complete search response"""
    query: str
    results: List[SearchResult]
    total_results: Optional[int] = None
    search_time: Optional[float] = None
    provider: str = "unknown"
    error: Optional[str] = None
    error_code: Optional[str] = None
    #: Admission notes for rows dropped before the result limit.
    diagnostics: List[str] = field(default_factory=list)


class WebSearchClient:
    """
    Multi-provider web search client.

    Provider selection and fallback order are delegated to
    WebSearchProviderRegistry instead of being hardcoded here.
    """

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        *,
        registry: Optional[WebSearchProviderRegistry] = None,
    ) -> None:
        self.settings = settings or {}
        self.session: Optional[aiohttp.ClientSession] = None
        self.registry = registry or WebSearchProviderRegistry(settings=self.settings)

    async def __aenter__(self) -> "WebSearchClient":
        if not self.session:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()
            self.session = None

    async def search(
        self,
        query: str,
        max_results: int = 5,
        time_range: Optional[str] = None,
        provider: Optional[str] = None,
        **kwargs: Any,
    ) -> SearchResponse:
        """
        Perform web search using the registry-selected provider.
        """
        timeout_sec = float(kwargs.get("timeout_seconds") or kwargs.get("timeout") or 30.0)
        if self.session is None:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout_sec),
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"},
            ) as session:
                self.session = session
                try:
                    return await self._execute_search(
                        query,
                        max_results=max_results,
                        time_range=time_range,
                        provider=provider,
                        timeout_sec=timeout_sec,
                        **kwargs,
                    )
                finally:
                    self.session = None

        return await self._execute_search(
            query,
            max_results=max_results,
            time_range=time_range,
            provider=provider,
            timeout_sec=timeout_sec,
            **kwargs,
        )

    async def _execute_search(
        self,
        query: str,
        max_results: int = 5,
        time_range: Optional[str] = None,
        provider: Optional[str] = None,
        timeout_sec: float = 30.0,
        **kwargs: Any,
    ) -> SearchResponse:
        if not query or not query.strip():
            return SearchResponse(
                query=query,
                results=[],
                provider="none",
                error="Empty query",
            )

        category = kwargs.get("category", "general")
        if category not in ("general", "news"):
            return SearchResponse(query=query, results=[], provider="none",
                                  error="Unsupported search category.",
                                  error_code="search_filter_invalid")
        try:
            time_range = normalize_search_time_range(time_range)
        except ValueError as exc:
            return SearchResponse(query=query, results=[], provider="none", error=str(exc),
                                  error_code="search_filter_invalid")
        required_filters = []
        if category == "news":
            required_filters.append("categories")
        if time_range is not None:
            required_filters.append("time_range")
        filter_options = {"required_filters": required_filters} if required_filters else {}
        selected = self.registry.select_provider(requested=provider, **filter_options)
        if not selected or (provider is not None and selected != provider):
            return SearchResponse(
                query=query,
                results=[],
                provider="none",
                error=("No enabled and eligible provider supports the requested search filters."
                       if required_filters else "Requested search provider is unavailable."
                       if provider is not None else "No enabled search providers are configured."),
                error_code=("search_provider_filter_unavailable" if required_filters else "search_provider_unavailable"),
            )

        deadline = time.monotonic() + timeout_sec

        # Determine encyclopedic / historical eligibility
        allow_encyclopedic = bool(kwargs.get("allow_encyclopedic", False))

        # The registry owns eligibility and order. Search transports may fail
        # independently; never mistake one failed endpoint for an unavailable
        # web.search capability.
        candidates = [selected]
        if provider is None:
            # Wikipedia is an encyclopedia, not a general-web search engine.
            # Allow it as a fallback/complementary provider when the query has
            # historical/encyclopedic intent or caller allowed encyclopedic sources.
            candidates = [candidate for candidate in candidates if candidate != "wikipedia"]
            candidates.extend(
                candidate
                for candidate in self.registry.sorted_enabled(**filter_options)
                if candidate not in candidates
                and candidate != "wikipedia"
                and self.registry.get_descriptor(candidate) is not None
                and self.registry.get_descriptor(candidate).health
                not in {"unhealthy", "degraded"}
            )
            if allow_encyclopedic and not required_filters:
                wiki_desc = self.registry.get_descriptor("wikipedia")
                if (
                    self.registry.is_enabled("wikipedia")
                    and wiki_desc is not None
                    and wiki_desc.health not in {"unhealthy", "degraded"}
                    and "wikipedia" not in candidates
                ):
                    candidates.append("wikipedia")

            if not candidates:
                return SearchResponse(
                    query=query, results=[], provider="none",
                    error="No general-web search provider available; Wikipedia requires explicit selection.",
                )
        # Search more than one healthy provider; a successful Wikipedia fallback
        # must not monopolize a broad web query. Keep the registry responsible
        # for eligibility and priority, and bound the number of providers tried.
        from ai_karen_engine.config.web_search import DEFAULT_AGGREGATION_CONFIG

        aggregation = dict(DEFAULT_AGGREGATION_CONFIG)
        configured = self.settings.get("aggregation", {})
        if isinstance(configured, dict):
            aggregation.update(configured)
        # Limit contributing result providers, not attempted transports. A failed
        # provider must not consume the fallback budget.
        provider_limit = max(1, min(int(aggregation["max_providers"]), len(candidates)))
        minimum_hosts = max(1, int(aggregation["min_distinct_hosts"]))
        if provider is not None:
            provider_limit = 1

        errors: list[str] = []
        provider_diagnostics: list[str] = []
        combined: list[SearchResult] = []
        seen_urls: set[str] = set()
        hosts: set[str] = set()
        contributing: list[str] = []
        for candidate in candidates:
            if not self._discovery_capacity_available(kwargs):
                errors.append("search_discovery_capacity_reached")
                break
            if time.monotonic() >= deadline:
                errors.append("search_budget_exhausted")
                break
            try:
                response = await self._search_with_provider(
                    candidate, query, max_results, time_range, deadline=deadline, **kwargs
                )
                if response.results:
                    if hasattr(self.registry, "set_health"):
                        self.registry.set_health(candidate, "healthy")
                elif response.error and any(code in response.error for code in ("401", "403", "429")):
                    if hasattr(self.registry, "set_health"):
                        self.registry.set_health(candidate, "degraded")
            except Exception as exc:
                logger.warning(
                    "Search provider %s failed: %s", candidate, type(exc).__name__
                )
                if hasattr(self.registry, "set_health"):
                    self.registry.set_health(candidate, "degraded")
                errors.append(f"{candidate}:{type(exc).__name__}")
                continue
            if not response.results:
                errors.append(f"{candidate}:{response.error or 'no_results'}")
                continue
            provider_diagnostics.extend(response.diagnostics)
            contributed = False
            for item in response.results:
                parsed = urlsplit(str(item.url or ""))
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    continue
                canonical = canonical_result_url(item.url)
                if canonical is None or canonical in seen_urls:
                    continue
                seen_urls.add(canonical)
                combined.append(item)
                hosts.add(parsed.hostname.lower().removeprefix("www."))
                contributed = True
            if contributed:
                contributing.append(candidate)
                if len(contributing) >= provider_limit:
                    break
            if len(combined) >= max_results and len(hosts) >= minimum_hosts:
                break

        if combined:
            # First pass chooses diverse hosts, second pass fills remaining slots.
            diverse: list[SearchResult] = []
            extras: list[SearchResult] = []
            selected_hosts: set[str] = set()
            for item in combined:
                hostname = (urlsplit(item.url).hostname or "").lower().removeprefix("www.")
                if hostname in selected_hosts:
                    extras.append(item)
                else:
                    diverse.append(item)
                    selected_hosts.add(hostname)
            selected = (diverse + extras)[:max_results]
            return SearchResponse(
                query=query, results=selected,
                total_results=len(combined),
                provider="+".join(contributing),
                diagnostics=provider_diagnostics,
            )

        return SearchResponse(
            query=query,
            results=[],
            provider="none",
            error="All enabled search providers failed or returned no results: "
            + "; ".join(errors),
            diagnostics=provider_diagnostics,
        )

    @staticmethod
    def _transport_options(options: Dict[str, Any]) -> Dict[str, Any]:
        """Prevent unmetered automatic redirect hops on governed requests."""
        if options.get("execution_meter") is not None:
            return {"allow_redirects": False}
        return {}

    @staticmethod
    def _discovery_capacity_available(options: Dict[str, Any]) -> bool:
        """A conservative search-stage scheduling ceiling, never a grant.

        The original meter still atomically authorizes every actual transport.
        This avoids exhausting the shared meter on intentionally deferred
        discovery requests. Concurrent external work remains meter-governed.
        """
        if "preserve_external_requests" not in options:
            return True
        from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

        preserve = options["preserve_external_requests"]
        meter = options.get("execution_meter")
        if (
            not isinstance(meter, ExecutionBudgetMeter)
            or not meter.retains_initial_budget_limits()
            or type(preserve) is not int
            or not 0 <= preserve <= meter.budget.max_external_requests
        ):
            raise PermissionError("Invalid discovery scheduling constraint.")
        return not meter.exhausted and meter.budget.max_external_requests - meter.external_requests > preserve

    @staticmethod
    async def _reserve_transport(options: Dict[str, Any]) -> None:
        """Reserve against the caller's existing meter before outbound I/O."""
        meter = options.get("execution_meter")
        if meter is None:
            if "preserve_external_requests" in options:
                raise PermissionError("Discovery scheduling requires an execution meter.")
            return
        from ai_karen_engine.core.runtime.contracts import ExecutionBudgetMeter

        if not isinstance(meter, ExecutionBudgetMeter):
            raise PermissionError("Invalid external execution meter.")
        if not meter.retains_initial_budget_limits():
            raise PermissionError("External execution budget changed.")
        if not WebSearchClient._discovery_capacity_available(options):
            # Do not attempt a denied reservation that would exhaust the
            # shared meter and prevent already-planned crawl work.
            raise PermissionError("Discovery scheduling capacity reached.")
        if not await meter.reserve_external_request():
            raise PermissionError("External request budget exhausted.")

    async def _search_with_provider(
        self,
        provider_name: str,
        query: str,
        max_results: int,
        time_range: Optional[str] = None,
        **kwargs: Any,
    ) -> SearchResponse:
        if not self.session:
            raise RuntimeError("Client not initialized. Use 'async with' context.")

        if provider_name == "duckduckgo":
            return await self._search_duckduckgo(query, max_results, **kwargs)
        if provider_name == "brave_search":
            return await self._search_brave_api(query, max_results, **kwargs)
        if provider_name == "brave_search_free":
            return await self._search_brave_free(query, max_results, **kwargs)
        if provider_name == "searxng":
            return await self._search_searxng(query, max_results, time_range, **kwargs)
        if provider_name == "tavily":
            return await self._search_tavily(query, max_results, time_range, **kwargs)
        if provider_name == "mojeek":
            return await self._search_mojeek(query, max_results, **kwargs)
        if provider_name == "wikipedia":
            return await self._search_wikipedia(query, max_results, **kwargs)
        if provider_name == "google_custom_search":
            return await self._search_google(query, max_results, time_range, **kwargs)
        if provider_name == "startpage":
            return await self._search_startpage(query, max_results, **kwargs)

        return SearchResponse(
            query=query,
            results=[],
            provider="none",
            error=f"Unknown provider: {provider_name}",
        )

    async def _search_duckduckgo(
        self,
        query: str,
        max_results: int,
        **kwargs: Any,
    ) -> SearchResponse:
        try:
            url = "https://html.duckduckgo.com/html/"
            params = {"q": query, "kl": "us-en"}
            headers = {
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
                "Referer": "https://duckduckgo.com/",
                "DNT": "1",
            }

            await self._reserve_transport(kwargs)

            async with self.session.get(url, params=params, headers=headers, **self._transport_options(kwargs)) as response:
                if response.status not in (200, 202):
                    return SearchResponse(
                        query=query,
                        results=[],
                        provider="duckduckgo",
                        error=f"HTTP {response.status}",
                    )

                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            results = []
            result_divs = soup.find_all("div", class_="result") or soup.find_all("div", class_="web-result")

            for div in result_divs:
                try:
                    title_elem = div.find("a", class_="result__a") or div.find("a", class_="result__url") or div.find("a")
                    snippet_elem = div.find("a", class_="result__snippet")
                    if not title_elem:
                        continue

                    title = title_elem.get_text(strip=True)
                    url = title_elem.get("href", "")
                    snippet = snippet_elem.get_text(strip=True) if snippet_elem else ""
                    if title and url:
                        results.append(SearchResult(title=title, url=url, snippet=snippet, source="duckduckgo"))
                except Exception as exc:
                    logger.warning("Failed to parse DuckDuckGo result: %s", exc)
                    continue
                if len(results) >= max_results:
                    break

            return SearchResponse(
                query=query,
                results=results,
                total_results=len(results),
                provider="duckduckgo",
            )
        except Exception as exc:
            logger.error("DuckDuckGo search error: %s", exc)
            return SearchResponse(query=query, results=[], provider="duckduckgo", error=str(exc))

    async def _search_searxng(
        self,
        query: str,
        max_results: int,
        time_range: Optional[str] = None,
        deadline: Optional[float] = None,
        **kwargs: Any,
    ) -> SearchResponse:
        config = self.registry.get_config("searxng")
        instances = config.get("instances") or []
        last_error = "All instances failed"

        # SearXNG can surface engine result links verbatim. Some engines wrap
        # every hit in an unresolvable relative redirect (for example Brave's
        # "/go/v1/<token>" links, which SearXNG itself does not serve). Those
        # URLs must never reach source admission: an empty-host URL would be
        # dropped later, silently turning a provider response into "no
        # results" and hiding the real cause.
        engines = config.get("engines")
        if isinstance(engines, str):
            engines = [part.strip() for part in engines.split(",") if part.strip()]

        for instance_url in instances[:4]:
            if deadline and time.monotonic() >= deadline:
                break
            try:
                remaining = max(0.5, (deadline - time.monotonic())) if deadline else 10.0
                timeout_val = min(8.0, remaining)
                timeout = aiohttp.ClientTimeout(total=timeout_val)
                url = f"{instance_url.rstrip('/')}/search"
                category = kwargs.get("category", "general")
                if category not in ("general", "news"):
                    return SearchResponse(query=query, results=[], provider="searxng",
                                          error="Unsupported search category.")
                params = {"q": query, "format": "json", "safesearch": 1, "categories": category}
                if engines:
                    params["engines"] = ",".join(str(engine) for engine in engines)
                if time_range:
                    time_map = {"d": "day", "w": "week", "m": "month", "y": "year"}
                    params["time_range"] = time_map[normalize_search_time_range(time_range)]

                await self._reserve_transport(kwargs)

                async with self.session.get(url, params=params, timeout=timeout, **self._transport_options(kwargs)) as response:
                    if response.status != 200:
                        last_error = f"HTTP {response.status} from {instance_url}"
                        continue

                    data = await response.json()
                    results: List[SearchResult] = []
                    rejected_urls = 0
                    duplicate_urls = 0
                    seen_urls: set[str] = set()
                    # Admission happens before the limit: a malformed or duplicate
                    # row must not consume a result slot that a usable URL behind
                    # it would have filled.
                    for item in data.get("results", []):
                        result_url = normalize_result_url(item.get("url"))
                        if result_url is None:
                            rejected_urls += 1
                            continue
                        canonical = canonical_result_url(result_url)
                        if canonical in seen_urls:
                            duplicate_urls += 1
                            continue
                        seen_urls.add(canonical)
                        if len(results) >= max_results:
                            continue
                        results.append(
                            SearchResult(
                                title=item.get("title", ""),
                                url=result_url,
                                snippet=item.get("content") or "",
                                content=item.get("content"),
                                published_date=reported_publication_date(
                                    item.get("publishedDate") or item.get("published_date")
                                )[0],
                                source=f"searxng ({instance_url})",
                            )
                        )

                    diagnostics = result_url_diagnostics(
                        "searxng", rejected=rejected_urls, duplicates=duplicate_urls
                    )

                    if results:
                        return SearchResponse(
                            query=query,
                            results=results,
                            total_results=len(results),
                            provider="searxng",
                            diagnostics=diagnostics,
                        )

                    if rejected_urls:
                        last_error = (
                            f"searxng: {rejected_urls} result URL(s) from {instance_url} "
                            "were not absolute http(s) links"
                        )
                    elif duplicate_urls:
                        last_error = (
                            f"searxng: {duplicate_urls} duplicate result URL(s) from "
                            f"{instance_url}"
                        )
                    else:
                        last_error = f"No results from {instance_url}"
            except Exception as exc:
                last_error = f"Error from {instance_url}: {exc}"
                logger.debug("SearxNG instance %s failed: %s", instance_url, exc)
                continue

        return SearchResponse(query=query, results=[], provider="searxng", error=last_error)

    async def _search_brave_api(
        self,
        query: str,
        max_results: int,
        **kwargs: Any,
    ) -> SearchResponse:
        config = self.registry.get_config("brave_search")
        api_key = self.settings.get("brave_api_key") or config.get("api_key")
        api_url = config.get("api_url", "https://api.search.brave.com/res/v1/web/search")

        try:
            params = {"q": query, "count": max_results}
            headers = {"Accept": "application/json", "X-Subscription-Token": api_key}

            await self._reserve_transport(kwargs)

            async with self.session.get(api_url, params=params, headers=headers, **self._transport_options(kwargs)) as response:
                if response.status != 200:
                    return SearchResponse(
                        query=query,
                        results=[],
                        provider="brave_search",
                        error=f"HTTP {response.status}",
                    )

                data = await response.json()
                results = []
                for item in data.get("web", {}).get("results", []):
                    results.append(
                        SearchResult(
                            title=item.get("title", ""),
                            url=item.get("url", ""),
                            snippet=item.get("description") or "",
                            content=item.get("description"),
                            source="brave_search",
                        )
                    )

                return SearchResponse(
                    query=query,
                    results=results,
                    total_results=len(results),
                    provider="brave_search",
                )
        except Exception as exc:
            logger.error("Brave API search error: %s", exc)
            return SearchResponse(query=query, results=[], provider="brave_search", error=str(exc))

    async def _search_brave_free(
        self,
        query: str,
        max_results: int,
        **kwargs: Any,
    ) -> SearchResponse:
        try:
            url = "https://search.brave.com/search"
            params = {"q": query}
            headers = {
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.8,*/*;q=0.8",
            }

            await self._reserve_transport(kwargs)

            async with self.session.get(url, params=params, headers=headers, **self._transport_options(kwargs)) as response:
                if response.status != 200:
                    return SearchResponse(
                        query=query,
                        results=[],
                        provider="brave_search_free",
                        error=f"HTTP {response.status}",
                    )

                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            results = []
            snippets = soup.find_all("div", class_="snippet") or soup.find_all("div", class_="result")

            for div in snippets:
                try:
                    title_elem = div.find("div", class_="title") or div.find("a")
                    link_elem = div.find("a")
                    snippet_elem = div.find("div", class_="search-snippet-content") or div.find("p")

                    if title_elem and link_elem:
                        url = link_elem.get("href", "")
                        if url.startswith("http"):
                            results.append(
                                SearchResult(
                                    title=title_elem.get_text(strip=True),
                                    url=url,
                                    snippet=snippet_elem.get_text(strip=True) if snippet_elem else "",
                                    source="brave_search_free",
                                )
                            )
                except Exception:
                    continue
                if len(results) >= max_results:
                    break

            return SearchResponse(
                query=query,
                results=results,
                total_results=len(results),
                provider="brave_search_free",
            )
        except Exception as exc:
            logger.error("Brave free search error: %s", exc)
            return SearchResponse(query=query, results=[], provider="brave_search_free", error=str(exc))

    async def _search_mojeek(
        self,
        query: str,
        max_results: int,
        **kwargs: Any,
    ) -> SearchResponse:
        try:
            url = "https://www.mojeek.com/search"
            params = {"q": query}
            headers = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.8,*/*;q=0.8"}

            await self._reserve_transport(kwargs)

            async with self.session.get(url, params=params, headers=headers, **self._transport_options(kwargs)) as response:
                if response.status != 200:
                    return SearchResponse(
                        query=query,
                        results=[],
                        provider="mojeek",
                        error=f"HTTP {response.status}",
                    )

                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            results = []
            result_items = soup.select('li[class^="r"]')

            for li in result_items:
                try:
                    title_elem = li.find("a", class_="title")
                    snippet_elem = li.find("p", class_="s")
                    if title_elem:
                        href = title_elem.get("href", "")
                        if href.startswith("http"):
                            results.append(
                                SearchResult(
                                    title=title_elem.get_text(strip=True),
                                    url=href,
                                    snippet=snippet_elem.get_text(strip=True) if snippet_elem else "",
                                    source="mojeek",
                                )
                            )
                except Exception:
                    continue
                if len(results) >= max_results:
                    break

            return SearchResponse(
                query=query,
                results=results,
                total_results=len(results),
                provider="mojeek",
            )
        except Exception as exc:
            logger.error("Mojeek search error: %s", exc)
            return SearchResponse(query=query, results=[], provider="mojeek", error=str(exc))

    async def _search_wikipedia(
        self,
        query: str,
        max_results: int,
        **kwargs: Any,
    ) -> SearchResponse:
        try:
            search_url = "https://en.wikipedia.org/w/api.php"
            search_params = {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "format": "json",
                "srlimit": max_results,
            }
            headers = {"User-Agent": "AI-Karen-Search-Plugin/1.0 (https://ai-karen.ai; contact@ai-karen.ai)"}

            await self._reserve_transport(kwargs)

            async with self.session.get(search_url, params=search_params, headers=headers, **self._transport_options(kwargs)) as response:
                if response.status != 200:
                    return SearchResponse(
                        query=query,
                        results=[],
                        provider="wikipedia",
                        error=f"HTTP {response.status}",
                    )

                search_data = await response.json()
                page_titles = [item.get("title") for item in search_data.get("query", {}).get("search", [])]

            if page_titles:
                extract_params = {
                    "action": "query",
                    "titles": "|".join(page_titles[:max_results]),
                    "prop": "extracts",
                    "exintro": "1",
                    "explaintext": "1",
                    "format": "json",
                    "exsectionformat": "plain",
                }

                await self._reserve_transport(kwargs)

                async with self.session.get(search_url, params=extract_params, headers=headers, **self._transport_options(kwargs)) as response:
                    if response.status != 200:
                        return await self._wikipedia_fallback_results(search_data, query)

                    extract_data = await response.json()

                results = []
                pages = extract_data.get("query", {}).get("pages", {})

                for item in search_data.get("query", {}).get("search", []):
                    title = item.get("title", "")
                    page_id = str(item.get("pageid"))
                    snippet = BeautifulSoup(item.get("snippet", ""), "html.parser").get_text()
                    content = pages.get(page_id, {}).get("extract") if page_id in pages else None

                    results.append(
                        SearchResult(
                            title=title,
                            url=f"https://en.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                            snippet=snippet,
                            content=content,
                            source="wikipedia",
                        )
                    )

                return SearchResponse(
                    query=query,
                    results=results,
                    total_results=len(results),
                    provider="wikipedia",
                )

            return SearchResponse(query=query, results=[], provider="wikipedia")
        except Exception as exc:
            logger.error("Wikipedia search error: %s", exc)
            return SearchResponse(query=query, results=[], provider="wikipedia", error=str(exc))

    async def _wikipedia_fallback_results(self, search_data: Any, query: str) -> SearchResponse:
        results = []
        for item in search_data.get("query", {}).get("search", []):
            title = item.get("title", "")
            snippet = BeautifulSoup(item.get("snippet", ""), "html.parser").get_text()
            results.append(
                SearchResult(
                    title=title,
                    url=f"https://en.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                    snippet=snippet,
                    source="wikipedia",
                )
            )

        return SearchResponse(
            query=query,
            results=results,
            total_results=len(results),
            provider="wikipedia",
        )

    async def _search_tavily(
        self,
        query: str,
        max_results: int,
        time_range: Optional[str] = None,
        **kwargs: Any,
    ) -> SearchResponse:
        config = self.registry.get_config("tavily")
        api_key = self.settings.get("tavily_api_key") or config.get("api_key")
        api_url = config.get("api_url", "https://api.tavily.com/search")

        try:
            days = None
            if time_range:
                time_map = {"d": 1, "w": 7, "m": 30, "y": 365}
                days = time_map[normalize_search_time_range(time_range)]

            payload = {
                "api_key": api_key,
                "query": query,
                "max_results": max_results,
                "search_depth": "basic",
                "include_answer": False,
                "include_raw_content": True,
                "include_images": False,
            }
            if days:
                payload["days"] = days

            await self._reserve_transport(kwargs)

            async with self.session.post(api_url, json=payload, **self._transport_options(kwargs)) as response:
                data = await response.json()

            if response.status != 200:
                error_msg = data.get("message", f"HTTP {response.status}")
                return SearchResponse(query=query, results=[], provider="tavily", error=error_msg)

            results = []
            for item in data.get("results", []):
                results.append(
                    SearchResult(
                        title=item.get("title", ""),
                        url=item.get("url", ""),
                        snippet=item.get("content") or "",
                        content=item.get("raw_content"),
                        published_date=item.get("published_date"),
                        source="tavily",
                    )
                )

            return SearchResponse(
                query=query,
                results=results,
                total_results=data.get("num_results"),
                search_time=data.get("answer_time_seconds"),
                provider="tavily",
            )
        except Exception as exc:
            logger.error("Tavily search error: %s", exc, exc_info=True)
            return SearchResponse(query=query, results=[], provider="tavily", error=str(exc))

    async def _search_google(
        self,
        query: str,
        max_results: int,
        time_range: Optional[str] = None,
        **kwargs: Any,
    ) -> SearchResponse:
        config = self.registry.get_config("google_custom_search")
        api_key = self.settings.get("google_api_key") or config.get("api_key")
        cx_id = self.settings.get("google_cx_id") or config.get("cx_id")
        api_url = config.get("api_url", "https://www.googleapis.com/customsearch/v1")

        try:
            params = {"key": api_key, "cx": cx_id, "q": query, "num": max_results}
            if time_range:
                params["dateRestrict"] = f"{normalize_search_time_range(time_range)}1"

            await self._reserve_transport(kwargs)

            async with self.session.get(api_url, params=params, **self._transport_options(kwargs)) as response:
                data = await response.json()

            if response.status != 200:
                error_msg = data.get("error", {}).get("message", f"HTTP {response.status}")
                return SearchResponse(
                    query=query,
                    results=[],
                    provider="google_custom_search",
                    error=error_msg,
                )

            results = []
            for item in data.get("items", []):
                results.append(
                    SearchResult(
                        title=item.get("title", ""),
                        url=item.get("link", ""),
                        snippet=item.get("snippet", ""),
                        source="google_custom_search",
                    )
                )

            return SearchResponse(
                query=query,
                results=results,
                total_results=data.get("searchInformation", {}).get("totalResults"),
                search_time=data.get("searchInformation", {}).get("searchTime"),
                provider="google_custom_search",
            )
        except Exception as exc:
            logger.error("Google Custom Search error: %s", exc, exc_info=True)
            return SearchResponse(
                query=query,
                results=[],
                provider="google_custom_search",
                error=str(exc),
            )

    async def _search_startpage(
        self,
        query: str,
        max_results: int,
        **kwargs: Any,
    ) -> SearchResponse:
        try:
            url = "https://www.startpage.com/sp/search"
            data = {"query": query, "cat": "web", "language": "english"}
            headers = {"Origin": "https://www.startpage.com", "Referer": "https://www.startpage.com/"}

            await self._reserve_transport(kwargs)

            async with self.session.post(url, data=data, headers=headers, **self._transport_options(kwargs)) as response:
                if response.status != 200:
                    return SearchResponse(
                        query=query,
                        results=[],
                        provider="startpage",
                        error=f"HTTP {response.status}",
                    )

                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            results = []
            items = soup.find_all("div", class_="w-gl__result")

            for item in items[:max_results]:
                try:
                    title_elem = item.find("a", class_="w-gl__result-title")
                    link_elem = title_elem if title_elem else item.find("a")
                    snippet_elem = item.find("p", class_="w-gl__description")

                    if link_elem:
                        href = link_elem.get("href", "")
                        if href.startswith("http"):
                            results.append(
                                SearchResult(
                                    title=link_elem.get_text(strip=True),
                                    url=href,
                                    snippet=snippet_elem.get_text(strip=True) if snippet_elem else "",
                                    source="startpage",
                                )
                            )
                except Exception as exc:
                    logger.debug("Failed to parse Startpage result: %s", exc)
                    continue

            return SearchResponse(
                query=query,
                results=results,
                total_results=len(results),
                provider="startpage",
            )
        except Exception as exc:
            logger.warning("Startpage search failed: %s", exc)
            return SearchResponse(query=query, results=[], provider="startpage", error=str(exc))

    def is_configured(self) -> bool:
        return any(self.registry.is_enabled(name) for name in self.registry.descriptors)

    def get_available_providers(self) -> List[str]:
        return [name for name in self.registry.descriptors if self.registry.is_enabled(name)]
