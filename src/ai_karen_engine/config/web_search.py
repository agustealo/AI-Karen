"""Canonical web-search provider configuration defaults.

Configuration owns provider enablement, priority, endpoints, and default
instance lists. Runtime search services consume these values but do not own
them.
"""

import os
from typing import Any, Dict, List, Optional, Sequence

from ai_karen_engine.config.runtime import local_only_mode_enabled

_env_searxng = os.getenv("SEARXNG_URL")

DEFAULT_SEARXNG_INSTANCES: List[str] = list(
    dict.fromkeys(
        [
            *([_env_searxng] if _env_searxng else []),
            "http://searxng:8080",
            "http://127.0.0.1:8088",
            "http://localhost:8088",
            "https://searxng.site",
            "https://searx.be",
            "https://searxng.nicfab.eu",
            "https://search.ononoki.org",
            "https://priv.au",
            "https://searx.work",
            "https://searx.ctis.me",
            "https://searx.sethforprivacy.com",
            "https://searx.nakostu.me",
            "https://duskrose.com",
            "https://searx.prvcy.eu",
            "https://search.disroot.org",
        ]
    )
)


# Bounded search aggregation defaults; operator settings may override these.
DEFAULT_AGGREGATION_CONFIG: Dict[str, int] = {
    "max_providers": 5,
    "min_distinct_hosts": 3,
}


DEFAULT_PROVIDER_CONFIGS: Dict[str, Dict[str, Any]] = {
    "searxng": {
        "enabled": True,
        "priority": 110,
        "instances": DEFAULT_SEARXNG_INSTANCES,
    },
    "duckduckgo": {
        "enabled": True,
        "priority": 100,
    },
    "brave_search_free": {
        "enabled": True,
        "priority": 95,
    },
    "brave_search": {
        "enabled": False,
        "priority": 92,
        "api_url": "https://api.search.brave.com/res/v1/web/search",
    },
    "tavily": {
        "enabled": False,
        "priority": 90,
        "api_url": "https://api.tavily.com/search",
    },
    "mojeek": {
        "enabled": True,
        "priority": 88,
    },
    "startpage": {
        "enabled": True,
        "priority": 87,
    },
    "wikipedia": {
        # Encyclopedia retrieval is disabled by default for general web search.
        "enabled": False,
        "priority": 85,
    },
    "google_custom_search": {
        "enabled": False,
        "priority": 80,
        "api_url": "https://www.googleapis.com/customsearch/v1",
    },
}


def build_provider_configs(
    settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Build provider configs by merging defaults with caller settings.

    Caller settings take precedence over defaults.
    """
    safe_settings = settings or {}
    merged = {
        name: dict(config)
        for name, config in DEFAULT_PROVIDER_CONFIGS.items()
    }

    search_settings = safe_settings.get("search", safe_settings)
    if isinstance(search_settings, dict):
        for name, override in search_settings.items():
            if not isinstance(override, dict):
                continue
            if name not in merged:
                merged[name] = {}
            merged[name].update(override)

    if local_only_mode_enabled():
        for name, config in merged.items():
            config["enabled"] = False
            if name == "searxng" or "instances" in config:
                config["instances"] = []

    return merged
