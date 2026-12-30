"""Canonical registry and runtime adapter for first-party workflow capabilities.

This module owns the single definition, JSON Schema contract, live eligibility
check, config validator, and governed execution adapter for non-task executable
workflow steps in Automation Studio (starting with P4B governed Search).

It introduces NO parallel runtime, parser, or provider registry: execution
delegates exclusively to ``PluginService.execute_plugin("intelligent-search")``,
which enforces ``RuntimePolicyEnforcer.bind_standalone_search_policy``,
``ActionExecutionGate``, ``ExecutionBudgetMeter``, ``ExtensionExecutionService``,
and ``InternetCapabilityService``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.config.config_manager import get_config_value
from ai_karen_engine.config.runtime import local_only_mode_enabled
from ai_karen_engine.config.web_search import build_provider_configs

if TYPE_CHECKING:
    from ai_karen_engine.extensions.automation.contracts import (
        AutomationCapabilityDescriptor,
    )

logger = logging.getLogger(__name__)

WORKFLOW_PROVIDER_ID = "karen-jobs"
INTELLIGENT_SEARCH_CAPABILITY_ID = "karen.capability.search.intelligent"
INTELLIGENT_SEARCH_PLUGIN_ID = "intelligent-search"
INTELLIGENT_SEARCH_DISPLAY_NAME = "Governed Web Search"
INTELLIGENT_SEARCH_DESCRIPTION = (
    "Run a governed live web or news search through Karen's search providers "
    "and produce verified sources and citations for downstream steps."
)

_ALLOWED_SEARCH_MODES = ("general", "news", "docs", "deep_research", "weather")
_ALLOWED_TIME_RANGES = ("day", "week", "month", "year")
_ALLOWED_SEARCH_ROLES = frozenset({"user", "admin", "developer"})
_DOMAIN_PATTERN = re.compile(r"^[A-Za-z0-9.-]{1,253}$")

INTELLIGENT_SEARCH_INPUT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["query"],
    "properties": {
        "query": {
            "type": "string",
            "title": "Search query",
            "description": "What to search for on the live web.",
            "minLength": 1,
            "maxLength": 500,
        },
        "mode": {
            "type": "string",
            "title": "Search mode",
            "description": "Retrieval strategy to run.",
            "enum": list(_ALLOWED_SEARCH_MODES),
            "default": "news",
        },
        "max_urls": {
            "type": "integer",
            "title": "Maximum sources",
            "description": "Maximum number of source URLs to acquire (1-10).",
            "minimum": 1,
            "maximum": 10,
            "default": 5,
        },
        "time_range": {
            "type": "string",
            "title": "Time range",
            "description": "Optional freshness window supported by the search provider.",
            "enum": list(_ALLOWED_TIME_RANGES),
        },
        "allowed_domains": {
            "type": "array",
            "title": "Allowed domains",
            "description": "Optional domains to restrict results to.",
            "items": {"type": "string", "minLength": 1, "maxLength": 253},
            "maxItems": 20,
        },
        "blocked_domains": {
            "type": "array",
            "title": "Blocked domains",
            "description": "Optional domains to exclude from results.",
            "items": {"type": "string", "minLength": 1, "maxLength": 253},
            "maxItems": 20,
        },
    },
}

INTELLIGENT_SEARCH_OUTPUT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["query", "mode", "status", "provider", "source_count", "degraded", "sources"],
    "properties": {
        "query": {"type": "string"},
        "mode": {"type": "string"},
        "status": {"type": "string"},
        "provider": {"type": "string"},
        "source_count": {"type": "integer"},
        "degraded": {"type": "boolean"},
        "sources": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "domain": {"type": "string"},
                    "snippet": {"type": "string"},
                    "publishedDate": {"type": "string"},
                    "search_provider": {"type": "string"},
                    "evidence_level": {"type": "string"},
                },
            },
        },
    },
}

INTELLIGENT_SEARCH_VERIFICATION_CONTRACT: Dict[str, Any] = {
    "version": "structured-output.v1",
    "schema": INTELLIGENT_SEARCH_OUTPUT_SCHEMA,
}


class WorkflowCapabilityUnavailable(RuntimeError):
    """A workflow capability is disabled, unconfigured, or unauthorized."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class CapabilityEligibility:
    supported: bool
    reason_code: Optional[str] = None
    reason: Optional[str] = None


@dataclass
class CapabilityStepOutcome:
    """Typed step result compatible with ``job_bindings.resolve_step_inputs``."""

    correlation_id: str
    status: str  # "ok" | "degraded" | "error"
    success: bool
    answer: str
    sources: List[Dict[str, Any]] = field(default_factory=list)
    citations: List[Dict[str, Any]] = field(default_factory=list)
    structured_content: Optional[Dict[str, Any]] = None
    degraded: bool = False
    degradation_reason: Optional[str] = None
    actual_provider: Optional[str] = None
    actual_model: Optional[str] = None


def is_known_workflow_capability(capability_id: Optional[str]) -> bool:
    return str(capability_id or "").strip() == INTELLIGENT_SEARCH_CAPABILITY_ID


def workflow_capability_display_name(capability_id: str) -> str:
    if capability_id == INTELLIGENT_SEARCH_CAPABILITY_ID:
        return INTELLIGENT_SEARCH_DISPLAY_NAME
    return capability_id


def workflow_capability_output_contract(capability_id: str) -> Dict[str, Any]:
    if capability_id == INTELLIGENT_SEARCH_CAPABILITY_ID:
        return {
            "version": "structured-output.v1",
            "schema": INTELLIGENT_SEARCH_OUTPUT_SCHEMA,
        }
    return {}


def _normalize_domain_entries(raw: Any, *, field_name: str) -> List[str]:
    if not isinstance(raw, list):
        raise ValueError(f"Search {field_name} must be a list of domain names")
    if len(raw) > 20:
        raise ValueError(f"Search {field_name} exceeds the maximum of 20 domains")
    normalized: List[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str):
            raise ValueError(f"Search {field_name} entries must be strings")
        domain = entry.strip().lower()
        if not domain:
            continue
        if (
            len(domain) > 253
            or "://" in domain
            or "/" in domain
            or not _DOMAIN_PATTERN.fullmatch(domain)
        ):
            raise ValueError(f"Invalid domain in {field_name}: {entry!r}")
        if domain not in seen:
            seen.add(domain)
            normalized.append(domain)
    return normalized


def normalize_workflow_capability_config(
    capability_id: str,
    raw_config: Any,
) -> Dict[str, Any]:
    """Validate and canonicalize a workflow capability step's configuration."""
    if capability_id != INTELLIGENT_SEARCH_CAPABILITY_ID:
        raise ValueError(f"Unsupported workflow capability: {capability_id!r}")
    if not isinstance(raw_config, Mapping):
        raise ValueError("Governed Web Search requires a configuration object")

    allowed_keys = set(INTELLIGENT_SEARCH_INPUT_SCHEMA["properties"].keys())
    unknown_keys = sorted(set(raw_config.keys()) - allowed_keys)
    if unknown_keys:
        raise ValueError(
            f"Unsupported Governed Web Search config fields: {', '.join(unknown_keys)}"
        )

    raw_query = raw_config.get("query")
    if not isinstance(raw_query, str) or not raw_query.strip():
        raise ValueError("Governed Web Search requires a non-empty query")
    query = " ".join(raw_query.split())
    if len(query) > 500:
        raise ValueError("Governed Web Search query exceeds 500 characters")

    raw_mode = raw_config.get("mode", "news")
    if not isinstance(raw_mode, str) or raw_mode.strip() not in _ALLOWED_SEARCH_MODES:
        raise ValueError(
            f"Unsupported search mode {raw_mode!r}; choose one of {', '.join(_ALLOWED_SEARCH_MODES)}"
        )
    mode = raw_mode.strip()

    normalized: Dict[str, Any] = {"query": query, "mode": mode}

    if "max_urls" in raw_config and raw_config["max_urls"] is not None:
        max_urls = raw_config["max_urls"]
        if type(max_urls) is not int or not 1 <= max_urls <= 10:
            raise ValueError("Governed Web Search max_urls must be an integer between 1 and 10")
        normalized["max_urls"] = max_urls
    else:
        normalized["max_urls"] = 5

    if "time_range" in raw_config and raw_config["time_range"] not in (None, ""):
        raw_range = raw_config["time_range"]
        if not isinstance(raw_range, str) or raw_range.strip() not in _ALLOWED_TIME_RANGES:
            raise ValueError(
                f"Unsupported time_range {raw_range!r}; choose one of {', '.join(_ALLOWED_TIME_RANGES)}"
            )
        normalized["time_range"] = raw_range.strip()

    for domain_key in ("allowed_domains", "blocked_domains"):
        if domain_key in raw_config and raw_config[domain_key] is not None:
            domains = _normalize_domain_entries(raw_config[domain_key], field_name=domain_key)
            if domains:
                normalized[domain_key] = domains

    if mode == "weather" and any(
        key in normalized for key in ("time_range", "allowed_domains", "blocked_domains")
    ):
        raise ValueError(
            "Weather search mode does not support time_range or domain restrictions"
        )

    return normalized


async def evaluate_search_capability_eligibility(
    user: UserData,
    *,
    plugin_service: Any = None,
) -> CapabilityEligibility:
    """Inspect live runtime eligibility for Governed Web Search without executing it."""
    if local_only_mode_enabled():
        return CapabilityEligibility(
            supported=False,
            reason_code="local_only_mode_enabled",
            reason="Live web search is unavailable while local-only mode is enabled.",
        )

    roles = {str(role).strip().lower() for role in (user.roles or []) if str(role).strip()}
    if not (roles & _ALLOWED_SEARCH_ROLES):
        return CapabilityEligibility(
            supported=False,
            reason_code="role_not_permitted",
            reason="Your account role is not authorized to run Governed Web Search.",
        )

    runtime_search = get_config_value("search", {})
    settings = {"search": dict(runtime_search)} if isinstance(runtime_search, Mapping) else {}
    provider_configs = build_provider_configs(settings)
    enabled_providers = [
        name
        for name, cfg in provider_configs.items()
        if isinstance(cfg, Mapping) and bool(cfg.get("enabled", False))
    ]
    if not enabled_providers:
        return CapabilityEligibility(
            supported=False,
            reason_code="search_providers_unconfigured",
            reason="No web search providers are enabled in runtime configuration.",
        )

    service = plugin_service
    if service is None:
        try:
            from ai_karen_engine.services.plugin_service import get_plugin_service

            service = get_plugin_service()
        except Exception as exc:
            logger.warning(
                "workflow_capability.plugin_service_unavailable",
                extra={"error_type": type(exc).__name__},
            )
            return CapabilityEligibility(
                supported=False,
                reason_code="plugin_service_unavailable",
                reason="Search plugin runtime is currently unavailable.",
            )

    try:
        plugin_info = await service.get_plugin_info(INTELLIGENT_SEARCH_PLUGIN_ID)
    except Exception as exc:
        logger.warning(
            "workflow_capability.plugin_lookup_failed",
            extra={"error_type": type(exc).__name__},
        )
        return CapabilityEligibility(
            supported=False,
            reason_code="search_plugin_unavailable",
            reason="Intelligent Search plugin could not be verified.",
        )

    if not isinstance(plugin_info, Mapping):
        return CapabilityEligibility(
            supported=False,
            reason_code="search_plugin_not_installed",
            reason="Intelligent Search plugin is not installed.",
        )

    status = str(plugin_info.get("status") or "").strip().lower()
    if status not in {"enabled", "active", "ready"}:
        return CapabilityEligibility(
            supported=False,
            reason_code="search_plugin_disabled",
            reason="Intelligent Search plugin is currently disabled.",
        )

    health = str(plugin_info.get("health") or "").strip().lower()
    if health == "unavailable":
        return CapabilityEligibility(
            supported=False,
            reason_code="search_plugin_unhealthy",
            reason="Intelligent Search plugin is currently unavailable.",
        )

    return CapabilityEligibility(supported=True)


_CONSUMABLE_CAPABILITY_BINDINGS: Dict[str, Dict[str, str]] = {
    INTELLIGENT_SEARCH_CAPABILITY_ID: {
        "query": "string",
    },
}


def validate_workflow_capability_bindings(
    capability_id: str,
    bindings: Sequence[Mapping[str, Any]],
) -> None:
    """Reject step input bindings that the capability adapter cannot consume."""
    allowed = _CONSUMABLE_CAPABILITY_BINDINGS.get(capability_id)
    if allowed is None:
        raise ValueError(f"Unsupported workflow capability: {capability_id!r}")
    for binding in bindings or ():
        name = str(binding.get("name") or "")
        declared_type = str(binding.get("type") or "")
        expected_type = allowed.get(name)
        if expected_type is None:
            supported_names = ", ".join(sorted(allowed)) or "none"
            raise ValueError(
                f"Capability {capability_id!r} cannot consume bound input {name!r}; "
                f"supported bound inputs: {supported_names}"
            )
        if declared_type != expected_type:
            raise ValueError(
                f"Capability {capability_id!r} bound input {name!r} must have type "
                f"{expected_type!r}, got {declared_type!r}"
            )


async def discover_native_workflow_capabilities(
    user: UserData,
    *,
    plugin_service: Any = None,
) -> Tuple["AutomationCapabilityDescriptor", ...]:
    """Emit first-party executable capability descriptors for ``karen-jobs``."""
    from ai_karen_engine.extensions.automation.contracts import (
        AutomationCapabilityCategory,
        AutomationCapabilityDescriptor,
    )

    eligibility = await evaluate_search_capability_eligibility(
        user, plugin_service=plugin_service,
    )
    return (
        AutomationCapabilityDescriptor(
            capability_id=INTELLIGENT_SEARCH_CAPABILITY_ID,
            category=AutomationCapabilityCategory.ACTION,
            display_name=INTELLIGENT_SEARCH_DISPLAY_NAME,
            description=INTELLIGENT_SEARCH_DESCRIPTION,
            input_schema=INTELLIGENT_SEARCH_INPUT_SCHEMA,
            output_schema=INTELLIGENT_SEARCH_OUTPUT_SCHEMA,
            requires_approval=False,
            supported=eligibility.supported,
        ),
    )


def _search_parameters_from_config(
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Build the governed ``intelligent-search`` plugin payload from validated config."""
    params: Dict[str, Any] = {
        "query": str(config["query"]),
        "mode": str(config.get("mode") or "news"),
        "max_urls": int(config.get("max_urls") or 5),
    }
    if config.get("time_range"):
        params["time_range"] = str(config["time_range"])
    if config.get("allowed_domains"):
        params["allowed_domains"] = list(config["allowed_domains"])
    if config.get("blocked_domains"):
        params["blocked_domains"] = list(config["blocked_domains"])
    return params


def _bounded_source_entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, Mapping):
        return None
    url = str(raw.get("url") or "").strip()
    if not url:
        return None
    entry: Dict[str, Any] = {
        "id": str(raw.get("id") or "")[:64],
        "title": str(raw.get("title") or "")[:300],
        "url": url[:2048],
        "domain": str(raw.get("domain") or "")[:253],
        "snippet": str(raw.get("snippet") or "")[:1000],
        "search_provider": str(raw.get("search_provider") or "unknown")[:64],
        "evidence_level": str(raw.get("evidence_level") or "search_snippet")[:64],
    }
    published = raw.get("publishedDate")
    if isinstance(published, str) and published.strip():
        entry["publishedDate"] = published.strip()[:64]
    return entry


def _bounded_citation_entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, Mapping):
        return None
    url = str(raw.get("url") or "").strip()
    if not url:
        return None
    return {
        "url": url[:2048],
        "title": str(raw.get("title") or "")[:300],
    }


async def execute_workflow_capability(
    *,
    capability_id: str,
    config: Mapping[str, Any],
    user: UserData,
    correlation_id: str,
    session_id: Optional[str] = None,
    bound_inputs: Optional[Mapping[str, Any]] = None,
    plugin_service: Any = None,
) -> CapabilityStepOutcome:
    """Execute one governed workflow capability step via its canonical owner."""
    if capability_id != INTELLIGENT_SEARCH_CAPABILITY_ID:
        raise WorkflowCapabilityUnavailable(
            "capability_unsupported",
            f"Unsupported workflow capability: {capability_id}",
        )

    effective_config = dict(config) if isinstance(config, Mapping) else {}
    if bound_inputs:
        allowed_bindings = _CONSUMABLE_CAPABILITY_BINDINGS[capability_id]
        for key, value in bound_inputs.items():
            if key not in allowed_bindings:
                raise ValueError(
                    f"Capability {capability_id!r} cannot consume bound input {key!r}"
                )
            if allowed_bindings[key] == "string" and not isinstance(value, str):
                raise ValueError(
                    f"Capability {capability_id!r} bound input {key!r} must be a string"
                )
            effective_config[key] = value

    normalized_config = normalize_workflow_capability_config(
        capability_id, effective_config,
    )

    service = plugin_service
    if service is None:
        from ai_karen_engine.services.plugin_service import get_plugin_service

        service = get_plugin_service()

    eligibility = await evaluate_search_capability_eligibility(
        user, plugin_service=service,
    )
    if not eligibility.supported:
        raise WorkflowCapabilityUnavailable(
            eligibility.reason_code or "capability_unavailable",
            eligibility.reason or "Governed Web Search is currently unavailable.",
        )

    from ai_karen_engine.services.plugin_service import ExecutionStatus

    parameters = _search_parameters_from_config(normalized_config)
    plugin_result = await service.execute_plugin(
        plugin_name=INTELLIGENT_SEARCH_PLUGIN_ID,
        parameters=parameters,
        timeout_seconds=60,
        user_id=str(user.user_id),
        tenant_id=str(user.tenant_id),
        session_id=session_id,
        correlation_id=correlation_id,
        roles=[str(role) for role in (user.roles or [])],
        permissions=[str(perm) for perm in (user.permissions or [])],
    )

    payload = plugin_result.result if isinstance(plugin_result.result, Mapping) else None
    if plugin_result.status is not ExecutionStatus.COMPLETED or payload is None:
        reason = str(
            plugin_result.error_code
            or (payload.get("status") if isinstance(payload, Mapping) else None)
            or "search_execution_failed"
        )[:120]
        return CapabilityStepOutcome(
            correlation_id=correlation_id,
            status="error",
            success=False,
            answer="",
            degraded=True,
            degradation_reason=reason,
        )

    raw_status = str(payload.get("status") or "").strip().lower() or "error"
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), Mapping) else {}
    degraded_flag = bool(metadata.get("degraded", False))
    provider = str(
        payload.get("provider") or metadata.get("provider") or "unknown"
    ).strip()[:160]

    sources = [
        item
        for raw in (payload.get("sources") or [])[:20]
        if (item := _bounded_source_entry(raw)) is not None
    ]
    citations = [
        item
        for raw in (payload.get("citations") or [])[:20]
        if (item := _bounded_citation_entry(raw)) is not None
    ]

    failed_status = raw_status in {
        "error",
        "permission_denied",
        "needs_query",
        "needs_location",
        "no_results",
    }
    can_execute = payload.get("can_execute")
    explicit_failure = payload.get("success") is False or can_execute is False

    if failed_status or explicit_failure or not sources:
        reason = (
            raw_status
            if failed_status
            else str(payload.get("error_code") or "search_no_usable_sources")
        )[:120]
        return CapabilityStepOutcome(
            correlation_id=correlation_id,
            status="error",
            success=False,
            answer="",
            sources=sources,
            citations=citations,
            degraded=True,
            degradation_reason=reason,
            actual_provider=provider if provider and provider != "none" else None,
        )

    summary = str(payload.get("summary") or "").strip()
    if not summary:
        summary = f"Found {len(sources)} source(s) for '{normalized_config['query']}' via {provider}."

    structured_content: Dict[str, Any] = {
        "query": str(payload.get("query") or normalized_config["query"]),
        "mode": str(payload.get("mode") or normalized_config["mode"]),
        "status": raw_status,
        "provider": provider,
        "source_count": len(sources),
        "degraded": degraded_flag,
        "sources": sources,
    }

    if degraded_flag:
        warnings = (payload.get("diagnostics") or {}).get("warnings") if isinstance(payload.get("diagnostics"), Mapping) else None
        reason = (
            str(warnings[0])[:160]
            if isinstance(warnings, list) and warnings
            else "search_degraded"
        )
        return CapabilityStepOutcome(
            correlation_id=correlation_id,
            status="degraded",
            success=False,
            answer=summary,
            sources=sources,
            citations=citations,
            structured_content=structured_content,
            degraded=True,
            degradation_reason=reason,
            actual_provider=provider if provider and provider != "none" else None,
        )

    return CapabilityStepOutcome(
        correlation_id=correlation_id,
        status="ok",
        success=True,
        answer=summary,
        sources=sources,
        citations=citations,
        structured_content=structured_content,
        degraded=False,
        degradation_reason=None,
        actual_provider=provider if provider and provider != "none" else None,
    )


__all__ = [
    "WORKFLOW_PROVIDER_ID",
    "INTELLIGENT_SEARCH_CAPABILITY_ID",
    "INTELLIGENT_SEARCH_PLUGIN_ID",
    "INTELLIGENT_SEARCH_DISPLAY_NAME",
    "INTELLIGENT_SEARCH_DESCRIPTION",
    "INTELLIGENT_SEARCH_INPUT_SCHEMA",
    "INTELLIGENT_SEARCH_OUTPUT_SCHEMA",
    "INTELLIGENT_SEARCH_VERIFICATION_CONTRACT",
    "WorkflowCapabilityUnavailable",
    "CapabilityEligibility",
    "CapabilityStepOutcome",
    "is_known_workflow_capability",
    "workflow_capability_display_name",
    "workflow_capability_output_contract",
    "normalize_workflow_capability_config",
    "validate_workflow_capability_bindings",
    "evaluate_search_capability_eligibility",
    "discover_native_workflow_capabilities",
    "execute_workflow_capability",
]
