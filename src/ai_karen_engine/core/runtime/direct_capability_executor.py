from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ai_karen_engine.core.cortex.routing_intents import (
    CAPABILITY_ROUTES,
    ATTACHED_DOCUMENT_INTENT,
    parse_attached_document_command,
    parse_plugin_inspection_request,
    parse_recurring_briefing_request,
    parse_research_handoff_question,
    parse_standalone_task_proposal_request,
)
from ai_karen_engine.core.runtime.automation_receipt_contract import (
    validate_automation_proposal,
    validate_automation_receipt,
    STANDALONE_TASK_SAVE_CAPABILITY,
    STANDALONE_TASK_PROPOSE_CAPABILITY,
    build_standalone_task_proposal_binding,
    standalone_task_scope_valid,
    validated_standalone_confirmation,
    validate_standalone_task_save_receipt,
    validate_standalone_task_proposal_presentation,
)
from ai_karen_engine.core.runtime.chat_runtime_contract import ChatExecutionRequest, SearchRetrievalOptions
from ai_karen_engine.core.runtime.plugin_management_contract import (
    validate_plugin_management_preflight,
)
from ai_karen_engine.core.runtime.contracts import (
    ActionExecutionGate,
    AuthorizedExecutionPlan,
    ExecutionBudgetMeter,
)
from ai_karen_engine.core.runtime.execution_decision import ExecutionDecision
from ai_karen_engine.services.plugin_service import (
    ExecutionStatus,
    get_plugin_service,
)
from ai_karen_engine.services.tooling.tool_service import (
    ToolInput,
    get_tool_service,
)


logger = logging.getLogger(__name__)

@dataclass(slots=True)
class DirectCapabilityResult:
    """Runtime-owned result for one governed, single-step capability."""

    handled: bool
    text: str = ""
    success: bool = False
    degraded: bool = False
    source: Optional[str] = None
    source_id: Optional[str] = None
    error: Optional[str] = None
    payload: Dict[str, Any] = field(default_factory=dict)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    citations: List[Dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0
    attempts: List[Dict[str, Any]] = field(default_factory=list)

    def normalized_metadata(self) -> Dict[str, Any]:
        presentation_payload = {
            key: self.payload.get(key)
            for key in (
                "query",
                "mode",
                "status",
                "value",
                "formatted",
                "time",
                "date",
                "timezone",
                "resolved_timezone",
                "label",
                "extractedData",
                "insights",
                "required_capability",
                "capability_snapshot",
                "target",
                "next_action",
                "provider",
                "search_providers",
                "crawl_provider",
                "timer_receipt",
                "automation_receipt",
                "standalone_task_save_receipt",
                "standalone_task_proposal",
                "automation_proposal",
                "planner_receipt",
                "calendar_receipt",
                "calendar_items",
                "calendar_confirmation",
                "calendar_free_slots",
                "calendar_status",
                "missing_fields",
                "plugin_inspection",
                "plugin_action_receipt",
                "plugin_management_preflight",
                "requested_action_executed",
            )
            if self.payload.get(key) is not None
        }
        if (
            self.source_id == "plugin.inspect"
            and self.payload.get("requested_operation") == "manage"
        ):
            # Never persist the entire plugin catalog as a mutation receipt.
            # A bounded validated status may be replayed after durable run
            # attestation; unsupported management verbs remain text-only.
            preflight = validate_plugin_management_preflight(
                self.payload.get("plugin_management_preflight")
            )
            presentation_payload = (
                {
                    "status": "found",
                    "plugin_management_preflight": preflight,
                    "requested_action_executed": False,
                    "next_action": preflight["next_action"],
                }
                if preflight is not None
                and self.payload.get("status") == "found"
                and self.payload.get("requested_action_executed") is False
                else {}
            )
        payload_metadata = self.payload.get("metadata")
        payload_metadata = (
            payload_metadata if isinstance(payload_metadata, dict) else {}
        )
        for key in ("provider", "search_providers", "crawl_provider"):
            if (
                presentation_payload.get(key) is None
                and payload_metadata.get(key) is not None
            ):
                presentation_payload[key] = payload_metadata[key]

        reported_provider = str(
            self.payload.get("provider")
            or payload_metadata.get("provider")
            or ""
        ).strip()
        # Search backends and tool/plugin identifiers are not chat model
        # providers. Never misrepresent web_search as a replacement for Ollama.
        return {
            "actual_provider": None,
            "capability_executor": self.source_id,
            "capability_data_provider": (
                reported_provider
                if reported_provider and reported_provider != "none"
                else None
            ),
            "actual_model": None,
            "runtime_engine": "direct_capability",
            "response_source": self.source or "capability_unavailable",
            "fallback_level": 0,
            "degraded_mode": self.degraded,
            "degradation_reason": self.error,
            "provider_attempts": list(self.attempts),
            "structured_content": presentation_payload,
            "sources": list(self.sources),
            "citations": list(self.citations),
            "execution_spans": [
                {
                    "name": "direct_capability",
                    "duration_ms": self.latency_ms,
                    "source": self.source or "capability_unavailable",
                }
            ],
        }


_AUTOMATION_CITY_TIMEZONES: Dict[str, str] = {
    "detroit": "America/Detroit",
    "new york": "America/New_York",
    "nyc": "America/New_York",
    "chicago": "America/Chicago",
    "los angeles": "America/Los_Angeles",
    "san francisco": "America/Los_Angeles",
    "seattle": "America/Los_Angeles",
    "boston": "America/New_York",
    "miami": "America/New_York",
    "atlanta": "America/New_York",
    "dallas": "America/Chicago",
    "houston": "America/Chicago",
    "denver": "America/Denver",
    "phoenix": "America/Phoenix",
    "toronto": "America/Toronto",
    "london": "Europe/London",
    "nairobi": "Africa/Nairobi",
    "tokyo": "Asia/Tokyo",
}


def compute_automation_proposal_digest(fields: Mapping[str, Any]) -> str:
    """Compute a tamper-evident SHA-256 digest over bound proposal parameters."""
    canonical = json.dumps(
        {
            "proposal_id": str(fields.get("proposal_id") or ""),
            "owner_user_id": str(fields.get("owner_user_id") or ""),
            "owner_tenant_id": str(fields.get("owner_tenant_id") or ""),
            "owner_conversation_id": str(fields.get("owner_conversation_id") or ""),
            "purpose": str(fields.get("purpose") or ""),
            "primary_agent": str(fields.get("primary_agent") or ""),
            "hour_local": int(fields.get("hour_local") or 0),
            "minute_local": int(fields.get("minute_local") or 0),
            "timezone_id": str(fields.get("timezone_id") or ""),
            "canonical_command": str(fields.get("canonical_command") or ""),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_canonical_automation_command(
    *,
    purpose: str,
    hour_local: int,
    minute_local: int,
    timezone_id: str,
    primary_agent: str,
) -> str:
    """Format one unambiguous canonical daily scheduling command."""
    return (
        f"Create a daily task to {purpose} "
        f"at {hour_local:02d}:{minute_local:02d} in {timezone_id} "
        f"using agent {primary_agent}"
    )


def _valid_iana_timezone(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > 120:
        return None
    if candidate != "UTC" and "/" not in candidate:
        return None
    try:
        return ZoneInfo(candidate).key
    except ZoneInfoNotFoundError:
        return None


def _select_proposed_agent(purpose: str, eligible_agents: List[str]) -> Optional[str]:
    if not eligible_agents:
        return None
    if re.search(
        r"\b(?:news|research|curat|briefing|update|search|report|headline)\b",
        purpose,
        re.IGNORECASE,
    ):
        for candidate in ("researcher", "research"):
            if candidate in eligible_agents:
                return candidate
    return eligible_agents[0]


def _propose_iana_timezone(
    detail: str,
    purpose: str,
    request: ChatExecutionRequest,
) -> Optional[str]:
    for match in re.finditer(
        r"\b(UTC|[A-Za-z_][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+)\b",
        f"{detail} {purpose}",
    ):
        valid = _valid_iana_timezone(match.group(1))
        if valid:
            return valid
    lowered = f" {purpose.casefold()} "
    for city, zone_id in _AUTOMATION_CITY_TIMEZONES.items():
        if re.search(rf"\b{re.escape(city)}\b", lowered):
            valid = _valid_iana_timezone(zone_id)
            if valid:
                return valid
    user = getattr(getattr(request, "context", None), "authenticated_user", None)
    prefs = getattr(user, "preferences", None)
    if isinstance(prefs, Mapping):
        for key in ("timezone", "timezone_id"):
            valid = _valid_iana_timezone(prefs.get(key))
            if valid:
                return valid
    return None


class DirectCapabilityExecutor:
    """Execute simple live capabilities without forcing a LangGraph workflow.

    CORTEX decides the capability. RuntimePolicy authorizes the concrete plugin
    and tool candidates in the AuthorizedExecutionPlan. This executor only
    executes that already-authorized single-step plan.
    """

    def __init__(self) -> None:
        # Bound exclusively by the existing application lifecycle, not from
        # a request, user input, plugin manifest or model response.
        self._channel_host: object | None = None

    def bind_channel_host(self, host: object | None) -> None:
        """Bind or revoke the canonical host without adding a channel runner."""
        if host is not None:
            from ai_karen_engine.services.channels.host import ChannelHostServices

            if not isinstance(host, ChannelHostServices):
                raise TypeError("Canonical ChannelHostServices required")
        self._channel_host = host

    @staticmethod
    def _timer_unavailable(reason: str, message: str) -> DirectCapabilityResult:
        return DirectCapabilityResult(
            handled=True, text=message, success=False, degraded=True,
            source="capability_unavailable", source_id="timer.schedule",
            error=reason,
            payload={
                "status": "unavailable",
                "required_capability": "timer.schedule",
                "scheduler_verified": False,
                "timer_created": False,
                "reminder_delivered": False,
            },
            attempts=[{
                "type": "capability", "id": "timer.schedule",
                "status": "unavailable", "error": reason,
            }],
        )

    @staticmethod
    async def _discover_eligible_agents(limit: int = 5) -> List[str]:
        """Return verified eligible registered agent IDs from the canonical registry."""
        try:
            from ai_karen_engine.agents import get_agent_integration_service

            service = get_agent_integration_service()
            agents = await asyncio.wait_for(
                service.get_available_agents(),
                timeout=1.0,
            )
        except Exception:
            return []
        eligible: List[str] = []
        seen: set[str] = set()
        for agent in agents or []:
            agent_id = str(getattr(agent, "agent_id", "") or "").strip()
            if (
                agent_id
                and agent_id not in seen
                and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", agent_id)
            ):
                seen.add(agent_id)
                eligible.append(agent_id)
                if len(eligible) >= limit:
                    break
        return eligible

    @staticmethod
    def _automation_unavailable(
        reason: str,
        message: str,
        *,
        status: str = "unavailable",
        missing_fields: Optional[List[str]] = None,
        eligible_agents: Optional[List[str]] = None,
    ) -> DirectCapabilityResult:
        return DirectCapabilityResult(
            handled=True,
            text=message,
            success=False,
            degraded=True,
            source="capability_unavailable",
            source_id="automation.create",
            error=reason,
            payload={
                "status": status,
                "required_capability": "automation.create",
                "automation_created": False,
                "missing_fields": list(missing_fields or []),
                **(
                    {"eligible_agents": list(eligible_agents)}
                    if eligible_agents
                    else {}
                ),
                # The existing ChatRuntime clarification mechanism requires
                # one typed slot. Every missing task detail remains explicit
                # within that slot; no model or UI may infer absent values.
                **(
                    {"missing_requirement": "automation.details"}
                    if status == "needs_input"
                    else {}
                ),
            },
            attempts=[{
                "type": "capability",
                "id": "automation.create",
                "status": status,
                "error": reason,
            }],
        )

    @staticmethod
    def _inspect_web_search_availability() -> Dict[str, Any]:
        """Inspect whether live web search can run under current local-only and provider config."""
        try:
            from ai_karen_engine.config.config_manager import get_config_value
            from ai_karen_engine.config.runtime import local_only_mode_enabled
            from ai_karen_engine.services.search.web_search_provider_registry import (
                WebSearchProviderRegistry,
            )

            if local_only_mode_enabled():
                return {
                    "status": "unavailable_local_only",
                    "available": False,
                    "enabled_providers": [],
                    "execution_verified": False,
                }
            runtime_search = get_config_value("search", {})
            settings = (
                {"search": dict(runtime_search)}
                if isinstance(runtime_search, Mapping)
                else {}
            )
            enabled_providers = WebSearchProviderRegistry(
                settings=settings,
            ).sorted_enabled()
            if enabled_providers:
                return {
                    "status": "configured",
                    "available": True,
                    "enabled_providers": list(enabled_providers),
                    "execution_verified": False,
                }
            return {
                "status": "unconfigured",
                "available": False,
                "enabled_providers": [],
                "execution_verified": False,
            }
        except Exception:
            return {
                "status": "unverified",
                "available": False,
                "enabled_providers": [],
                "execution_verified": False,
            }

    async def _execute_standalone_task_proposal(
        self, request: ChatExecutionRequest, decision: ExecutionDecision,
        plan: AuthorizedExecutionPlan, meter: ExecutionBudgetMeter,
    ) -> DirectCapabilityResult:
        """Stage an inert server proposal; only a later attested turn may save."""
        capability = STANDALONE_TASK_PROPOSE_CAPABILITY
        started = time.perf_counter()

        def unavailable(reason: str, text: str, status: str = "unavailable") -> DirectCapabilityResult:
            return DirectCapabilityResult(
                handled=True, success=False, degraded=True, source="capability_unavailable",
                source_id=capability, error=reason, text=text,
                payload={"status": status, "required_capability": capability},
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        context = request.context
        if (
            not standalone_task_scope_valid(request)
            or decision.intent != capability or decision.is_graph_required
            or decision.requires_human_gate or decision.memory_recall_required
            or decision.memory_write_allowed or decision.reasoning_modes
            or not (decision.policy_constraints or {}).get("direct_capability")
            or not isinstance(plan, AuthorizedExecutionPlan)
            or context.original_runtime_model_plan(meter) is not plan
            or set(plan.allowed_capabilities) != {capability}
            or plan.resource_scope or plan.allowed_tools or plan.allowed_plugins or plan.allowed_agents
            or plan.budget.max_model_calls != 0 or plan.budget.max_tool_calls != 1
            or not await ActionExecutionGate.authorize(plan, capability)
        ):
            return unavailable("standalone_proposal_authority_denied", "Task authoring is not authorized. No task was saved.")
        raw = request.messages[-1].get("content") if request.messages and request.messages[-1].get("role") == "user" else None
        fields = parse_standalone_task_proposal_request(raw)
        if fields is None:
            return unavailable(
                "standalone_proposal_details_required",
                "Specify a save-only task and its exact agent. For example: "
                "Create a standalone task to inspect registered tools using agent researcher. "
                "Optional: append ; acceptance criteria: followed by the desired result. "
                "No task was saved or scheduled.", "needs_input",
            )
        try:
            from ai_karen_engine.core.runtime.conversation_runtime_gateway import get_conversation_runtime_gateway
            from ai_karen_engine.persistence.repositories.chat_run_repository import SqlChatRunRepository
            from ai_karen_engine.agent_medusa.registry import get_medusa_registry

            principal = context.require_authenticated_user()
            await context.revalidate_runtime_task_creation_session()
            registry = get_medusa_registry()
            await registry.initialize()
            health = await registry.get_agent_health(fields["primary_agent"])
            if health.get("healthy") is not True or health.get("lifecycle_state") != "active":
                return unavailable("standalone_proposal_agent_unavailable", "The selected agent is unavailable or unverified. No task was saved.")
            if not await meter.consume_tool_call():
                return unavailable("standalone_proposal_budget", "Task authoring budget expired. No task was saved.")
            if not await SqlChatRunRepository().renew(request.runtime_run_lease):
                return unavailable("standalone_proposal_lease_lost", "Task authoring is unavailable. No task was saved.")
            snapshot = request.persona_snapshot
            gateway = get_conversation_runtime_gateway()
            conversation_id = await gateway.ensure_conversation(
                context, first_user_message=raw,
                persona_scope_id=snapshot.persona_id if snapshot.memory_filter_required else None,
            )
            await gateway.require_owned_conversation(context)
            if (
                not standalone_task_scope_valid(request)
                or context.original_runtime_model_plan(meter) is not plan
                or context.require_authenticated_user() is not principal
                or conversation_id != context.require_conversation_id()
                or not await meter.check_duration()
            ):
                return unavailable("standalone_proposal_authority_changed", "Task authoring is unavailable. No task was saved.")
            binding = build_standalone_task_proposal_binding(
                owner_user_id=str(principal.user_id), owner_tenant_id=str(principal.tenant_id),
                owner_conversation_id=conversation_id, original_request=raw,
                now=datetime.now(timezone.utc), **fields,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("standalone_proposal_failed", extra={"error_type": type(exc).__name__})
            return unavailable("standalone_proposal_unverified", "Task proposal could not be verified. No task was saved.")
        display = validate_standalone_task_proposal_presentation({
            **{key: binding[key] for key in ("purpose", "primary_agent", "acceptance_criteria", "expires_at")},
            "status": "awaiting_confirmation", "persisted": False,
        })
        if display is None:
            return unavailable("standalone_proposal_unverified", "Task proposal could not be verified. No task was saved.")
        criteria = binding["acceptance_criteria"] or "Not specified"
        return DirectCapabilityResult(
            handled=True, success=True, source="standalone_task_proposal",
            source_id=capability,
            text=(f"Proposed standalone task: {binding['purpose']}\n"
                  f"Agent: {binding['primary_agent']}\nAcceptance criteria: {criteria}\n"
                  "Save this definition? Reply Confirm or Save it. "
                  "Nothing has been saved, scheduled or run."),
            payload={"status": "awaiting_confirmation", "required_capability": capability,
                     "missing_requirement": "standalone_task.confirm", "proposal_binding": binding,
                     "standalone_task_proposal": display},
            attempts=[{"type": "capability", "id": capability, "status": "success"}],
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

    async def _execute_standalone_task_save(
        self, request: ChatExecutionRequest, decision: ExecutionDecision,
        plan: AuthorizedExecutionPlan, meter: ExecutionBudgetMeter,
    ) -> DirectCapabilityResult:
        """Save only the exact confirmed definition; no scheduling or execution."""
        capability = STANDALONE_TASK_SAVE_CAPABILITY
        started = time.perf_counter()

        def unavailable(reason: str, *, uncertain: bool = False) -> DirectCapabilityResult:
            return DirectCapabilityResult(
                handled=True, success=False, degraded=True, source="capability_unavailable",
                source_id=capability, error=reason,
                text=("The task save could not be verified. Check Task Definitions before retrying."
                      if uncertain else "The task save was not authorized or available. No save was attempted."),
                payload={"status": "unverified" if uncertain else "unavailable",
                         "required_capability": capability},
                attempts=[{"type": "capability", "id": capability, "status": "unavailable",
                           "error": reason}],
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        context = request.context
        binding = validated_standalone_confirmation(request)
        if (
            binding is None or decision.intent != capability or decision.is_graph_required
            or decision.requires_human_gate or decision.memory_recall_required
            or decision.memory_write_allowed or decision.reasoning_modes
            or not (decision.policy_constraints or {}).get("direct_capability")
            or not isinstance(plan, AuthorizedExecutionPlan)
            or context.original_runtime_model_plan(meter) is not plan
            or set(plan.allowed_capabilities) != {capability}
            or plan.resource_scope != {"standalone_task_proposal_digest": binding["proposal_digest"]}
            or plan.allowed_tools or plan.allowed_plugins or plan.allowed_agents
            or plan.budget.max_model_calls != 0 or plan.budget.max_tool_calls != 1
            or not await ActionExecutionGate.authorize(plan, capability)
        ):
            return unavailable("standalone_task_authority_denied")

        try:
            from ai_karen_engine.core.runtime.conversation_runtime_gateway import (
                get_conversation_runtime_gateway, verify_owned_standalone_proposal_turn,
            )
            from ai_karen_engine.persistence.repositories.chat_run_repository import SqlChatRunRepository
            from ai_karen_engine.agent_medusa.registry import get_medusa_registry
            from ai_karen_engine.services.automation.definitions import get_automation_definition_service

            principal = context.require_authenticated_user()
            snapshot = request.persona_snapshot
            if not await verify_owned_standalone_proposal_turn(
                context, gateway=get_conversation_runtime_gateway(),
                user_turn=request.messages[-3], assistant_turn=request.messages[-2],
                persona_scope_id=snapshot.persona_id if snapshot.memory_filter_required else None,
            ):
                return unavailable("standalone_task_attestation_denied")
            # Use the canonical registry for exact target readiness, never the
            # bounded compatibility discovery list. No agent is run here.
            registry = get_medusa_registry()
            await registry.initialize()
            health = await registry.get_agent_health(binding["primary_agent"])
            if health.get("healthy") is not True or health.get("lifecycle_state") != "active":
                return unavailable("standalone_task_agent_unavailable")
            await context.revalidate_runtime_task_creation_session()
            if not await meter.consume_tool_call():
                return unavailable("standalone_task_budget_exhausted")
            if not await SqlChatRunRepository().renew(request.runtime_run_lease):
                return unavailable("standalone_task_lease_lost")
            if not await meter.check_duration():
                return unavailable("standalone_task_budget_exhausted")
            if (
                validated_standalone_confirmation(request) != binding
                or context.original_runtime_model_plan(meter) is not plan
                or context.require_authenticated_user() is not principal
            ):
                return unavailable("standalone_task_authority_changed")
            service = get_automation_definition_service()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("standalone_task_admission_failed", extra={"error_type": type(exc).__name__})
            return unavailable("standalone_task_admission_failed")

        async def authorize_write(db_session: Any) -> None:
            # This closure is internal to the exact issued runtime plan. It
            # cannot be supplied by an HTTP payload or a model response.
            from ai_karen_engine.services.database.repositories.postgres_conversation_repository import (
                PostgresConversationRepository,
            )
            await context.revalidate_runtime_task_creation_session(db_session=db_session)
            if not await SqlChatRunRepository().lock_active_lease(
                request.runtime_run_lease, db_session=db_session,
            ):
                raise PermissionError("standalone_task_write_lease_lost")
            if not await PostgresConversationRepository.lock_verified_latest_standalone_proposal(
                db_session, tenant_id=str(context.tenant_id), user_id=str(context.user_id),
                conversation_id=binding["owner_conversation_id"],
                user_turn=request.messages[-3], assistant_turn=request.messages[-2],
                persona_scope_id=snapshot.persona_id if snapshot.memory_filter_required else None,
            ):
                raise PermissionError("standalone_task_write_proposal_changed")
            if (
                validated_standalone_confirmation(request) != binding
                or context.original_runtime_model_plan(meter) is not plan
                or context.require_authenticated_user() is not principal
                or not await meter.check_duration()
            ):
                raise PermissionError("standalone_task_write_authority_changed")

        try:
            saved = await service.create_chat_task_definition(
                user=principal, purpose=binding["purpose"], primary_agent=binding["primary_agent"],
                conversation_id=binding["owner_conversation_id"],
                commitment_id=binding["commitment_id"], acceptance_criteria=binding["acceptance_criteria"],
                authorize_write=authorize_write,
            )
            receipt = validate_standalone_task_save_receipt(saved.get("save_receipt"))
            task = saved.get("task")
            if (
                receipt is None or not isinstance(task, dict)
                or receipt["task_id"] != task.get("id")
                or receipt["agent"] != binding["primary_agent"]
                or receipt["task_name"] != binding["purpose"][:120]
                or task.get("created_by") != binding["owner_user_id"]
                or task.get("tenant_id") != binding["owner_tenant_id"]
                or receipt["replayed"] is not saved.get("replayed")
            ):
                return unavailable("standalone_task_receipt_unverified", uncertain=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("standalone_task_save_failed", extra={"error_type": type(exc).__name__})
            return unavailable("standalone_task_save_unverified", uncertain=True)

        return DirectCapabilityResult(
            handled=True, success=True, source="standalone_task_save",
            source_id=capability,
            text=f"Task saved: {receipt['task_name']}. Task ID: {receipt['task_id']}. This save did not schedule or run the task.",
            payload={"status": "saved", "required_capability": capability,
                     "standalone_task_save_receipt": receipt},
            attempts=[{"type": "capability", "id": capability, "status": "success"}],
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

    async def _execute_automation_create(
        self,
        request: ChatExecutionRequest,
        plan: AuthorizedExecutionPlan,
        meter: ExecutionBudgetMeter,
        decision: ExecutionDecision,
        resolved_context: Optional[Dict[str, Any]] = None,
    ) -> DirectCapabilityResult:
        """Create an authorized daily IANA-local schedule, not a UTC-offset guess.

        The user supplies a wall-clock time and an explicit IANA timezone.
        Neither the stored preference nor the selected agent implies location.
        Only an owner-scoped committed database receipt confirms scheduling.
        """
        unavailable = self._automation_unavailable
        if "automation.create" not in set(plan.allowed_capabilities):
            return unavailable(
                "automation_not_authorized",
                "Creating recurring tasks is not authorized for this account. "
                "No task was scheduled.",
            )
        if isinstance(plan, AuthorizedExecutionPlan):
            if (
                not plan.matches_execution_scope(
                    user_id=request.context.user_id,
                    tenant_id=request.context.tenant_id,
                    session_id=request.context.session_id,
                )
                or not await ActionExecutionGate.authorize(plan, "automation.create")
            ):
                return unavailable(
                    "automation_not_authorized",
                    "Creating recurring tasks is not authorized for this account. "
                    "No task was scheduled.",
                )
        try:
            principal = request.context.require_authenticated_user()
            conversation_id = request.context.require_conversation_id()
        except (ValueError, PermissionError):
            return unavailable(
                "automation_principal_unverified",
                "Task ownership or conversation identity could not be verified. "
                "No task was scheduled.",
            )
        if not await meter.consume_tool_call():
            return unavailable(
                "automation_budget_exhausted",
                "Scheduling execution budget is exhausted. No task was scheduled.",
            )

        original = " ".join(self._latest_user_text(request).strip().split())
        bare_creation = re.fullmatch(
            r"(?:please\s+)?(?:(?:i\s+(?:want|need)\s+to|i(?:'d|\s+would)\s+like\s+to|"
            r"let'?s|let\s+us|(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
            r"(?:create|add|schedule|set\s+up)\s+"
            r"(?:(?:a|an|me\s+a)\s+)?(?:(?:new|daily|recurring|scheduled)\s+)?"
            r"(?:tasks?|automations?|cron\s+jobs?)[?!.]*",
            original,
            flags=re.IGNORECASE,
        )
        if bare_creation is not None:
            eligible_agents = await self._discover_eligible_agents()
            agent_hint = (
                f" Available registered agents: {', '.join(eligible_agents)}."
                if eligible_agents
                else ""
            )
            return unavailable(
                "automation_task_purpose_missing",
                "I can help create a task. What should the task do? "
                "Reply with the task objective (for example, 'Daily Detroit news curation'), "
                "and optionally a daily time, IANA timezone (such as '07:00 in America/Detroit'), "
                f"and registered agent.{agent_hint} No task was scheduled.",
                status="needs_input",
                missing_fields=[
                    "task_purpose",
                    "local_time",
                    "timezone_id",
                    "registered_agent",
                ],
                eligible_agents=eligible_agents,
            )

        prefix = re.match(
            r"^(?:(?:please\s+)?(?:create|schedule|set\s+up|add)\s+"
            r"(?:me\s+)?|i\s+(?:need|want)\s+|"
            r"i(?:'d|\s+would)\s+like\s+)"
            r"(?:a\s+)?(?P<frequency>daily|recurring|new|scheduled)?\s*"
            r"task\s+(?:to|for)\s+",
            original,
            re.IGNORECASE,
        )
        is_natural_or_plural_style = False
        prefix_frequency = ""
        briefing_request = getattr(decision, "recurring_briefing", None)
        if briefing_request is None:
            # Intelligence-backed routing can select automation.create without
            # carrying the canonical selector (observed live for an expression
            # the deterministic parser accepts). Recover it from the same
            # bounded parser; proposal-only semantics are unchanged — this
            # cannot authorize or schedule anything by itself.
            briefing_request = parse_recurring_briefing_request(original)
        if briefing_request is not None:
            is_natural_or_plural_style = True
            prefix_frequency = briefing_request.frequency
            detail = briefing_request.purpose
        elif prefix is not None:
            prefix_frequency = (prefix.group("frequency") or "").casefold()
            detail = original[prefix.end():].strip().rstrip("?.!")
        else:
            plural_prefix = re.match(
                r"^(?:(?:i\s+(?:want|need)(?:\s+to)?|i(?:'d|\s+would)\s+like(?:\s+to)?|"
                r"let'?s|let\s+us|(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
                r"(?:please\s+)?(?:create|schedule|set\s+up|add)\s+"
                r"(?:(?:a|an|me\s+a)\s+)?(?P<frequency>daily|recurring|new|scheduled)?\s*"
                r"(?:tasks|automations?|cron\s+jobs?|jobs?)\s+(?:to|for)\s+",
                original,
                re.IGNORECASE,
            )
            direct_daily_prefix = re.match(
                r"^(?:(?:i\s+(?:want|need)\s+to|i(?:'d|\s+would)\s+like\s+to|"
                r"let'?s|let\s+us|(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
                r"(?:please\s+)?(?:schedule|set\s+up|create|automate|add)\s+"
                r"(?:(?:a|an|me\s+a)\s+)?(?P<frequency>daily|recurring)\s+",
                original,
                re.IGNORECASE,
            )
            if plural_prefix is not None:
                is_natural_or_plural_style = True
                prefix_frequency = (plural_prefix.group("frequency") or "").casefold()
                detail = original[plural_prefix.end():].strip().rstrip("?.!")
            elif direct_daily_prefix is not None:
                is_natural_or_plural_style = True
                prefix_frequency = (direct_daily_prefix.group("frequency") or "").casefold()
                remainder = original[direct_daily_prefix.end():].strip().rstrip("?.!")
                detail = f"Daily {remainder}" if remainder and not remainder.casefold().startswith("daily ") else remainder
            else:
                return unavailable(
                    "automation_command_ambiguous",
                    "Please specify a daily task to create. No task was scheduled.",
                    status="needs_input",
                    missing_fields=["task_purpose"],
                )

        # Explicit agent and local time are independent fields, not an
        # ordering contract. A user may supply "using agent research" before
        # "at 07:00 in America/Detroit" or after it, including typed follow-ups.
        # Extract at most one of each, preserving the user's actual task body.
        agent_matches = list(re.finditer(
            r"\s+(?:using|with)\s+(?:the\s+)?agent\s+"
            r"([A-Za-z0-9_.-]{1,96})(?=$|\s)",
            detail,
            flags=re.IGNORECASE,
        ))
        if len(agent_matches) > 1:
            return unavailable(
                "automation_agent_ambiguous",
                "Specify exactly one registered agent ID. No task was scheduled.",
                status="unavailable",
            )
        agent_match = agent_matches[0] if agent_matches else None
        agent = agent_match.group(1) if agent_match else ""
        if agent_match:
            detail = (
                detail[:agent_match.start()] + detail[agent_match.end():]
            ).strip()
        time_matches = list(re.finditer(
            r"\s+at\s+(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?"
            r"(?:\s*(?P<meridiem>am|pm))?\s+(?:in\s+)?"
            r"(?P<zone>UTC|[A-Za-z_][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+)"
            r"(?=$|\s)",
            detail,
            flags=re.IGNORECASE,
        ))
        if len(time_matches) > 1:
            return unavailable(
                "automation_time_ambiguous",
                "Specify exactly one local time and IANA timezone. "
                "No task was scheduled.",
                status="unavailable",
            )
        time_match = time_matches[0] if time_matches else None
        hour: Optional[int] = None
        minute: Optional[int] = None
        timezone_id = ""
        if time_match:
            meridiem = (time_match.group("meridiem") or "").casefold()
            if time_match.group("minute") is not None or meridiem:
                parsed_hour = int(time_match.group("hour"))
                parsed_minute = int(time_match.group("minute") or 0)
                if meridiem:
                    if 1 <= parsed_hour <= 12:
                        if meridiem == "am":
                            parsed_hour = 0 if parsed_hour == 12 else parsed_hour
                        else:
                            parsed_hour = 12 if parsed_hour == 12 else parsed_hour + 12
                        hour = parsed_hour
                        minute = parsed_minute
                else:
                    hour = parsed_hour
                    minute = parsed_minute
                timezone_id = time_match.group("zone")
                detail = (
                    detail[:time_match.start()] + detail[time_match.end():]
                ).strip()
        # Frequency may occur before or after the supplied independent fields.
        if is_natural_or_plural_style:
            detail = re.sub(
                r"\s+(?:tasks?|automations?|jobs?)$",
                "",
                detail,
                flags=re.IGNORECASE,
            ).strip()
        daily_match = re.search(
            r"\s+(?:every\s*(?:day|morning)|daily)$", detail,
            flags=re.IGNORECASE,
        )
        if daily_match:
            detail = (
                detail[:daily_match.start()] + detail[daily_match.end():]
            ).strip()
        daily_explicit = bool(
            daily_match
            or prefix_frequency == "daily"
            or (is_natural_or_plural_style and re.search(r"\b(?:daily|recurring|every\s*day)\b", detail, re.IGNORECASE))
        )
        purpose = " ".join(detail.split())
        web_search_info = self._inspect_web_search_availability()
        missing = []
        if not purpose or not daily_explicit:
            missing.append("daily_task_purpose")
        if hour is None or minute is None or not 0 <= hour <= 23 or not 0 <= minute <= 59:
            missing.append("local_time")
        if not timezone_id:
            missing.append("timezone_id")
        if not agent:
            missing.append("registered_agent")
        if missing or briefing_request is not None:
            eligible_agents: List[str] = []
            if "registered_agent" in missing:
                eligible_agents = await self._discover_eligible_agents(limit=10)
            from_task_purpose = bool(
                isinstance(getattr(request, "metadata", None), Mapping)
                and request.metadata.get("clarification_from_task_purpose") is True
            )
            # Continuing a server-bound offered proposal ("Do this for me
            # please" on a runtime.inspect morning-briefing suggestion) has
            # already established the purpose in this conversation. Preserve
            # it: stage the governed confirmation proposal below instead of
            # re-asking for purpose/time/timezone/agent ID. The metadata flag
            # is set server-side only after owner/tenant/conversation/expiry
            # validation in ChatRuntime._resolve_typed_pending_clarification;
            # staging is inert and persistence still requires the later
            # bound-confirmation turn plus RuntimePolicy authorization.
            from_action_proposal = bool(
                isinstance(getattr(request, "metadata", None), Mapping)
                and request.metadata.get("clarification_resolved") is True
                and request.metadata.get("clarification_slot")
                == "action_proposal.automation.create"
            )
            can_stage_proposal = (
                bool(purpose)
                and daily_explicit
                and (from_task_purpose or from_action_proposal or is_natural_or_plural_style)
                and bool(conversation_id)
            )
            if can_stage_proposal:
                discovered_agents = eligible_agents or await self._discover_eligible_agents(limit=10)
                proposed_agent = agent or _select_proposed_agent(purpose, discovered_agents) or ""
                proposed_timezone = timezone_id or _propose_iana_timezone(detail, purpose, request) or ""
                if not proposed_timezone and briefing_request is not None:
                    # The utterance carries no zone; use only the canonical
                    # resolution ChatRuntime already computed (request
                    # metadata or the owner's consented profile preference).
                    proposed_timezone = (
                        _valid_iana_timezone(
                            resolved_context.get("timezone")
                            if isinstance(resolved_context, Mapping) else None
                        )
                        or ""
                    )
                if briefing_request is not None:
                    if agent and agent not in discovered_agents:
                        return unavailable(
                            "automation_agent_unverified",
                            "That agent is not in the verified eligible agent list. "
                            "Choose a registered eligible agent. No task was scheduled.",
                            status="needs_input",
                        )
                    if proposed_timezone:
                        try:
                            ZoneInfo(proposed_timezone)
                        except (ZoneInfoNotFoundError, ValueError):
                            return unavailable(
                                "automation_timezone_invalid",
                                "Specify a valid IANA timezone. No task was scheduled.",
                                status="needs_input",
                            )
                proposed_hour = hour if (hour is not None and 0 <= hour <= 23) else 7
                proposed_minute = minute if (minute is not None and 0 <= minute <= 59) else 0
                if proposed_agent and proposed_timezone:
                    proposal_id = f"prop_{uuid.uuid5(uuid.NAMESPACE_URL, f'{principal.tenant_id}:{principal.user_id}:{conversation_id}:{purpose}:{proposed_hour}:{proposed_minute}:{proposed_timezone}:{proposed_agent}').hex[:16]}"
                    canonical_command = build_canonical_automation_command(
                        purpose=purpose,
                        hour_local=proposed_hour,
                        minute_local=proposed_minute,
                        timezone_id=proposed_timezone,
                        primary_agent=proposed_agent,
                    )
                    expires_at = (
                        datetime.now(timezone.utc) + timedelta(minutes=30)
                    ).isoformat()
                    proposal_fields = {
                        "proposal_id": proposal_id,
                        "owner_user_id": str(principal.user_id),
                        "owner_tenant_id": str(principal.tenant_id),
                        "owner_conversation_id": str(conversation_id),
                        "purpose": purpose,
                        "primary_agent": proposed_agent,
                        "hour_local": proposed_hour,
                        "minute_local": proposed_minute,
                        "timezone_id": proposed_timezone,
                        "canonical_command": canonical_command,
                    }
                    proposal_digest = compute_automation_proposal_digest(proposal_fields)
                    from ai_karen_engine.core.cortex.routing_intents import (
                        purpose_requires_live_search,
                    )

                    web_search_required = purpose_requires_live_search(purpose)
                    required_capabilities = [
                        "automation.create",
                        f"agent:{proposed_agent}",
                        *(["web.search"] if web_search_required else []),
                    ]
                    proposal_card = validate_automation_proposal({
                        "proposal_id": proposal_id,
                        "title": purpose[:160],
                        "objective": purpose[:500],
                        "schedule_label": f"Daily at {proposed_hour:02d}:{proposed_minute:02d} ({proposed_timezone})",
                        "schedule": f"{proposed_minute} {proposed_hour} * * *",
                        "timezone_id": proposed_timezone,
                        "local_time": f"{proposed_hour:02d}:{proposed_minute:02d}:00",
                        "agent": proposed_agent,
                        "required_capabilities": required_capabilities,
                        "web_search_required": web_search_required,
                        "web_search_available": bool(web_search_info["available"]),
                        "status": "awaiting_confirmation",
                        "confirmed": False,
                        "persisted": False,
                    })
                    if proposal_card is not None:
                        web_note = (
                            "- Live Web Search: **Unavailable** in strict local-only mode "
                            "(scheduled runs will record truthful unavailability rather than inventing results)."
                            if web_search_required and not web_search_info["available"]
                            else (
                                "- Live Web Search: **Configured** (live execution checked at runtime)."
                                if web_search_required
                                else "- Live Web Search: Not required."
                            )
                        )
                        proposal_text = (
                            f"Prepared governed recurring task proposal (**Awaiting confirmation** — not yet saved or scheduled):\n\n"
                            f"- **Objective:** {purpose}\n"
                            f"- **Proposed schedule:** Daily at `{proposed_hour:02d}:{proposed_minute:02d}` `{proposed_timezone}` (cron `{proposed_minute} {proposed_hour} * * *`; timezone is a scheduling preference, not a physical location)\n"
                            f"- **Verified registered agent:** `{proposed_agent}`\n"
                            f"- **Required capabilities:** `{', '.join(required_capabilities)}`\n"
                            f"{web_note}\n\n"
                            "Persistence and scheduling are not yet confirmed. "
                            "Reply **'Proceed'** to save and schedule this task, or reply with a different time, timezone, or agent."
                        )
                        return DirectCapabilityResult(
                            handled=True,
                            success=True,
                            degraded=False,
                            text=proposal_text,
                            source="automation_proposal",
                            source_id="automation.create",
                            payload={
                                "status": "awaiting_confirmation",
                                "required_capability": "automation.create",
                                "automation_created": False,
                                "missing_requirement": "automation.confirm",
                                "automation_proposal": proposal_card,
                                "proposal_binding": {
                                    **proposal_fields,
                                    "proposal_digest": proposal_digest,
                                    "expires_at": expires_at,
                                    "authorization_granted": False,
                                },
                            },
                            attempts=[{
                                "type": "capability",
                                "id": "automation.create",
                                "status": "awaiting_confirmation",
                                "source": "automation_proposal",
                            }],
                        )

            if missing == ["registered_agent"] and eligible_agents:
                prompt_text = (
                    "To finish scheduling this task, specify a registered agent "
                    f"ID (for example '{eligible_agents[0]}' or 'using agent "
                    f"{eligible_agents[0]}'). Available registered agents: "
                    f"{', '.join(eligible_agents)}. No task was scheduled."
                )
            elif from_action_proposal and eligible_agents:
                # The offered proposal already established the purpose and an
                # eligible agent can be recommended automatically; only the
                # genuinely missing schedule detail remains to confirm.
                prompt_text = (
                    "I kept the proposed task purpose from this conversation "
                    "and can recommend a verified eligible agent automatically "
                    "— no agent ID needed. To finish, reply with a daily "
                    "wall-clock time and an IANA timezone (for example '07:00 "
                    "in America/Detroit'); the timezone is a scheduling "
                    "preference, not evidence of physical location. "
                    "No task was scheduled."
                )
            else:
                agent_hint = (
                    f" Available registered agents: {', '.join(eligible_agents)}."
                    if eligible_agents
                    else ""
                )
                requested: List[str] = []
                if "daily_task_purpose" in missing:
                    requested.append("its purpose")
                if "local_time" in missing:
                    requested.append("a daily wall-clock time")
                if "timezone_id" in missing:
                    requested.append(
                        "an IANA timezone (for example '07:00 in America/Detroit')"
                    )
                if "registered_agent" in missing:
                    requested.append("a registered agent ID using 'using agent <id>'")
                if not requested:
                    requested.append("the remaining schedule detail")
                prompt_text = (
                    "To schedule this task, specify "
                    + ", ".join(requested)
                    + ". The timezone is a scheduling preference, not evidence "
                    "of physical location."
                    + agent_hint
                    + " No task was scheduled."
                )
            return unavailable(
                "automation_requirements_missing",
                prompt_text,
                status="needs_input",
                missing_fields=missing,
                eligible_agents=eligible_agents,
            )

        started = time.perf_counter()
        correlation_id = str(request.context.correlation_id or "")
        try:
            from ai_karen_engine.services.automation.definitions import (
                AutomationDefinitionError,
                AutomationNotFoundError,
                get_automation_definition_service,
            )

            receipt = await get_automation_definition_service().create_chat_recurring_task(
                user=principal,
                purpose=purpose,
                primary_agent=agent,
                hour_local=hour,
                minute_local=minute,
                timezone_id=timezone_id,
                conversation_id=conversation_id,
            )
            task = receipt["task"]
            cron = receipt["cron"]
            if (
                task["id"] != cron["targetId"]
                or task["created_by"] != str(principal.user_id)
                or task["tenant_id"] != str(principal.tenant_id)
                or cron["created_by"] != str(principal.user_id)
                or cron["tenant_id"] != str(principal.tenant_id)
                or cron["schedule"] != f"{minute} {hour} * * *"
                or cron["timezone_id"] != timezone_id
                or cron["local_time"] != f"{hour:02d}:{minute:02d}:00"
                or cron.get("enabled") is not True
                or not cron.get("timestamp_utc")
                or not cron.get("local_datetime")
            ):
                raise ValueError("Scheduled task receipt ownership mismatch")
        except (AutomationDefinitionError, AutomationNotFoundError, ValueError):
            return unavailable(
                "automation_definition_unavailable",
                "The requested agent, task definition or saved receipt could "
                "not be verified. No new schedule is confirmed.",
            )
        except Exception as exc:
            logger.warning(
                "automation.chat.create.unavailable",
                extra={
                    "correlation_id": correlation_id,
                    "tenant_id": str(principal.tenant_id),
                    "user_id": str(principal.user_id),
                    "error_type": type(exc).__name__,
                },
            )
            return unavailable(
                "automation_persistence_unavailable",
                "Scheduling storage is unavailable. No new schedule is confirmed.",
            )

        logger.info(
            "automation.chat.create.persisted",
            extra={
                "correlation_id": correlation_id,
                "tenant_id": str(principal.tenant_id),
                "user_id": str(principal.user_id),
                "task_id": task["id"],
                "cron_id": cron["id"],
                "replayed": bool(receipt["replayed"]),
            },
        )
        task_name = str(task.get("name") or purpose)[:160]
        message = (
            f"Daily task schedule saved for {hour:02d}:{minute:02d} "
            f"in {timezone_id}. Task: {task_name}. Task ID: {task['id']}. "
            f"Schedule ID: {cron['id']}. Next UTC instant: "
            f"{cron['timestamp_utc']}. Local representation: "
            f"{cron['local_datetime']}. Agent: {task['primaryAgent']}. "
            "The timezone is a preference, not a physical location. "
            "This confirms the schedule was stored, not that the task has "
            "run or delivered results."
        )
        return DirectCapabilityResult(
            handled=True,
            success=True,
            degraded=False,
            text=message,
            source="postgresql_automation_schedule",
            source_id="automation.create",
            payload={
                "status": "scheduled",
                "required_capability": "automation.create",
                "automation_created": True,
                "automation_receipt": validate_automation_receipt({
                    "task_id": task["id"],
                    "cron_id": cron["id"],
                    "task_name": task_name,
                    "schedule": cron["schedule"],
                    "next_run": cron["nextRun"],
                    "timestamp_utc": cron["timestamp_utc"],
                    "timezone_id": cron["timezone_id"],
                    "local_time": cron["local_time"],
                    "local_datetime": cron["local_datetime"],
                    "agent": task["primaryAgent"],
                    "status": "scheduled",
                    "replayed": bool(receipt["replayed"]),
                    "web_search_available": bool(web_search_info["available"]),
                }) or {
                    "task_id": task["id"],
                    "cron_id": cron["id"],
                    "task_name": task_name,
                    "schedule": cron["schedule"],
                    "next_run": cron["nextRun"],
                    "timestamp_utc": cron["timestamp_utc"],
                    "timezone_id": cron["timezone_id"],
                    "local_time": cron["local_time"],
                    "local_datetime": cron["local_datetime"],
                    "agent": task["primaryAgent"],
                    "status": "scheduled",
                    "replayed": bool(receipt["replayed"]),
                    "web_search_available": bool(web_search_info["available"]),
                },
            },
            attempts=[{
                "type": "capability",
                "id": "automation.create",
                "status": "success",
                "source": "postgresql_automation_schedule",
            }],
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

    async def _execute_timer(
        self,
        request: ChatExecutionRequest,
        plan: AuthorizedExecutionPlan,
        meter: ExecutionBudgetMeter,
    ) -> DirectCapabilityResult:
        """One canonical owner for chat timer admission and receipt truth.

        The SQL timer ledger records durable deadlines, not notification jobs.
        Never infer delivery, pause/resume support or an active state from prose.
        """
        from ai_karen_engine.services.automation.timers import (
            OwnedTimerService, TimerAuthorizationError, TimerNotFoundError,
        )

        unavailable = self._timer_unavailable
        if "timer.schedule" not in set(plan.allowed_capabilities):
            return unavailable("timer_not_authorized", "Timer access is not authorized for this request. No timer was started.")
        try:
            principal = request.context.require_authenticated_user()
        except PermissionError:
            return unavailable("timer_principal_unverified", "Timer identity could not be verified. No timer was started.")
        if not await meter.consume_tool_call():
            return unavailable("timer_budget_exhausted", "Timer execution budget is exhausted. No timer was started.")

        query = self._latest_user_text(request).strip()
        normalized = " ".join(query.lower().split()).rstrip("?! .")
        # A reminder request is not a countdown command. Do not even claim it
        # was queued: this service has no worker or delivery receipt.
        if re.search(r"\b(remind|reminder|notify|notification)\b", normalized):
            return unavailable(
                "timer_notification_unavailable",
                "I cannot verify any timer reminder was scheduled or delivered. "
                "Countdown storage does not send notifications.",
            )

        started = time.perf_counter()
        correlation = str(request.context.correlation_id or "")
        try:
            service = OwnedTimerService()
            if re.match(r"^(?:please\s+)?(?:start|set|create|begin)\b", normalized):
                match = re.search(
                    r"\b(\d{1,5})\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b",
                    normalized,
                )
                if not match:
                    return unavailable("timer_duration_missing", "Specify a timer duration in seconds, minutes or hours. No timer was started.")
                quantity = int(match.group(1))
                unit = match.group(2)
                factor = 3600 if unit.startswith(("hour", "hr")) else 60 if unit.startswith(("minute", "min")) else 1
                seconds = quantity * factor
                if seconds < 1 or seconds > 86400:
                    return unavailable("timer_duration_invalid", "Timer duration must be from 1 second through 24 hours. No timer was started.")
                stable_id = str(request.context.request_id or correlation).strip()
                if not stable_id or not correlation:
                    return unavailable("timer_request_identity_missing", "A verified timer request ID is required. No timer was started.")
                # Stable retry identity scoped to the authenticated request.
                key = uuid.uuid5(uuid.NAMESPACE_URL,
                    ":".join(("karen-timer-v1", str(principal.tenant_id),
                              str(principal.user_id),
                              request.context.require_conversation_id(), stable_id)))
                receipt = await service.create(
                    user=principal, duration_seconds=seconds, title="Timer",
                    idempotency_key=key, correlation_id=correlation,
                )
                verb = "started" if receipt["status"] == "active" else receipt["status"]
                message = (
                    f"Timer {verb}. ID: {receipt['timer_id']}. "
                    f"Deadline: {receipt['deadline_at']}. "
                    "No reminder or notification has been scheduled."
                )
            elif re.match(r"^(?:please\s+)?(?:cancel|stop)\b", normalized):
                available = await service.list(user=principal, correlation_id=correlation)
                active = next((row for row in available if row["status"] == "active"), None)
                if active is None:
                    return unavailable("timer_not_found", "There is no active timer to cancel.")
                receipt = await service.cancel(
                    user=principal, timer_id=uuid.UUID(active["timer_id"]),
                    correlation_id=correlation,
                )
                message = (
                    f"Timer status: {receipt['status']}. ID: {receipt['timer_id']}. "
                    f"Deadline: {receipt['deadline_at']}. "
                    "No reminder delivery is confirmed."
                )
            elif re.match(r"^(?:please\s+)?(?:show|display|open|is|has|what|can|could|would)\b", normalized):
                available = await service.list(user=principal, correlation_id=correlation)
                if not available:
                    return unavailable("timer_not_found", "No saved countdown timer was found for your account.")
                receipt = next((row for row in available if row["status"] == "active"), available[0])
                message = (
                    f"Timer status: {receipt['status']}. ID: {receipt['timer_id']}. "
                    f"Deadline: {receipt['deadline_at']}. "
                    "This is a saved countdown deadline, not a notification."
                )
            else:
                return unavailable(
                    "timer_action_unsupported",
                    "This timer action is not supported by the durable countdown service. "
                    "No timer was changed.",
                )
        except (TimerAuthorizationError, TimerNotFoundError, ValueError):
            return unavailable("timer_scope_or_input_denied", "Timer access or requested action could not be verified. No timer change is confirmed.")
        except Exception as exc:
            # Database unavailable, migration missing or audit failure must
            # never become a model-generated success or another scheduler.
            import logging
            logging.getLogger(__name__).warning(
                "timer_action_unavailable",
                extra={"correlation_id": correlation, "error_type": type(exc).__name__},
            )
            return unavailable("timer_persistence_unavailable", "Timer storage is unavailable. No timer change is confirmed.")

        return DirectCapabilityResult(
            handled=True, success=True, degraded=False,
            text=message, source="durable_timer_ledger",
            source_id="timer.schedule",
            payload={
                "status": receipt["status"],
                "timer_receipt": receipt,
                "required_capability": "timer.schedule",
                "timer_created": receipt["status"] == "active" and
                    bool(re.match(r"^(?:please\s+)?(?:start|set|create|begin)\b", normalized)),
                "reminder_delivered": False,
            },
            attempts=[{
                "type": "capability", "id": "timer.schedule",
                "status": "success", "source": "postgresql_timer_ledger",
            }],
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )


    async def _execute_declared_plugin_read_action(
        self, *, request: ChatExecutionRequest, principal: Any,
        service: Any, plugin: Dict[str, Any], goal: str,
        meter: ExecutionBudgetMeter, started: float,
    ) -> Optional[DirectCapabilityResult]:
        """Execute one opted-in read action through the canonical plugin owner.

        A prior plugin.inspect plan does not authorize execution. PluginService
        must independently issue and enforce a fresh plugin_execution policy
        decision from canonical RBAC permissions, with a tenant-scoped receipt.
        """
        if (
            plugin.get("execution_route") != "plugin_executor"
            or plugin.get("role_eligible") is not True
            or plugin.get("readiness") != "ready"
            or plugin.get("generic_execution_enabled") is not True
        ):
            return None
        plugin_id = str(plugin.get("installation_id") or "")
        if not (
            request.context.session_id
            and request.context.conversation_id
            and request.context.correlation_id
        ):
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="Plugin execution requires a verified session and conversation. No action was run.",
                error="plugin_action_context_incomplete",
            )
        try:
            contract = service.resolve_conversational_read_action(
                plugin_id=plugin_id, goal=goal,
                caller_roles=list(principal.roles or []),
            )
        except Exception as exc:
            logger.warning(
                "plugin.conversation.action_contract_unavailable",
                extra={
                    "plugin_id": plugin_id,
                    "tenant_id": request.context.tenant_id,
                    "correlation_id": request.context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return None
        if not isinstance(contract, dict):
            return None
        action_id = str(contract.get("action_id") or "")
        parameters = contract.get("parameters")
        if (
            not re.fullmatch(r"[a-z][a-z0-9_.-]{1,63}", action_id)
            or not isinstance(parameters, dict)
            or contract.get("authorization_required") != "fresh_plugin_execution_policy"
            or contract.get("manifest_source") != "plugin_kernel"
        ):
            return None
        if not await meter.consume_tool_call():
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="Plugin execution budget exhausted. No action was run.",
                error="plugin_action_budget_exhausted",
            )
        try:
            from ai_karen_engine.auth.rbac_middleware import get_rbac_manager

            granted = sorted(
                permission.value
                for permission in get_rbac_manager().get_user_permissions(principal)
            )
        except Exception as exc:
            logger.warning(
                "plugin.conversation.action_rbac_unavailable",
                extra={
                    "tenant_id": request.context.tenant_id,
                    "user_id": request.context.user_id,
                    "plugin_id": plugin_id,
                    "correlation_id": request.context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="Plugin execution permissions could not be verified. No action was run.",
                error="plugin_action_permission_unavailable",
            )
        logger.info(
            "plugin.conversation.action_requested",
            extra={
                "tenant_id": request.context.tenant_id,
                "user_id": request.context.user_id,
                "correlation_id": request.context.correlation_id,
                "plugin_id": plugin_id,
                "action_id": action_id,
            },
        )
        # A fresh plugin policy must not renew the parent chat's clock.
        # Read the deadline for the already-reserved action (not a new quota).
        remaining_ms = await meter.remaining_admitted_duration_ms()
        if remaining_ms <= 0:
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="Plugin execution budget exhausted. No action was run.",
                error="plugin_action_budget_exhausted",
            )
        try:
            execution = await asyncio.wait_for(
                service.execute_plugin(
                    plugin_name=plugin_id,
                    parameters=dict(parameters),
                    user_id=str(principal.user_id),
                    tenant_id=str(principal.tenant_id),
                    session_id=request.context.session_id,
                    conversation_id=request.context.conversation_id,
                    correlation_id=request.context.correlation_id,
                    roles=list(principal.roles or []),
                    permissions=granted,
                    # Never reuse plugin.inspect as an execution grant. The
                    # application service mints its own fresh RuntimePolicy plan.
                    authorized_plan=None,
                ),
                timeout=remaining_ms / 1000.0,
            )
        except asyncio.TimeoutError:
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="The plugin action exceeded its execution deadline. I cannot confirm its outcome.",
                error="plugin_action_deadline_exhausted",
            )
        except Exception as exc:
            logger.warning(
                "plugin.conversation.action_failed",
                extra={
                    "tenant_id": request.context.tenant_id,
                    "user_id": request.context.user_id,
                    "correlation_id": request.context.correlation_id,
                    "plugin_id": plugin_id,
                    "action_id": action_id,
                    "error_type": type(exc).__name__,
                },
            )
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="The plugin action failed. I cannot confirm an execution.",
                error="plugin_action_execution_unavailable",
            )
        # A cancellation-resistant handler can return normally after the
        # deadline. A late receipt is not an on-time successful execution.
        if await meter.remaining_admitted_duration_ms() <= 0:
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text="The plugin action exceeded its execution deadline. I cannot confirm its outcome.",
                error="plugin_action_deadline_exhausted",
            )
        output = execution.result if isinstance(execution.result, dict) else None
        completed = (
            execution.status is ExecutionStatus.COMPLETED
            and execution.error is None
            and bool(execution.request_id)
            and bool(execution.policy_decision_id)
            and execution.plugin_id == plugin_id
            and execution.user_id == str(principal.user_id)
            and execution.tenant_id == str(principal.tenant_id)
            and execution.session_id == str(request.context.session_id or "")
            and execution.conversation_id
            == str(request.context.conversation_id or "")
            and execution.correlation_id == request.context.correlation_id
            and isinstance(output, dict)
            # A successful executor receipt only proves the Python handler
            # returned normally. The plugin must also affirm its own success.
            # Pending, blank, error-only and malformed payloads fail closed.
            and output.get("status") == "success"
            and not output.get("error")
        )
        logger.info(
            "plugin.conversation.action_completed",
            extra={
                "tenant_id": request.context.tenant_id,
                "user_id": request.context.user_id,
                "correlation_id": request.context.correlation_id,
                "plugin_id": plugin_id,
                "action_id": action_id,
                "status": "completed" if completed else "failed",
                "error_code": None if completed else "plugin_action_unverified",
            },
        )
        if not completed:
            return DirectCapabilityResult(
                handled=True, degraded=True,
                text=(
                    f"{plugin.get('display_name') or plugin_id} did not return "
                    "a verified successful execution receipt. I cannot claim "
                    "the requested action completed."
                ),
                error="plugin_action_unverified",
                payload={
                    "status": "execution_unverified",
                    "requested_action_executed": False,
                    "action_id": action_id,
                },
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        # Render only bounded ordinary data fields. Raw plugin payloads may
        # include instructions or secrets and are never injected into a system
        # prompt or copied wholesale to conversational metadata.
        human_value = next(
            (
                value.strip()[:500]
                for key in ("formatted", "value", "time", "date")
                for value in [output.get(key)]
                if isinstance(value, str)
                and value.strip()
                and len(value) <= 2000
            ),
            None,
        )
        description = (
            f"{plugin.get('display_name') or plugin_id} completed the "
            f"authorized read-only action {action_id!r}."
        )
        receipt = {
            "plugin_id": plugin_id,
            "action_id": action_id,
            "request_id": execution.request_id,
            "policy_decision_id": execution.policy_decision_id,
            "correlation_id": execution.correlation_id,
            "execution_status": "completed",
            "execution_owner": "PluginService",
            "requested_action_executed": True,
            "provider_delivery_verified": False,
        }
        return DirectCapabilityResult(
            handled=True, success=True, source="plugin_execution",
            source_id=plugin_id,
            text=f"{description} Result: {human_value}" if human_value else description,
            payload={
                "status": "completed",
                "requested_action_executed": True,
                "plugin_action_receipt": receipt,
            },
            attempts=[{
                "type": "plugin", "id": plugin_id,
                "action_id": action_id, "status": "success",
                "source": "canonical_extension_executor",
            }],
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

    async def _inspect_runtime_capabilities(
        self,
        request: ChatExecutionRequest,
        plan: AuthorizedExecutionPlan,
        meter: ExecutionBudgetMeter,
    ) -> DirectCapabilityResult:
        """Report registered capability contracts and tool status without a grant.

        This reports only live registry observations, not inferred plugin,
        provider/model health or permissions to run an arbitrary action.
        """
        started = time.perf_counter()
        denial = "I can't verify runtime capabilities for this request."
        if (
            "runtime.inspect" not in set(plan.allowed_capabilities)
            or not plan.matches_execution_scope(
                user_id=request.context.user_id,
                tenant_id=request.context.tenant_id,
                session_id=request.context.session_id,
            )
            or not await ActionExecutionGate.authorize(plan, "runtime.inspect")
        ):
            return DirectCapabilityResult(
                handled=True, text=denial, degraded=True,
                source="capability_unavailable", source_id="runtime.inspect",
                error="runtime_inspection_denied",
            )
        try:
            request.context.require_authenticated_user()
        except PermissionError:
            return DirectCapabilityResult(
                handled=True,
                text="Sign in to inspect Karen's current capabilities.",
                degraded=True,
                source="capability_unavailable", source_id="runtime.inspect",
                error="authenticated_principal_required",
            )
        if not await meter.consume_tool_call():
            return DirectCapabilityResult(
                handled=True, text="Runtime inspection budget exhausted.",
                degraded=True,
                source="capability_unavailable", source_id="runtime.inspect",
                error="execution_budget_exhausted",
            )

        try:
            from ai_karen_engine.core.ai_runtime.capability_registry import (
                get_capability_registry,
            )
            from ai_karen_engine.services.tooling.tool_service import ToolStatus

            # Core capability contracts describe what adapters may do; they
            # are not assertions that a selected model or host is healthy.
            contracts = get_capability_registry().list()
            tool_service = get_tool_service()
            available = tool_service.list_tools(status=ToolStatus.AVAILABLE)
            # Tool names are catalog evidence, not call permissions. The
            # current inspection request itself authorizes no tool execution.
            permitted = set(plan.allowed_tools)
            enabled_for_request = sorted(name for name in available if name in permitted)
            capability_names = sorted({
                item.name for item in contracts
                if isinstance(item.name, str) and item.name.strip()
            })
            tool_names = sorted({
                name for name in available
                if isinstance(name, str) and name.strip()
            })
        except Exception as exc:
            logger.warning(
                "runtime.capability_inspection_failed",
                extra={
                    "correlation_id": request.context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return DirectCapabilityResult(
                handled=True,
                text="The current runtime registry could not be verified. I won't guess which tools are available.",
                degraded=True, source="capability_unavailable",
                source_id="runtime.inspect",
                error="runtime_registry_unavailable",
            )

        # This observation uses the already-authorized runtime.inspect read
        # scope. Other catalogs remain their own owners. A read is not a
        # plugin/automation execution grant or evidence of delivery.
        principal = request.context.require_authenticated_user()
        route_names = sorted({
            str(route["required_capability"])
            for route in CAPABILITY_ROUTES.values()
            if isinstance(route.get("required_capability"), str)
        })
        eligible_agents = await self._discover_eligible_agents(limit=10)
        web_search_info = self._inspect_web_search_availability()
        automation_create_authorized = "automation.create" in set(plan.allowed_capabilities)
        scheduler_write_eligible = False
        try:
            from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager

            scheduler_write_eligible = bool(
                get_rbac_manager().has_permission(principal, Permission.SCHEDULER_WRITE)
            )
        except Exception:
            scheduler_write_eligible = False
        snapshot: Dict[str, Any] = {
            "version": 1,
            "source": "authenticated_runtime_observation",
            "routed_actions": {
                "status": "registered_not_execution_verified",
                "count": len(route_names),
                "names": route_names[:24],
                "truncated": len(route_names) > 24,
            },
            "core": {
                "status": "registered",
                "count": len(capability_names),
                "names": capability_names[:16],
                "truncated": len(capability_names) > 16,
                "execution_verified": False,
            },
            "tools": {
                "status": "registry_observed",
                "marked_available": len(tool_names),
                "names": tool_names[:16],
                "truncated": len(tool_names) > 16,
                "allowed_for_inspection": enabled_for_request[:16],
                "execution_verified": False,
            },
            "plugins": {"status": "unverified", "execution_verified": False},
            "automations": {
                "status": "unverified",
                "execution_verified": False,
                "notification_delivery_verified": False,
            },
            "agents": {
                "status": "requires_task_specific_policy",
                "count": len(eligible_agents),
                "registered_ids": eligible_agents,
            },
            "web_search": {
                "status": web_search_info["status"],
                "execution_verified": False,
                **(
                    {"enabled_providers": list(web_search_info["enabled_providers"])}
                    if web_search_info["enabled_providers"]
                    else {}
                ),
            },
            "permissions": {
                "automation_create_authorized": automation_create_authorized,
                "scheduler_write_rbac_eligible": scheduler_write_eligible,
            },
            "providers": {"status": "requires_verified_model_selection"},
            "memory": {"status": "requires_scoped_persistence_proof"},
            "voice": {"status": "requires_engine_health_check"},
        }

        if (
            "plugin.inspect" in set(plan.allowed_capabilities)
            and await ActionExecutionGate.authorize(plan, "plugin.inspect")
        ):
            try:
                # PluginService already owns manifest validation, tenant-specific
                # configuration readiness and role projection. Never execute or
                # enable an extension while answering a catalog question.
                observed = await asyncio.wait_for(
                    get_plugin_service().inspect_for_conversation(
                        tenant_id=str(principal.tenant_id),
                        caller_roles=list(principal.roles or []),
                        limit=16,
                    ),
                    timeout=2.0,
                )
                if (
                    not isinstance(observed, dict)
                    or observed.get("catalog_source") != "plugin_kernel"
                    or observed.get("mutation_performed") is not False
                    or not isinstance(observed.get("matches"), list)
                ):
                    raise ValueError("Untrusted plugin catalog observation")
                visible_plugins = []
                for entry in observed["matches"][:16]:
                    if (
                        not isinstance(entry, dict)
                        or entry.get("registered") is not True
                        or entry.get("role_eligible") is not True
                    ):
                        continue
                    name = str(entry.get("display_name") or "")
                    if not (
                        1 <= len(name) <= 80
                        and all(char.isprintable() for char in name)
                    ):
                        continue
                    visible_plugins.append({
                        "name": name,
                        "configuration_ready": entry.get("readiness") == "ready",
                    })
                snapshot["plugins"] = {
                    "status": "observed",
                    "visible_entries": visible_plugins,
                    "truncated": observed.get("truncated") is True,
                    "execution_verified": False,
                }
            except Exception as exc:
                logger.warning(
                    "runtime.capability_plugin_observation_unavailable",
                    extra={
                        "correlation_id": request.context.correlation_id,
                        "error_type": type(exc).__name__,
                    },
                )
        else:
            snapshot["plugins"]["status"] = (
                "requires_separate_plugin_inspection_authorization"
            )

        try:
            # SQLAutomationRepository enforces the authenticated tenant and
            # creator scope. A stored schedule says nothing about worker
            # execution, search-provider health or notification delivery.
            from ai_karen_engine.services.automation.definitions import (
                get_automation_definition_service,
            )

            owned = await asyncio.wait_for(
                get_automation_definition_service().cron_summary(user=principal),
                timeout=2.0,
            )
            if not isinstance(owned, dict):
                raise ValueError("Invalid owned schedule summary")
            total = owned.get("total_cron_jobs")
            enabled = owned.get("enabled_cron_jobs")
            if (
                type(total) is not int or type(enabled) is not int
                or not 0 <= enabled <= total
            ):
                raise ValueError("Invalid owned schedule counts")
            snapshot["automations"] = {
                "status": "stored_schedule_observed",
                "saved_count": total,
                "enabled_count": enabled,
                "execution_verified": False,
                "notification_delivery_verified": False,
            }
        except Exception as exc:
            logger.warning(
                "runtime.capability_automation_observation_unavailable",
                extra={
                    "correlation_id": request.context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )

        def summary(names: List[str], *, max_names: int = 16) -> str:
            shown = ", ".join(names[:max_names])
            remainder = len(names) - max_names
            if remainder > 0:
                shown += f" (plus {remainder} more)"
            return shown if names else "none verified"

        text = (
            "Karen can hold this conversation through its chat runtime. "
            "Additional execution, memory recall and external providers depend "
            "on their own authorization and verified readiness.\n\n"
            f"Registered core capability contracts ({len(capability_names)}): "
            f"{summary(capability_names)}. These are definitions, not proof "
            "that every operation is running.\n\n"
            f"Tools currently marked available in the tool registry "
            f"({len(tool_names)}): {summary(tool_names)}. "
            "Registration is not a live health check or permission to execute. "
            f"Tools allowed for this inspection request ({len(enabled_for_request)}): "
            f"{summary(enabled_for_request)}. "
            "A specific action must pass its own runtime policy, tool gate, "
            "credentials and service readiness before execution.\n\n"
            f"Registered action routes ({len(route_names)}): "
            f"{summary(route_names)}. Route registration does not grant an action.\n\n"
            "Plugin catalog for your role: "
            + (
                ", ".join(
                    entry["name"]
                    + (" (configuration ready)" if entry["configuration_ready"]
                       else " (setup or eligibility unverified)")
                    for entry in snapshot["plugins"]["visible_entries"]
                )[:650]
                or "no validated, role-eligible entries in the inspected page"
                if snapshot["plugins"]["status"] == "observed"
                else "requires separate plugin inspection" if
                snapshot["plugins"]["status"] ==
                "requires_separate_plugin_inspection_authorization"
                else "currently unverified"
            )
            + ". Configuration readiness is not permission or verified plugin execution.\n\n"
            + (
                f"Your stored schedules: {snapshot['automations']['saved_count']} "
                f"total, {snapshot['automations']['enabled_count']} enabled. "
                if snapshot["automations"]["status"] == "stored_schedule_observed"
                else "Your stored schedules: currently unverified. "
            )
            + "This inspection did not create, run, or deliver a scheduled task.\n\n"
            + (
                f"Registered agents observed ({len(eligible_agents)}): {', '.join(eligible_agents)}. "
                if eligible_agents
                else "Registered agents observed: none currently verified. "
            )
            + (
                "Web search status: unavailable in strict local-only mode (no external network egress). "
                if web_search_info["status"] == "unavailable_local_only"
                else (
                    f"Web search status: configured ({', '.join(web_search_info['enabled_providers'])}; live execution unverified). "
                    if web_search_info["status"] == "configured"
                    else (
                        "Web search status: no web search provider configured. "
                        if web_search_info["status"] == "unconfigured"
                        else "Web search status: currently unverified. "
                    )
                )
            )
            + (
                "Task creation permission: authorized for scheduler writes via governed confirmation (`automation.create`).\n\n"
                if automation_create_authorized or scheduler_write_eligible
                else "Task creation permission: requires `scheduler:write` / `automation.create` authorization.\n\n"
            )
            + "Agents require task-specific tenant/RBAC eligibility; provider "
            "models require verified selection and health; memory requires "
            "scoped persistence proof; local voice requires engine health. "
            "None of those execution paths was verified by this inspection."
        )
        # Examples describe a registered route, not an executed or authorized job.
        if "automation.create" in route_names:
            text += (
                "\n\nExample daily task: prepare a morning briefing of relevant news. "
                "A recurring task would require a chosen schedule, timezone, "
                "authorization and a verified save. No task was created by this example."
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        from ai_karen_engine.core.cortex.routing_intents import (
            resolve_capability_decision,
        )
        user_query = self._latest_user_text(request)
        is_autonomous_demo = (
            resolve_capability_decision(user_query).subtype
            == "autonomous_task_demonstration"
        )
        demo_receipt: Optional[Dict[str, Any]] = None
        if is_autonomous_demo:
            demo_receipt = {
                "task_type": "bounded_read_only_capability_inspection",
                "correlation_id": request.context.correlation_id,
                "capability": "runtime.inspect",
                "status": "completed",
                "elapsed_ms": round(elapsed_ms, 2),
                "side_effects": "none",
                "schedule_created": False,
                "planner_task_created": False,
            }
            text = (
                "Executed a bounded, read-only runtime capability inspection task "
                f"(status: completed, capability: `runtime.inspect`, "
                f"correlation_id: `{request.context.correlation_id}`, "
                f"elapsed: {round(elapsed_ms, 1)} ms, side effects: none).\n\n"
                "Observed execution lifecycle:\n"
                "1. Request admitted and authorized via RuntimePolicy & ActionExecutionGate (`runtime.inspect`).\n"
                "2. Live capability, tool, and catalog registries inspected within the request execution budget.\n"
                "3. Observed results collected and verified with zero external side effects.\n\n"
                "No recurring schedule or personal planner item was created automatically. "
                "To save a durable personal commitment, ask me to create a personal task (e.g., "
                "\"Create a task to review notes\"). To schedule recurring work, specify the "
                "task, schedule time, and timezone.\n\n"
                + text
            )
        payload: Dict[str, Any] = {
            "status": "observed",
            "required_capability": "runtime.inspect",
            "capability_snapshot": snapshot,
        }
        if "automation.create" in route_names:
            payload["action_proposal"] = {
                "status": "offered",
                "proposal_id": f"runtime-inspect-automation-{request.context.request_id}",
                "capability": "automation.create",
                "suggested_purpose": "prepare a morning briefing of relevant news",
                "canonical_command": (
                    "Create a daily task to prepare a morning briefing of relevant news"
                ),
                "user_id": str(principal.user_id),
                "tenant_id": str(principal.tenant_id),
                "conversation_id": str(request.context.conversation_id or ""),
                "requires_user_acceptance": True,
                "authorization_granted": False,
            }
        if demo_receipt is not None:
            payload["demonstration_execution"] = demo_receipt
        return DirectCapabilityResult(
            handled=True, text=text, success=True,
            source="runtime_registry_observation",
            source_id="runtime.inspect",
            payload=payload,
            latency_ms=elapsed_ms,
        )

    async def _inspect_plugins(
        self, request: ChatExecutionRequest, plan: AuthorizedExecutionPlan,
        meter: ExecutionBudgetMeter,
    ) -> DirectCapabilityResult:
        """Authenticated read-only catalog inspection, never plugin execution."""
        started = time.perf_counter()
        if (
            "plugin.inspect" not in set(plan.allowed_capabilities)
            or not await ActionExecutionGate.authorize(plan, "plugin.inspect")
        ):
            return DirectCapabilityResult(
                handled=True, text="Plugin inspection is not authorized.",
                degraded=True, error="plugin_inspection_denied",
            )
        if not plan.matches_execution_scope(
            user_id=request.context.user_id,
            tenant_id=request.context.tenant_id,
            session_id=request.context.session_id,
        ):
            return DirectCapabilityResult(
                handled=True, text="Plugin inspection is not authorized.",
                degraded=True, error="plugin_principal_scope_denied",
            )
        try:
            principal = request.context.require_authenticated_user()
        except PermissionError:
            return DirectCapabilityResult(
                handled=True, text="Sign in to inspect your plugins.",
                degraded=True, error="authenticated_principal_required",
            )
        parsed = parse_plugin_inspection_request(
            self._latest_user_text(request)
        )
        if parsed is None:
            return DirectCapabilityResult(handled=False)
        if not await meter.consume_tool_call():
            return DirectCapabilityResult(
                handled=True, text="Plugin inspection budget exhausted.",
                degraded=True, error="execution_budget_exhausted",
            )
        if parsed.operation == "resume" and parsed.target is None:
            return DirectCapabilityResult(
                handled=True, success=True, source="plugin_catalog",
                source_id="plugin.inspect",
                text="Which plugin would you like to continue setting up?",
                payload={
                    "status": "needs_input",
                    "next_action": "ask_plugin_target",
                    "mutation_performed": False,
                },
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        service = get_plugin_service()
        try:
            result = await service.inspect_for_conversation(
                tenant_id=str(principal.tenant_id),
                target=parsed.target,
                caller_roles=list(principal.roles or []),
            )
        except Exception as exc:
            logger.warning(
                "plugin.conversation.inspect_unavailable",
                extra={
                    "tenant_id": request.context.tenant_id,
                    "user_id": request.context.user_id,
                    "correlation_id": request.context.correlation_id,
                    "error_type": type(exc).__name__,
                },
            )
            return DirectCapabilityResult(
                handled=True,
                text="I couldn't verify the registered plugin catalog right now. No plugin was changed.",
                degraded=True, error="plugin_catalog_unavailable",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        status = str(result.get("status") or "unavailable")
        matches = list(result.get("matches") or ())
        management_preflight: Optional[Dict[str, Any]] = None
        if (
            parsed.operation == "manage"
            and parsed.requested_action
            and status == "found"
            and len(matches) == 1
        ):
            try:
                management_preflight = (
                    await service.preview_conversational_management(
                        plugin_id=str(matches[0]["installation_id"]),
                        action=parsed.requested_action,
                        principal=principal,
                    )
                )
                if not isinstance(management_preflight, dict):
                    raise ValueError("Invalid lifecycle preflight")
                if (
                    management_preflight.get("installation_id")
                    != matches[0]["installation_id"]
                    or management_preflight.get("requested_action")
                    != parsed.requested_action
                    or management_preflight.get("mutation_performed") is not False
                    or management_preflight.get("approval_granted") is not False
                    or management_preflight.get("action_receipt") is not None
                    or management_preflight.get("status") not in {
                        "unsupported_action", "unavailable_installation",
                        "delegated_to_channel_host", "delegated_to_voice_runtime",
                        "permission_denied", "unsupported_state",
                        "already_satisfied", "needs_explicit_confirmation",
                    }
                ):
                    raise ValueError("Invalid lifecycle preflight evidence")
                logger.info(
                    "plugin.conversation.lifecycle_preflight",
                    extra={
                        "tenant_id": request.context.tenant_id,
                        "user_id": request.context.user_id,
                        "session_id": request.context.session_id,
                        "correlation_id": request.context.correlation_id,
                        "request_id": request.context.request_id,
                        "plugin_id": matches[0]["installation_id"],
                        "requested_action": parsed.requested_action,
                        "status": management_preflight["status"],
                        "mutation_performed": False,
                    },
                )
            except Exception as exc:
                logger.warning(
                    "plugin.conversation.lifecycle_preview_unavailable",
                    extra={
                        "tenant_id": request.context.tenant_id,
                        "user_id": request.context.user_id,
                        "correlation_id": request.context.correlation_id,
                        "plugin_id": matches[0].get("installation_id"),
                        "error_type": type(exc).__name__,
                    },
                )
                management_preflight = None
        if (
            parsed.operation == "use" and parsed.goal
            and status == "found" and len(matches) == 1
        ):
            action_result = await self._execute_declared_plugin_read_action(
                request=request, principal=principal, service=service,
                plugin=matches[0], goal=parsed.goal, meter=meter,
                started=started,
            )
            if action_result is not None:
                return action_result
        if (
            status == "found" and len(matches) == 1
            and parsed.operation in {"setup", "resume", "status"}
            and matches[0].get("execution_route") == "channel_host"
            and self._channel_host is not None
        ):
            channel = dict(matches[0])
            try:
                observed = await self._channel_host.inspect_owned_channel_connections(
                    tenant_id=str(principal.tenant_id),
                    user_id=str(principal.user_id),
                    session_id=str(request.context.session_id or ""),
                    request_id=str(request.context.request_id or ""),
                    correlation_id=str(request.context.correlation_id or ""),
                    installation_id=str(channel["installation_id"]),
                )
                if (
                    not isinstance(observed, dict)
                    or observed.get("inspection_source") != "tenant_scoped_channel_owner_ledger"
                    or type(observed.get("owned_connection_count")) is not int
                    or type(observed.get("persisted_enabled_count")) is not int
                    or not 0 <= observed["persisted_enabled_count"] <= observed["owned_connection_count"] <= 50
                    or observed.get("connection_status") not in {
                        "none_owned", "owned_enabled_recorded", "owned_disabled_recorded",
                    }
                    or observed["connection_status"] != (
                        "none_owned" if observed["owned_connection_count"] == 0
                        else "owned_enabled_recorded" if observed["persisted_enabled_count"]
                        else "owned_disabled_recorded"
                    )
                ):
                    raise ValueError("Invalid channel owner inspection evidence")
                channel["connection_status"] = observed["connection_status"]
                channel["owned_connection_count"] = observed["owned_connection_count"]
                channel["persisted_enabled_count"] = observed["persisted_enabled_count"]
                channel["connection_inspection_source"] = observed["inspection_source"]
                channel["next_action"] = (
                    "channel.request_provision_authorization"
                    if observed["connection_status"] == "none_owned"
                    else "channel.request_activation_authorization"
                    if observed["connection_status"] == "owned_disabled_recorded"
                    else "channel.verify_activation_and_webhook"
                )
            except PermissionError:
                channel["connection_status"] = "inspection_denied"
                channel["next_action"] = "channel.request_owner_inspection_access"
            except Exception as exc:
                logger.warning(
                    "plugin.conversation.channel_owner_inspection_unavailable",
                    extra={
                        "tenant_id": request.context.tenant_id,
                        "user_id": request.context.user_id,
                        "correlation_id": request.context.correlation_id,
                        "error_type": type(exc).__name__,
                    },
                )
                channel["connection_status"] = "inspection_unavailable"
                channel["next_action"] = "channel.retry_owner_inspection"
            matches = [channel]
            result = {**result, "matches": matches}
        if status == "not_found":
            text = (
                f"No validated registered plugin matched {parsed.target!r}. "
                "I haven't installed or configured anything."
            )
        elif status == "ambiguous":
            names = ", ".join(
                str(entry.get("display_name") or entry.get("installation_id"))
                for entry in matches[:10]
            )
            text = (
                f"More than one registered plugin matches {parsed.target!r}: "
                f"{names}. Please choose the specific plugin. Nothing was changed."
            )
        elif parsed.operation in {"list", "discover"}:
            names = ", ".join(
                str(entry.get("display_name") or entry.get("installation_id"))
                for entry in matches[:12]
            )
            text = (
                f"Registered plugin catalog: {names or 'no validated entries'}."
                + (
                    " These are catalog candidates, not verified matches to "
                    "your requested task. "
                    if parsed.operation == "discover" else " "
                )
                + "Package inventory does not prove permission, connection, "
                "or execution readiness. No plugin was executed."
            )
        elif matches:
            plugin = matches[0]
            name = str(plugin.get("display_name") or plugin.get("installation_id"))
            if parsed.operation == "manage":
                action = str(parsed.requested_action or "manage")
                preview_status = (
                    str(management_preflight.get("status"))
                    if management_preflight else "inspection_unavailable"
                )
                if preview_status == "needs_explicit_confirmation":
                    text = (
                        f"{name} is eligible for an administrator-reviewed "
                        f"{action} request. This changes application-wide "
                        "plugin availability. Confirm it using authenticated "
                        "Plugins & Tools management. Karen did not perform "
                        "the action or grant an approval."
                    )
                elif preview_status == "already_satisfied":
                    text = (
                        f"{name}'s registered lifecycle state already satisfies "
                        f"the requested {action} operation. No change was "
                        "performed, and runtime health remains unverified."
                    )
                elif preview_status == "permission_denied":
                    text = (
                        f"Your account is not authorized to {action} {name}. "
                        "Plugin administration permission is required. "
                        "No action was performed."
                    )
                elif preview_status.startswith("delegated_to_"):
                    text = (
                        f"{name} is managed by its dedicated canonical host, "
                        "not the generic plugin lifecycle executor. "
                        "No action was performed."
                    )
                else:
                    text = (
                        f"The requested {action} operation for {name} is "
                        f"not available for conversational lifecycle execution "
                        f"(state: {preview_status}). No action was performed."
                    )
            elif parsed.operation == "use":
                action = str(parsed.requested_action or "execute")
                role_notice = (
                    " Your account does not match the plugin's declared "
                    "operator roles."
                    if plugin.get("role_eligible") is False else ""
                )
                text = (
                    f"{name} was found in Karen's plugin catalog. "
                    f"The requested {action} action has NOT been performed."
                    f"{role_notice} This read-only inspection does not authorize "
                    "plugin execution or lifecycle mutations. A separate "
                    "RuntimePolicy approval and canonical host/plugin action "
                    "are required. No credentials or provider operations were used."
                )
            elif parsed.operation == "features":
                declared = ", ".join(plugin.get("declared_features") or [])
                text = (
                    f"{name}'s manifest declares: "
                    f"{declared or 'no additional features'}. "
                    "These are metadata declarations, not verified execution "
                    "or account readiness. No plugin was executed."
                )
            elif plugin.get("execution_route") == "channel_host":
                features = ", ".join(plugin.get("declared_features") or [])
                text = (
                    f"{name} is present in Karen's registered channel catalog. "
                    + (
                        f"Declared (not live-verified) features: {features}. "
                        if parsed.operation == "features" and features else ""
                    )
                    + (
                        "No personal channel connection is assigned to your account. "
                        if plugin.get("connection_status") == "none_owned"
                        else "Your owned connection is recorded as enabled, but this is "
                        "not proof that the adapter, bot or webhook is live. "
                        if plugin.get("connection_status") == "owned_enabled_recorded"
                        else "Your owned connection is recorded as disabled. "
                        if plugin.get("connection_status") == "owned_disabled_recorded"
                        else "Owner-scoped channel inspection was denied. "
                        if plugin.get("connection_status") == "inspection_denied"
                        else "Owner-scoped channel inspection is unavailable. "
                        if plugin.get("connection_status") == "inspection_unavailable"
                        else "Your personal connection state has not been inspected. "
                    )
                    + "Credentials, provider registration, webhook, identity link "
                    "and reply delivery are not verified. No setup action was performed."
                )
            elif plugin.get("readiness") == "ready":
                text = (
                    f"{name} is registered and its generic plugin configuration "
                    "passes current readiness checks. No action was executed."
                )
            else:
                text = (
                    f"{name} is registered, but its current readiness is "
                    f"{plugin.get('readiness')}. Next step: "
                    f"{plugin.get('next_action')}. No plugin was changed."
                )
        else:
            return DirectCapabilityResult(
                handled=True,
                text="Plugin catalog inspection returned no verifiable entries.",
                degraded=True, error="plugin_catalog_unavailable",
            )
        return DirectCapabilityResult(
            handled=True, success=True, source="plugin_catalog",
            source_id="plugin.inspect", text=text,
            payload={
                "status": status,
                "plugin_inspection": result,
                "plugin_management_preflight": management_preflight,
                "requested_operation": parsed.operation,
                "requested_action": parsed.requested_action,
                "requested_action_executed": False,
                "requires_fresh_action_authorization": parsed.operation in {
                    "setup", "resume", "manage", "use",
                },
                "next_action": (
                    management_preflight.get("next_action")
                    if management_preflight is not None
                    else matches[0]["next_action"] if len(matches) == 1
                    else "select_plugin" if status == "ambiguous" else None
                ),
            },
            attempts=[{
                "type": "capability", "id": "plugin.inspect",
                "status": "success", "source": "plugin_kernel",
            }],
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

    async def _execute_attached_document(
        self, request: ChatExecutionRequest, decision: ExecutionDecision,
        plan: AuthorizedExecutionPlan, meter: ExecutionBudgetMeter,
    ) -> DirectCapabilityResult:
        """Return bounded lexical evidence, never model synthesis or a fresh grant."""
        import json
        import math

        started = time.perf_counter()
        operation = parse_attached_document_command(
            next((item.get("content") for item in reversed(request.messages)
                  if item.get("role") == "user"), None),
            request.attachment_references,
        )
        if (
            operation is None
            or not self.can_handle(decision)
            or decision.is_graph_required
            or plan.budget.max_model_calls != 0
            or plan.budget.max_tool_calls != 1
            or not request.context.is_runtime_model_plan_authorized(plan, meter)
        ):
            raise PermissionError("content_source_authorization_required")
        output = await get_plugin_service().execute_chat_content_operation(
            runtime_context=request.context, plan=plan, meter=meter, operation=operation,
        )

        def inert(value: str, limit: int) -> str:
            # Quote untrusted filenames, terms and excerpts inside a code fence.
            # Escaping backticks prevents a source from terminating that fence.
            return json.dumps(value[:limit], ensure_ascii=True).replace(
                chr(96), chr(92) + "u0060",
            )

        name = operation["operation"]
        lines: list[str] = []
        if name == "analyze":
            documents = output["documents"]
            heading = f"Lexical analysis of {len(documents)} selected document(s)."
            for doc in documents:
                lines.append(f'{inert(doc["name"], 256)}: {doc["characters"]} characters')
                terms = doc["top_terms"][:12]
                if terms:
                    lines.append("  Frequent terms: " + ", ".join(
                        f'{inert(item["term"], 80)} ({item["count"]})' for item in terms
                    ))
        elif name == "search":
            matches = output["matches"]
            heading = f"Lexical search returned {len(matches)} excerpt(s), up to 12."
            for hit in matches:
                lines.append(
                    f'{inert(hit["document_name"], 256)} '
                    f'[{hit["offset"]}:{hit["end_offset"]}]: {inert(hit["excerpt"], 600)}'
                )
        else:
            similarity = output.get("jaccard_similarity")
            if (
                type(similarity) not in (int, float)
                or not math.isfinite(similarity) or not 0 <= similarity <= 1
            ):
                raise RuntimeError("content_source_output_invalid")
            heading = f"Lexical comparison: {similarity:.1%} term-set overlap."
            for key, label in (
                ("shared_terms", "Shared"), ("only_left", "First document only"),
                ("only_right", "Second document only"),
            ):
                terms = output.get(key)
                if not isinstance(terms, list) or any(not isinstance(term, str) for term in terms):
                    raise RuntimeError("content_source_output_invalid")
                lines.append(label + ": " + ", ".join(inert(term, 80) for term in terms[:10]))
        # Keep each quoted record intact. Omitted records are explicitly reported.
        displayed: list[str] = []
        used = 0
        for line in lines:
            if used + len(line) + 1 > 8000:
                break
            displayed.append(line)
            used += len(line) + 1
        fence = chr(96) * 3
        answer = heading
        if displayed:
            answer += "\n\n" + fence + "text\n" + "\n".join(displayed) + "\n" + fence
        if len(displayed) < len(lines):
            answer += "\n\nAdditional details omitted by the response limit."
        answer += "\n\nThese are lexical observations, not semantic verification."
        return DirectCapabilityResult(
            handled=True, success=True, text=answer,
            source="plugin", source_id=ATTACHED_DOCUMENT_INTENT,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            attempts=[{"type": "plugin", "id": ATTACHED_DOCUMENT_INTENT, "status": "success"}],
        )

    def can_handle(self, decision: ExecutionDecision) -> bool:
        if decision.intent in {STANDALONE_TASK_SAVE_CAPABILITY, STANDALONE_TASK_PROPOSE_CAPABILITY}:
            return not decision.is_graph_required and bool(
                (decision.policy_constraints or {}).get("direct_capability")
            )
        route = CAPABILITY_ROUTES.get(str(decision.intent or ""))
        if not route or not route.get("requires_live_data"):
            return False
        if decision.is_graph_required:
            return False
        policy_constraints = getattr(decision, "policy_constraints", {}) or {}
        return bool(policy_constraints.get("direct_capability", False))

    async def execute(
        self,
        *,
        request: ChatExecutionRequest,
        decision: ExecutionDecision,
        plan: AuthorizedExecutionPlan,
        meter: ExecutionBudgetMeter,
        resolved_context: Optional[Dict[str, Any]] = None,
    ) -> DirectCapabilityResult:
        if decision.intent == STANDALONE_TASK_PROPOSE_CAPABILITY:
            return await self._execute_standalone_task_proposal(request, decision, plan, meter)
        if decision.intent == STANDALONE_TASK_SAVE_CAPABILITY:
            return await self._execute_standalone_task_save(request, decision, plan, meter)
        from ai_karen_engine.core.runtime.personal_calendar_capability import (
            CALENDAR_CAPABILITIES,
            execute_calendar_capability,
        )
        if decision.intent in CALENDAR_CAPABILITIES:
            return await execute_calendar_capability(
                request=request, decision=decision, plan=plan, meter=meter,
                resolved_context=resolved_context,
            )
        route = CAPABILITY_ROUTES.get(str(decision.intent or ""))
        if not route:
            return DirectCapabilityResult(handled=False)

        if decision.intent == ATTACHED_DOCUMENT_INTENT:
            return await self._execute_attached_document(request, decision, plan, meter)

        if decision.intent == "runtime.inspect":
            return await self._inspect_runtime_capabilities(request, plan, meter)

        if decision.intent == "plugin.inspect":
            return await self._inspect_plugins(request, plan, meter)

        if decision.intent == "timer.manage":
            return await self._execute_timer(request, plan, meter)

        if decision.intent == "automation.create":
            return await self._execute_automation_create(
                request, plan, meter, decision, resolved_context
            )

        if decision.intent == "artifact.code.read":
            from ai_karen_engine.core.cortex.routing_intents import (
                parse_owner_code_artifact_view,
            )
            from ai_karen_engine.database.factory import DatabaseServiceFactory

            started_at = time.perf_counter()
            unavailable = "That code artifact is unavailable or not authorized."

            def denied(reason: str) -> DirectCapabilityResult:
                return DirectCapabilityResult(
                    handled=True, success=False, degraded=True,
                    source="capability_unavailable",
                    source_id="artifact.code.read",
                    error=reason, text=unavailable,
                    attempts=[{"type": "capability", "id": "artifact.code.read",
                               "status": "denied"}],
                    latency_ms=(time.perf_counter() - started_at) * 1000.0,
                )

            artifact_id = parse_owner_code_artifact_view(
                self._latest_user_text(request)
            )
            context = request.context
            if (
                artifact_id is None
                or decision.is_graph_required
                or not bool((decision.policy_constraints or {}).get("direct_capability"))
                or "artifact.code.read" not in set(plan.allowed_capabilities)
                or not plan.matches_execution_scope(
                    user_id=str(context.user_id),
                    tenant_id=str(context.tenant_id),
                    session_id=context.session_id,
                    policy_decision_id=decision.policy_decision_id,
                )
            ):
                return denied("artifact_code_not_authorized")
            try:
                context.require_authenticated_user()
                if not await meter.consume_tool_call():
                    return denied("artifact_code_budget_exhausted")
                factory = DatabaseServiceFactory()
                factory.create_canonical_repositories()
                store = factory.get_service("artifact_store")
                if store is None:
                    return denied("artifact_code_store_unavailable")
                receipt = await store.read_owner_active_code(
                    artifact_id, str(context.tenant_id), str(context.user_id),
                )
                if not receipt.success or receipt.data is None:
                    return denied("artifact_code_not_available")
                # No source bytes in the text answer, ordinary metadata, or logs.
                verified = receipt.data
                if (
                    verified.artifact_id != artifact_id
                    or verified.tenant_id != str(context.tenant_id)
                    or verified.user_id != str(context.user_id)
                ):
                    return denied("artifact_code_scope_mismatch")
            except (PermissionError, ValueError, TypeError):
                return denied("artifact_code_principal_unverified")
            except Exception as exc:
                logger.warning("artifact_code_read_unavailable", extra={
                    "correlation_id": context.correlation_id,
                    "error_type": type(exc).__name__,
                })
                return denied("artifact_code_store_unavailable")
            return DirectCapabilityResult(
                handled=True, success=True,
                source="artifact", source_id="artifact.code.read",
                text="Verified code artifact retrieved for read-only display.",
                payload={"verified_code_artifact": verified},
                attempts=[{
                    "type": "artifact", "id": "artifact.code.read",
                    "status": "success",
                }],
                latency_ms=(time.perf_counter() - started_at) * 1000.0,
            )

        if decision.intent == "planner.read":
            from ai_karen_engine.server.config import settings
            from ai_karen_engine.services.personal_planner import PersonalPlannerService
            from ai_karen_engine.core.runtime.location_context import resolve_location

            started_at = time.perf_counter()
            if not settings.enable_personal_planner_read_api:
                return DirectCapabilityResult(
                    handled=True, text="Planner reads are disabled.",
                    error="planner_read_disabled", degraded=True,
                )
            if "planner.read" not in set(plan.allowed_capabilities):
                return DirectCapabilityResult(
                    handled=True, text="Planner read is not authorized for this request.",
                    error="planner_read_not_authorized", degraded=True,
                )
            try:
                principal = request.context.require_authenticated_user()
                query = self._latest_user_text(request)
                today = bool(re.search(r"\btoday\b", query, re.IGNORECASE))
                zone = resolve_location(request.metadata, resolved_context, kind="time") if today else None
                if today and zone is None:
                    return DirectCapabilityResult(
                        handled=True, text="What timezone should I use to check today's planner?",
                        error="planner_timezone_required", degraded=True,
                    )
                zone_value = zone.value if zone is not None else ""
                if not await meter.consume_tool_call():
                    return DirectCapabilityResult(
                        handled=True, text="Planner read budget exhausted.",
                        error="execution_budget_exhausted", degraded=True,
                    )
                service = PersonalPlannerService()
                try:
                    output = await service.list_presentation(
                        user=principal,
                        correlation_id=request.context.correlation_id,
                        limit=20,
                        today_timezone=zone_value or None,
                    )
                    overdue_commitments = []
                    undated_commitments = []
                    if today:
                        overdue_commitments = await service.list_overdue(
                            user=principal, timezone=zone_value, limit=5,
                        )
                        undated_commitments = await service.list_undated(
                            user=principal, limit=5,
                        )
                except ZoneInfoNotFoundError:
                    return DirectCapabilityResult(
                        handled=True,
                        text=(
                            f"I couldn't use \"{zone_value}\" as a timezone. "
                            "Which IANA timezone should I use, for example America/New_York?"
                        ),
                        error="planner_timezone_invalid", degraded=True,
                    )
                except Exception as exc:
                    # Storage failures must surface as unavailable, never as an
                    # empty planner. Cancellation keeps propagating.
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    return DirectCapabilityResult(
                        handled=True, text="Planner storage is unavailable right now.",
                        error=f"planner_storage_unavailable:{type(exc).__name__}", degraded=True,
                    )
            except (PermissionError, ValueError, ZoneInfoNotFoundError) as exc:
                return DirectCapabilityResult(
                    handled=True, text="Planner access unavailable.",
                    error=type(exc).__name__, degraded=True,
                )
            tasks = (output.get("presentation") or {}).get("data", {}).get("tasks", [])
            truncated = len(tasks) >= 20
            if today:
                if tasks:
                    if truncated:
                        text = (
                            f"Showing the first {len(tasks)} planner commitments due today in "
                            f"{zone_value}; there may be more."
                        )
                    else:
                        titles = "; ".join(
                            str(task.get("title") or "").strip()
                            for task in tasks[:5] if str(task.get("title") or "").strip()
                        )
                        text = (
                            f"Found {len(tasks)} planner commitments due today in {zone_value}: {titles}."
                            if titles else
                            f"Found {len(tasks)} planner commitments due today in {zone_value}."
                        )
                else:
                    text = f"No planner commitments are due today in {zone_value}."
                sections = [text]
                if overdue_commitments:
                    shown = "; ".join(
                        f"{str(item.title).strip()} (due {item.due_at.isoformat()})"
                        for item in overdue_commitments if getattr(item, "due_at", None)
                    )
                    if shown:
                        more = " There may be more." if len(overdue_commitments) >= 5 else ""
                        sections.append(f"Overdue: {shown}.{more}")
                if undated_commitments:
                    shown = "; ".join(
                        str(item.title).strip() for item in undated_commitments
                        if str(item.title).strip()
                    )
                    if shown:
                        more = " There may be more." if len(undated_commitments) >= 5 else ""
                        sections.append(f"Unscheduled: {shown}.{more}")
                text = " ".join(sections)
            else:
                text = (
                    f"Showing the first {len(tasks)} planner commitments; there may be more."
                    if truncated else
                    (f"Found {len(tasks)} planner commitments." if tasks else "No planner commitments found.")
                )
            return DirectCapabilityResult(
                handled=True, success=True, source="planner",
                source_id="planner.read",
                text=text,
                payload={
                    "presentation": output.get("presentation"),
                    "empty": output.get("empty", False),
                    "truncated": truncated,
                    "overdue": [
                        {"id": str(item.id), "title": str(item.title),
                         "due_at": item.due_at.isoformat() if getattr(item, "due_at", None) else None}
                        for item in (overdue_commitments if today else [])
                    ],
                    "unscheduled": [
                        {"id": str(item.id), "title": str(item.title)}
                        for item in (undated_commitments if today else [])
                    ],
                    "overdue_truncated": today and len(overdue_commitments) >= 5,
                    "unscheduled_truncated": today and len(undated_commitments) >= 5,
                },
                attempts=[{"type": "planner", "id": "planner.read", "status": "success"}],
                latency_ms=(time.perf_counter() - started_at) * 1000.0,
            )

        started = time.perf_counter()
        query = self._latest_user_text(request)
        capability = str(route.get("required_capability") or "").strip()
        preferred_plugin = str(route.get("preferred_plugin") or "").strip()
        tool_name = str(route.get("handler") or "").strip()
        mode = str(route.get("plugin_mode") or "").strip() or None
        attempts: List[Dict[str, Any]] = []
        if decision.intent == "search.general":
            handoff_question = parse_research_handoff_question(query)
            if handoff_question is not None:
                if not handoff_question:
                    return self._unavailable(
                        started, capability, tool_name or preferred_plugin,
                        "A clear research question is required before live retrieval.",
                        attempts,
                    )
                query = handoff_question
            continuation = getattr(request, "research_continuation_question", None)
            if continuation is not None:
                if not continuation:
                    return self._unavailable(
                        started, capability, tool_name or preferred_plugin,
                        "I could not verify the previous research settings. "
                        "Please restate the topic and any source restrictions.",
                        attempts,
                    )
                query = continuation
        requested_options = getattr(request, "search_retrieval_options", None)
        retrieval_options = (
            requested_options.effective_for(decision)
            if isinstance(requested_options, SearchRetrievalOptions) else None
        )
        if requested_options is not None and (
            retrieval_options is None or tool_name != "web_search"
        ):
            return self._unavailable(
                started, capability, tool_name or preferred_plugin,
                "Search retrieval options are not supported by this capability.",
                attempts,
            )
        if retrieval_options is not None:
            # Effective mode is either explicitly requested or selected by
            # CORTEX. The original plan and meter still authorize execution.
            mode = retrieval_options.mode

        if decision.intent == "search.weather":
            from ai_karen_engine.core.runtime.location_context import resolve_location
            # Preserve the existing explicit clarification-answer flow without
            # treating arbitrary metadata location hints as authorized.
            selected = resolve_location(request.metadata, resolved_context, kind="weather")
            effective_context = (
                {"weather_location": selected.value, "location_source": selected.source}
                if selected else {}
            )
            pending = (request.metadata or {}).get("pending_clarification")
            if isinstance(pending, dict):
                effective_context["pending_clarification"] = pending
            resolved = self._weather_query_with_location(query, effective_context)
            if resolved is None:
                return DirectCapabilityResult(
                    handled=True,
                    text="Which city or location should I check the weather for?",
                    success=True,
                    source="missing_context",
                    source_id="weather_location",
                    payload={
                        "status": "needs_input",
                        **({"mode": "weather"} if retrieval_options is not None else {}),
                        "required_capability": capability,
                        "missing_requirement": "weather_location",
                        "next_action": "ask_location",
                    },
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                )
            query = resolved

        async def run_tool() -> Optional[DirectCapabilityResult]:
            if not tool_name:
                return None
            if tool_name not in set(plan.allowed_tools):
                attempts.append({"type": "tool", "id": tool_name, "status": "skipped", "error": "not_in_authorized_plan"})
                return None
            if not await ActionExecutionGate.authorize(plan, tool_name):
                attempts.append({"type": "tool", "id": tool_name, "status": "denied", "error": "execution_gate_denied"})
                return None
            if not await meter.consume_tool_call():
                return self._unavailable(
                    started,
                    capability,
                    tool_name,
                    "Execution budget exhausted before tool execution.",
                    attempts,
                )

            tool_started = time.perf_counter()
            try:
                tool_result = await get_tool_service().execute_tool(
                    ToolInput(
                        tool_name=tool_name,
                        parameters=self._tool_parameters(query, mode, retrieval_options),
                        user_context={
                            "request_id": (
                                request.context.request_id
                                or request.context.correlation_id
                            ),
                            "user_id": request.context.user_id,
                            "tenant_id": request.context.tenant_id,
                            "session_id": request.context.session_id,
                            "conversation_id": request.context.conversation_id,
                            "correlation_id": request.context.correlation_id,
                            "allowed_capabilities": list(plan.allowed_capabilities),
                            "authorized_plan": plan,
                            "policy_decision_id": plan.policy_decision_id,
                            **({
                                "runtime_search_context": request.context,
                                "execution_meter": meter,
                            } if tool_name == "web_search" else {}),
                        },
                        user_id=request.context.user_id,
                        session_id=request.context.session_id,
                        request_id=(
                            request.context.request_id
                            or request.context.correlation_id
                        ),
                        # Search evidence is scoped to this original grant,
                        # never a generic ToolService success-cache hit.
                        governed_execution=tool_name == "web_search",
                    )
                )
            except Exception as exc:
                # Runtime execution failure, not a policy grant or model answer.
                # Preserve cancellation (BaseException), never expose exception
                # text, and allow only the independently authorized fallback.
                logger.warning(
                    "direct_capability_tool_execution_failed",
                    extra={
                        "correlation_id": request.context.correlation_id,
                        "intent": decision.intent,
                        "capability_id": tool_name,
                        "error_type": type(exc).__name__,
                    },
                )
                attempts.append({
                    "type": "tool",
                    "id": tool_name,
                    "status": "failed",
                    "error": "tool_execution_failed",
                    "latency_ms": (time.perf_counter() - tool_started) * 1000.0,
                })
                return None
            payload = self._normalize_payload(tool_result.result)
            if (
                retrieval_options is not None and retrieval_options.mode == "weather"
                and tool_result.success and payload.get("mode") == "weather"
                and payload.get("status") == "needs_location"
                and payload.get("can_execute") is False
                and payload.get("missing_requirements") == ["location.current"]
                and payload.get("provider") == "open_meteo"
                and not payload.get("sources") and not payload.get("extractedData")
            ):
                # A provider-reported input requirement is not a completed
                # observation and must not trigger another acquisition route.
                return DirectCapabilityResult(
                    handled=True, success=True, source="missing_context", source_id="weather_location",
                    text="Which city or location should I check the weather for?",
                    payload={"mode": "weather", "status": "needs_input", "required_capability": capability,
                             "missing_requirement": "weather_location", "next_action": "ask_location"},
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    attempts=attempts + [{"type": "tool", "id": tool_name, "status": "needs_input"}],
                )
            tool_ok = bool(
                tool_result.success
                and self._payload_succeeded(decision.intent, payload)
                and self._matches_search_retrieval(payload, retrieval_options)
            )
            tool_error = (
                tool_result.error
                or payload.get("error")
                or payload.get("reason")
                or (
                    None
                    if tool_ok
                    else "capability_returned_no_live_data"
                )
            )
            attempts.append(
                {
                    "type": "tool",
                    "id": tool_name,
                    "status": "success" if tool_ok else "failed",
                    "error": tool_error,
                    "latency_ms": (
                        time.perf_counter() - tool_started
                    )
                    * 1000.0,
                }
            )
            if not tool_ok:
                return None
            return self._success(
                started,
                decision.intent,
                query,
                payload,
                source="tool",
                source_id=tool_name,
                attempts=attempts,
            )

        async def run_plugin() -> Optional[DirectCapabilityResult]:
            if not preferred_plugin:
                return None
            if preferred_plugin not in set(plan.allowed_plugins):
                attempts.append({"type": "plugin", "id": preferred_plugin, "status": "skipped", "error": "not_in_authorized_plan"})
                return None
            if not await ActionExecutionGate.authorize(plan, preferred_plugin):
                attempts.append({"type": "plugin", "id": preferred_plugin, "status": "denied", "error": "execution_gate_denied"})
                return None
            if not await meter.consume_tool_call():
                return self._unavailable(
                    started,
                    capability,
                    preferred_plugin,
                    "Execution budget exhausted before plugin execution.",
                    attempts,
                )

            plugin_started = time.perf_counter()
            try:
                plugin_result = await get_plugin_service().execute_plugin(
                    preferred_plugin,
                    parameters=self._plugin_parameters(
                        decision.intent,
                        query,
                        request,
                        mode,
                        resolved_context,
                    ),
                    **({
                        "runtime_context": request.context,
                        "execution_meter": meter,
                    } if decision.intent == "search.general" else {}),
                    user_id=request.context.user_id,
                    tenant_id=request.context.tenant_id,
                    session_id=request.context.session_id,
                    conversation_id=request.context.conversation_id,
                    correlation_id=request.context.correlation_id,
                    roles=list(request.context.roles or []),
                    permissions=list(request.context.permissions or []),
                    policy_decision_id=plan.policy_decision_id,
                    authorized_plan=plan,
                    allowed_capabilities=list(plan.allowed_capabilities),
                    forbidden_capabilities=list(decision.forbidden_capabilities),
                )
            except Exception as exc:
                # Runtime execution failure, not a policy grant or model answer.
                # Preserve cancellation (BaseException), never expose exception
                # text, and allow only the independently authorized fallback.
                logger.warning(
                    "direct_capability_plugin_execution_failed",
                    extra={
                        "correlation_id": request.context.correlation_id,
                        "intent": decision.intent,
                        "capability_id": preferred_plugin,
                        "error_type": type(exc).__name__,
                    },
                )
                attempts.append({
                    "type": "plugin",
                    "id": preferred_plugin,
                    "status": "failed",
                    "error": "plugin_execution_failed",
                    "latency_ms": (time.perf_counter() - plugin_started) * 1000.0,
                })
                return None
            payload = self._normalize_payload(plugin_result.result)
            plugin_ok = (
                plugin_result.status is ExecutionStatus.COMPLETED
                and self._payload_succeeded(decision.intent, payload)
                and self._matches_search_retrieval(payload, retrieval_options)
            )
            plugin_error = (
                plugin_result.error
                or payload.get("error")
                or payload.get("reason")
                or (
                    None
                    if plugin_ok
                    else "capability_returned_no_live_data"
                )
            )
            attempts.append(
                {
                    "type": "plugin",
                    "id": preferred_plugin,
                    "status": "success" if plugin_ok else "failed",
                    "error": plugin_error,
                    "latency_ms": (
                        time.perf_counter() - plugin_started
                    )
                    * 1000.0,
                }
            )
            if not plugin_ok:
                return None
            return self._success(
                started,
                decision.intent,
                query,
                payload,
                source="plugin",
                source_id=preferred_plugin,
                attempts=attempts,
            )

        if decision.intent == "system.resources":
            result = await run_tool()
            if result is not None:
                return result
            return self._unavailable(started, capability, tool_name, "Resource tool unavailable or unauthorized.", attempts)

        if decision.intent == "time.stopwatch":
            result = await run_plugin()
            if result is not None:
                return result
            reason = self._last_attempt_error(
                attempts,
                "Time Query stopwatch is not authorized or available for this chat.",
            )
            return self._unavailable(
                started,
                capability,
                preferred_plugin or "time-query",
                reason,
                attempts,
            )

        if decision.intent == "time.current":
            result = await run_plugin()
            if result is not None:
                return result
            # The policy may authorize the canonical time tool but not the
            # plugin (or plugin discovery may be unavailable). Never bypass
            # the plan: run_tool independently enforces tool eligibility,
            # action gates, and execution budget.
            result = await run_tool()
            if result is not None:
                return result
            reason = self._last_attempt_error(
                attempts,
                "Time Query is not authorized or available for this chat.",
            )
            return self._unavailable(
                started,
                capability,
                preferred_plugin or "time-query",
                reason,
                attempts,
            )

        # Search capabilities prefer the production web_search tool because it
        # carries the AuthorizedExecutionPlan and scoped runtime identity into
        # InternetCapabilityService. The plugin remains an authorized fallback.
        result = await run_tool()
        if result is not None:
            return result

        fallback_denial = self._search_plugin_fallback_denial(
            decision.intent, retrieval_options, preferred_plugin,
            request.context, plan, meter, mode,
        )
        if fallback_denial is None:
            result = await run_plugin()
            if result is not None:
                return result
        elif preferred_plugin:
            attempts.append({
                "type": "plugin", "id": preferred_plugin,
                "status": "skipped", "error": fallback_denial,
            })

        target = tool_name or preferred_plugin or capability or "live capability"
        reason = self._last_attempt_error(
            attempts,
            f"{target} is not authorized or available for this chat.",
        )
        return self._unavailable(
            started,
            capability,
            target,
            reason,
            attempts,
        )

    @staticmethod
    def _matches_search_retrieval(payload: Dict[str, Any], options: Optional[SearchRetrievalOptions]) -> bool:
        """A successful adapter receipt must attest the requested mode."""
        return options is None or (
            payload.get("mode") == options.mode
            and payload.get("status") in ("ok", "degraded")
        )

    @staticmethod
    def _search_plugin_fallback_denial(
        intent: str, retrieval_options: Any, plugin_id: Optional[str] = None,
        runtime_context: Any = None, plan: Any = None, meter: Any = None,
        mode: Optional[str] = None,
    ) -> Optional[str]:
        """Permit general fallback only on the original governed execution."""
        if intent != "search.general":
            return "restricted_search_fallback_unverified" if retrieval_options is not None else None
        if retrieval_options is not None and retrieval_options.mode != "general":
            return "advanced_search_fallback_unverified"
        if (
            plugin_id != "intelligent-search"
            or mode not in (None, "general")
            or runtime_context is None or plan is None or meter is None
            or not runtime_context.is_runtime_model_plan_authorized(plan, meter)
        ):
            return "search_fallback_execution_meter_unverified"
        if meter.exhausted or meter.external_requests >= meter.budget.max_external_requests:
            return "search_fallback_external_budget_exhausted"
        return None

    @staticmethod
    def _latest_user_text(request: ChatExecutionRequest) -> str:
        effective = (request.metadata or {}).get("clarification_effective_query")
        if isinstance(effective, str) and effective.strip():
            return effective.strip()
        for message in reversed(request.messages):
            if str(message.get("role") or "").lower() == "user":
                return str(message.get("content") or "").strip()
        return ""

    @staticmethod
    def _normalize_payload(value: Any) -> Dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        return {"value": value}

    @staticmethod
    def _payload_succeeded(intent: str, payload: Dict[str, Any]) -> bool:
        if str(payload.get("status") or "").lower() in {"error", "failed"}:
            return False
        if payload.get("error"):
            return False

        if intent == "system.resources":
            return isinstance(payload.get("memory"), dict) and bool(payload["memory"].get("available"))

        if intent == "time.stopwatch":
            return isinstance(payload.get("stopwatch"), dict)

        if intent == "time.current":
            return any(
                payload.get(key) not in (None, "")
                for key in ("value", "formatted", "time", "iso")
            )

        if intent == "search.general":
            extracted = payload.get("extractedData")
            if isinstance(extracted, dict) and any(
                value not in (None, "", [], {})
                for value in extracted.values()
            ):
                return True
            # An empty source object or a URL without article evidence must
            # not be represented to consumers as a successful live search.
            return any(
                isinstance(item, dict)
                and str(item.get("url") or "").startswith(("https://", "http://"))
                and bool(str(
                    item.get("snippet")
                    or item.get("content")
                    or ""
                ).strip())
                for key in ("results", "sources")
                for item in (payload.get(key) or [])
            )

        if intent == "search.weather":
            return bool(DirectCapabilityExecutor._weather_observation(payload))

        return bool(payload)

    @staticmethod
    def _weather_observation(payload: Dict[str, Any]) -> Optional[str]:
        """Only meteorological measurements count as live weather evidence.

        Generic search excerpts, city encyclopedias and organization names
        cannot establish current weather. Preserve provider provenance in the
        surrounding capability result rather than claiming a verified forecast.
        """
        fields = ("temperature", "temp", "temperature_c", "temperature_f",
                  "conditions", "condition", "humidity", "wind_speed",
                  "precipitation", "forecast", "high", "low")
        containers = [payload.get("extractedData"), payload.get("weather"),
                      payload.get("current"), payload.get("observation")]
        for candidate in containers:
            if not isinstance(candidate, dict):
                continue
            present = [
                f"{key}: {candidate[key]}"
                for key in fields
                if candidate.get(key) not in (None, "", [], {})
            ]
            if present and any(
                candidate.get(key) not in (None, "", [], {})
                for key in ("temperature", "temp", "temperature_c",
                            "temperature_f", "conditions", "condition",
                            "forecast")
            ):
                qualifiers = [
                    f"{key}: {candidate[key]}"
                    for key in ("location", "city", "observed_at", "timestamp",
                                "valid_time", "updated_at", "date")
                    if candidate.get(key) not in (None, "", [], {})
                ]
                return ", ".join((qualifiers + present)[:10])
        return None

    def _success(
        self,
        started: float,
        intent: str,
        query: str,
        payload: Dict[str, Any],
        *,
        source: str,
        source_id: str,
        attempts: List[Dict[str, Any]],
    ) -> DirectCapabilityResult:
        text = self._render(intent, query, payload)
        # The canonical acquisition source records own response provenance.
        # Ranked passages and discovery previews cannot create source records.
        sources = [
            item for item in list(payload.get("sources") or []) if isinstance(item, dict)
        ]
        citations = [
            item
            for item in list(payload.get("citations") or [])
            if isinstance(item, dict)
        ]
        degraded = bool(
            payload.get("status") in {"error", "degraded"}
            or (payload.get("metadata") or {}).get("degraded")
        )
        return DirectCapabilityResult(
            handled=True,
            text=text,
            success=bool(text),
            degraded=degraded,
            source=source,
            source_id=source_id,
            payload=payload,
            sources=sources,
            citations=citations,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            attempts=attempts,
        )

    def _unavailable(
        self,
        started: float,
        capability: str,
        target: str,
        reason: str,
        attempts: List[Dict[str, Any]],
    ) -> DirectCapabilityResult:
        capability_label = capability or "live data"
        target_label = target or "the required capability"
        denial = any(a.get("error") in {"not_in_authorized_plan", "execution_gate_denied"} for a in attempts)
        execution_failed = any(a.get("status") == "failed" for a in attempts)
        if execution_failed:
            message = "The live data provider failed or returned no usable result."
            next_action = "inspect_provider_attempts"
        elif denial:
            message = "The live capability was not authorized for this request."
            next_action = "inspect_authorized_execution_plan"
        else:
            message = "No executable live capability is configured for this request."
            next_action = "inspect_capability_registration"
        text = f"I couldn't retrieve live information: {message} Required capability: {capability_label}."
        return DirectCapabilityResult(
            handled=True,
            text=text,
            success=False,
            degraded=True,
            source="capability_unavailable",
            source_id=target_label,
            error=reason,
            payload={
                "status": "unavailable",
                "required_capability": capability_label,
                "target": target_label,
                "next_action": next_action,
            },
            latency_ms=(time.perf_counter() - started) * 1000.0,
            attempts=attempts,
        )

    @staticmethod
    def _last_attempt_error(
        attempts: List[Dict[str, Any]],
        default: str,
    ) -> str:
        for attempt in reversed(attempts):
            error = str(attempt.get("error") or "").strip()
            if error:
                return error
        return default

    @staticmethod
    def _weather_query_with_location(
        query: str, metadata: Dict[str, Any]
    ) -> Optional[str]:
        """Resolve weather location without silently inferring private geography.

        Explicit place names in the user query take precedence over an
        authorized selected/profile location. If neither exists, the DIRECT
        executor asks one targeted question before making an internet call.
        """
        explicit = re.search(
            r"\b(?:weather(?:\s+like)?|forecast|temperature)"
            r"(?:\s+(?:today|tomorrow|tonight|right\s+now|this\s+(?:morning|afternoon|evening)))?"
            r"\s+(?:in|for|at)\s+"
            r"(?P<place>[A-Za-z][A-Za-z0-9 ,.'-]{0,110})",
            query,
            flags=re.IGNORECASE,
        )
        if not explicit:
            explicit = re.search(
                r"\b(?:in|for)\s+(?P<place>[A-Za-z][A-Za-z0-9 ,.'-]{0,110})"
                r"\s+(?:weather|forecast)\b",
                query,
                flags=re.IGNORECASE,
            )
        if explicit:
            place = explicit.group("place").strip(" ?!. ,")
            if place:
                return query

        context = dict(metadata or {})
        pending = context.get("pending_clarification")
        if isinstance(pending, dict) and pending.get("missing_requirement") == "weather_location":
            candidate = query.strip(" ?!. ,")
            if re.fullmatch(r"[A-Za-z][A-Za-z .,'-]{1,119}", candidate):
                return f"What's the weather in {candidate}?"
        location = context.get("weather_location")
        if not isinstance(location, str) or not location.strip():
            source = context.get("location_source")
            if source in {"user_selected", "user_profile", "device_with_consent"}:
                location = context.get("location") or context.get("city")
            else:
                location = None
        if isinstance(location, str):
            location = location.strip()
            if location and len(location) <= 120:
                return f"{query.rstrip(' ?!.')} in {location}?"
        return None

    @staticmethod
    def _tool_parameters(
        query: str, mode: Optional[str],
        retrieval_options: Optional[SearchRetrievalOptions] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"query": query}
        if mode:
            params["mode"] = mode
        if retrieval_options is not None:
            params.update(retrieval_options.tool_parameters())
        return params

    def _plugin_parameters(
        self,
        intent: str,
        query: str,
        request: ChatExecutionRequest,
        mode: Optional[str],
        resolved_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if intent == "time.stopwatch":
            q_lower = " ".join(str(query or "").casefold().split())
            if re.search(r"\bpause\b", q_lower):
                sw_action = "pause"
            elif re.search(r"\b(?:resume|continue)\b", q_lower):
                sw_action = "resume"
            elif re.search(r"\b(?:reset|clear)\b", q_lower):
                sw_action = "reset"
            elif re.search(r"\bstop\s+(?:the\s+|my\s+|our\s+)?(?:stop\s*watch|stop\s*clock|it)\b", q_lower):
                sw_action = "stop"
            elif re.search(r"\b(?:start|begin|run)\b", q_lower):
                sw_action = "start"
            else:
                sw_action = "status"
            return {
                "mode": "stopwatch",
                "action": sw_action,
                "context": dict(request.metadata or {}),
            }

        if intent == "time.current":
            is_date_query = bool(re.search(r"\bdate\b", query, re.IGNORECASE))
            location = self._extract_time_location(query)
            if location:
                return {
                    "mode": "world_time",
                    "query": location,
                    "context": dict(request.metadata or {}),
                }

            from ai_karen_engine.core.runtime.location_context import resolve_location
            selected_timezone = resolve_location(
                request.metadata, resolved_context, kind="time"
            )
            timezone_name = selected_timezone.value if selected_timezone else None
            params: Dict[str, Any] = {
                "mode": "date" if is_date_query else "time",
                "context": dict(request.metadata or {}),
            }
            if timezone_name:
                params["timezone"] = timezone_name
            return params

        if intent == "search.general":
            options = getattr(request, "search_retrieval_options", None)
            return {
                "query": query,
                "mode": "general",
                "context": options.tool_parameters() if options is not None else {},
            }

        params = {
            "query": query,
            "context": dict(request.metadata or {}),
        }
        if mode:
            params["mode"] = mode
        return params

    @staticmethod
    def _extract_time_location(query: str) -> Optional[str]:
        patterns = (
            r"^what\s+time\s+is\s+it(?:\s+right\s+now)?\s+(?:in|for)\s+(.+?)[?!.]*$",
            r"^what(?:'s|s|\s+is)\s+the\s+(?:current\s+)?time\s+(?:in|for)\s+(.+?)[?!.]*$",
            r"^(?:current\s+time|time\s+now)\s+(?:in|for)\s+(.+?)[?!.]*$",
            r"^timezone\s+(?:in|for|of)\s+(.+?)[?!.]*$",
            r"^time\s+in\s+(.+?)[?!.]*$",
            r"^(?:please\s+)?(?:(?:can|could|would)\s+you\s+(?:please\s+)?)?tell\s+me\s+(?:what\s+time\s+it\s+is|what\s+time\s+is\s+it|the\s+(?:current\s+)?time)\s+(?:in|for)\s+(.+?)[?!.]*$",
        )
        for pattern in patterns:
            match = re.search(pattern, query, flags=re.IGNORECASE)
            if match:
                location = re.sub(
                    r"[,;:]?\s*right\s+now$",
                    "",
                    match.group(1),
                    flags=re.IGNORECASE,
                ).strip(" ,")
                if location:
                    return location
        return None

    @staticmethod
    def _metadata_timezone(metadata: Dict[str, Any]) -> Optional[str]:
        for key in ("timezone", "user_timezone", "local_timezone"):
            value = str((metadata or {}).get(key) or "").strip()
            if value:
                return value
        return None

    def _render(self, intent: str, query: str, payload: Dict[str, Any]) -> str:
        if intent == "system.resources":
            requested = (
                "vram" if re.search(r"\bvram\b", query, re.I)
                else "disk" if re.search(r"\bdisk\b", query, re.I)
                else "memory"
            )
            metric = payload.get(requested)
            if not isinstance(metric, dict) or not metric.get("available"):
                return f"Current {requested.upper() if requested == 'vram' else requested} availability could not be measured."
            available = metric.get("available_bytes")
            total = metric.get("total_bytes")
            if not isinstance(available, (int, float)) or isinstance(available, bool):
                return "Resource snapshot did not report available capacity."
            remaining_gib = available / (1024 ** 3)
            if isinstance(total, (int, float)) and not isinstance(total, bool):
                return f"Available {requested}: {remaining_gib:.2f} GiB of {total / (1024 ** 3):.2f} GiB."
            return f"Available {requested}: {remaining_gib:.2f} GiB."
        if intent == "time.stopwatch":
            sw = payload.get("stopwatch")
            if isinstance(sw, dict):
                elapsed_ms = int(sw.get("elapsed_ms") or 0)
                total_secs = elapsed_ms // 1000
                mins, secs = divmod(total_secs, 60)
                hrs, mins = divmod(mins, 60)
                centis = (elapsed_ms % 1000) // 10
                formatted = (
                    f"{hrs:02d}:{mins:02d}:{secs:02d}.{centis:02d}"
                    if hrs
                    else f"{mins:02d}:{secs:02d}.{centis:02d}"
                )
                running = bool(sw.get("running"))
                paused = bool(sw.get("paused"))
                if running and not paused:
                    state_label = "running"
                elif paused:
                    state_label = "paused"
                else:
                    state_label = "ready"
                return (
                    f"Stopwatch is {state_label} ({formatted}). "
                    "Use the interactive stopwatch card below to start, pause, stop, reset, or pin it to the side."
                )

        if intent == "time.current":
            if payload.get("mode") == "date":
                date_value = payload.get("date") or payload.get("value")
                if date_value:
                    timezone_label = payload.get("resolved_timezone") or payload.get("timezone")
                    if timezone_label:
                        return f"The current date in {timezone_label} is {date_value}."
                    return f"The current date is {date_value}."
            value = (
                payload.get("value")
                or payload.get("formatted")
                or payload.get("time")
                or payload.get("iso")
            )
            label = (
                payload.get("label")
                or payload.get("query_location")
                or payload.get("resolved_timezone")
                or payload.get("timezone")
            )
            if value:
                if label:
                    return f"The current time in {label} is {value}."
                return f"The current time is {value}."

        if intent == "search.weather":
            observation = self._weather_observation(payload)
            return (
                observation
                if observation
                else "Live weather measurements are unavailable from the configured providers."
            )

        if intent == "search.general":
            # Weather is observation-only above; generic search excerpts must
            # never be rendered as a current measurement.
            extracted = payload.get("extractedData")
            if isinstance(extracted, dict) and extracted:
                compact = ", ".join(
                    f"{key}: {value}"
                    for key, value in list(extracted.items())[:8]
                    if value not in (None, "", [], {})
                )
                if compact:
                    return compact

            results = [
                item for item in list(payload.get("sources") or [])
                if isinstance(item, dict)
            ]
            passages = []
            for item in results:
                if len(passages) >= 3:
                    break
                excerpt = str(item.get("snippet") or item.get("content") or "").strip()[:400]
                source_url = str(item.get("url") or "").strip()
                if not excerpt or not source_url.startswith(("https://", "http://")):
                    continue
                headline = str(item.get("title") or item.get("headline") or "").strip()[:200]
                published = str(
                    item.get("published_at")
                    or item.get("published")
                    or item.get("publication_date")
                    or item.get("publishedAt")
                    or item.get("publishedDate")
                    or ""
                ).strip()[:80]
                details = []
                if headline:
                    details.append(f"Headline: {headline}")
                if published:
                    details.append(f"Published (provider-reported): {published}")
                details.extend((excerpt, f"Source: {source_url}"))
                passages.append("\n".join(details))
            if passages:
                return "Retrieved evidence (not a synthesized answer):" + "\n\n" + "\n\n".join(passages)

            summary = str(payload.get("summary") or "").strip()
            if summary:
                return summary

        value = payload.get("value")
        if value not in (None, ""):
            return str(value)

        summary = str(payload.get("summary") or "").strip()
        if summary:
            return summary

        return (
            f"I ran the live capability for '{query}', but it returned no "
            "user-readable result."
        )


_direct_capability_executor: Optional[DirectCapabilityExecutor] = None


def get_direct_capability_executor() -> DirectCapabilityExecutor:
    global _direct_capability_executor
    if _direct_capability_executor is None:
        _direct_capability_executor = DirectCapabilityExecutor()
    return _direct_capability_executor
