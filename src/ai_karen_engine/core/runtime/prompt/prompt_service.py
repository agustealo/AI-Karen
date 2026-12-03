"""PromptRuntime service.

Coordinates prompt assembly, versioning, token budgeting, validation, and the
canonical normalization of trusted runtime context.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Dict, List, Optional

from ai_karen_engine.core.runtime.prompt.persona_contract import PersonaAssemblyPolicy
from ai_karen_engine.core.runtime.prompt.prompt_assembler import PromptAssembler
from ai_karen_engine.core.runtime.prompt.prompt_contract import (
    PromptAssemblyRequest,
    PromptAssemblyResult,
    PromptDefinition,
    PromptLifecycleStatus,
)
from ai_karen_engine.core.runtime.prompt.prompt_registry import (
    PromptNotFoundError,
    PromptRegistry,
    TokenEstimate,
    TokenEstimateError,
    get_prompt_registry,
)
from ai_karen_engine.core.runtime.prompt.truncation_policy import (
    HierarchicalTruncationPolicy,
)

logger = logging.getLogger("kari.runtime.prompt.service")


class PromptRuntimeService:
    """Canonical service for final prompt preparation.

    Domain owners supply already-authorized/ranked inputs. PromptRuntime owns
    cross-section token pressure, omission provenance, persona presentation
    boundaries, and final serialization.
    """

    def __init__(
        self,
        registry: Optional[PromptRegistry] = None,
        truncation_policy: Optional[HierarchicalTruncationPolicy] = None,
    ) -> None:
        self.registry = registry or get_prompt_registry()
        self.assembler = PromptAssembler(self.registry)
        self.truncation_policy = truncation_policy or HierarchicalTruncationPolicy()
        self.persona_policy = PersonaAssemblyPolicy()

    async def assemble_prompt(
        self,
        request: PromptAssemblyRequest,
        enforce_budget: bool = True,
        validate_schema: bool = True,
        *,
        require_registered: bool = False,
    ) -> PromptAssemblyResult:
        """Assemble a prompt from trusted runtime inputs."""
        working_request = copy.deepcopy(request)
        prompt_definition = None
        if require_registered:
            prompt_definition = self.require_active_prompt_definition(
                working_request.prompt_id, working_request.prompt_version
            )
        elif working_request.prompt_id:
            try:
                prompt_definition = self.registry.get_prompt(
                    working_request.prompt_id,
                    working_request.prompt_version,
                )
            except PromptNotFoundError:
                logger.warning(
                    "Prompt %s not found; using explicit assembly request",
                    working_request.prompt_id,
                )

        def estimate(candidate: PromptAssemblyRequest) -> TokenEstimate:
            snapshot = self.assembler.assemble_snapshot(candidate, prompt_definition)
            return self._account_for_assembled_messages(
                candidate, prompt_definition, snapshot.messages,
            )

        try:
            initial_estimate = estimate(working_request)
        except TokenEstimateError:
            logger.exception("Prompt token estimation failed")
            raise

        truncation_events = []
        if enforce_budget and initial_estimate.total_tokens > working_request.token_budget:
            truncation_events = self.truncation_policy.enforce(
                working_request,
                estimate,
            )

        assembly_result = await self.assembler.assemble_prompt(
            working_request,
            prompt_definition,
        )
        final_estimate = self._account_for_assembled_messages(
            working_request, prompt_definition, assembly_result.messages,
        )
        if final_estimate.total_tokens > working_request.token_budget:
            logger.warning(
                "Prompt remains above budget after protected-section enforcement: %s > %s",
                final_estimate.total_tokens,
                working_request.token_budget,
            )
        assembly_result.token_estimate = final_estimate.total_tokens
        assembly_result.truncation_events = truncation_events
        assembly_result.metadata.setdefault("context_policy", {})
        assembly_result.metadata["context_policy"].update(
            {
                "initial_tokens": initial_estimate.total_tokens,
                "final_tokens": final_estimate.total_tokens,
                "token_budget": working_request.token_budget,
                "truncation_count": len(truncation_events),
                "over_budget": final_estimate.total_tokens > working_request.token_budget,
                "policy": "hierarchical_prompt_truncation",
            }
        )
        assembly_result.metadata["consumer_token_telemetry"] = {
            "estimated_input_tokens": final_estimate.total_tokens,
            "token_budget": working_request.token_budget,
            "breakdown": {
                "system": final_estimate.system_tokens,
                "memory": final_estimate.memory_tokens,
                "tools": final_estimate.tool_tokens,
                "messages": final_estimate.message_tokens,
                "overhead": final_estimate.overhead_tokens,
            },
            "context_policy": dict(assembly_result.metadata["context_policy"]),
            "source": "prompt_runtime_estimate",
            "assembled_shape": self._observed_assembly_shape(
                assembly_result.messages, len(working_request.messages),
            ),
        }

        if validate_schema and prompt_definition and prompt_definition.output_schema:
            validation_result = self.registry.validate_output_schema(
                prompt_definition.prompt_id,
                assembly_result.messages,
                prompt_definition.version,
            )
            if not validation_result["valid"]:
                logger.warning(
                    "Output schema validation failed for %s: %s",
                    prompt_definition.prompt_id,
                    validation_result["errors"],
                )

        return assembly_result

    @staticmethod
    def _observed_assembly_shape(
        messages: List[Dict[str, Any]], request_count: int,
    ) -> Optional[Dict[str, int]]:
        """Count final assembly content, not provider tokens or wire bytes.

        The assembler appends the (possibly truncated) request sequence last.
        Only its generated prefix can identify the fixed conversation contract.
        Never derive authority from a request-supplied source label.
        """
        if not 0 <= request_count <= len(messages) <= 4096:
            return None
        if any(not isinstance(m, dict) or type(m.get("content")) is not str
               for m in messages):
            return None
        prefix_count = len(messages) - request_count
        prefix = messages[:prefix_count]
        fixed = [m for m in prefix if
                 m.get("source") == "evidence_first_conversation_contract"]
        if len(fixed) != 1:
            return None
        total = sum(len(m["content"]) for m in messages)
        if total > 100_000_000:
            return None
        fixed_chars = len(fixed[0]["content"])
        request_chars = sum(len(m["content"]) for m in messages[prefix_count:])
        return {
            "messages": len(messages),
            "prefix_messages": prefix_count,
            "request_messages": request_count,
            "content_chars": total,
            "fixed_contract_chars": fixed_chars,
            "other_prefix_chars": total - fixed_chars - request_chars,
            "request_chars": request_chars,
        }

    def _account_for_assembled_messages(
        self,
        request: PromptAssemblyRequest,
        definition: Optional[PromptDefinition],
        messages: List[Dict[str, Any]],
    ) -> TokenEstimate:
        """Retain conservative request estimates and cover rendered overhead.

        Both estimates are heuristic unless a provider tokenizer is installed.
        The larger estimate is a budget floor, not measured provider usage.
        """
        estimate = self.registry.estimate_tokens(request, definition=definition)
        assembled_tokens = self.registry.estimate_assembled_messages(messages)
        additional_tokens = max(0, assembled_tokens - estimate.total_tokens)
        estimate.overhead_tokens += additional_tokens
        estimate.total_tokens += additional_tokens
        return estimate

    def build_request_from_runtime_context(
        self,
        *,
        messages: List[Dict[str, Any]],
        request_context: Optional[Dict[str, Any]] = None,
        integrated_context: Optional[Dict[str, Any]] = None,
        persona: Optional[Dict[str, Any]] = None,
        profile: Optional[Dict[str, Any]] = None,
        workflow_context: Optional[Dict[str, Any]] = None,
        cortex_intent: Optional[Dict[str, Any]] = None,
        token_budget: Any = 4096,
        prompt_id: Optional[str] = None,
        prompt_version: Optional[str] = None,
    ) -> PromptAssemblyRequest:
        """Normalize trusted runtime context into the canonical prompt contract.

        Domain owners retain ranking authority. Persona is normalized here as a
        presentation-only overlay. This method does not score, authorize, route,
        or invent context.
        """
        request_context = dict(request_context or {})
        integrated_context = dict(integrated_context or {})
        profile_payload = dict(profile or {})
        persona_result = self.persona_policy.sanitize_persona(persona or {})

        for key in ("user_facts", "project_facts"):
            items = self._normalize_context_items(request_context.get(key), source=key)
            if items:
                profile_payload[key] = items

        memory_items: List[Dict[str, Any]] = []
        for key in ("episodic_items", "semantic_long_term_items", "recalled_items"):
            memory_items.extend(
                self._normalize_context_items(request_context.get(key), source=key)
            )
        memory_items.extend(
            self._normalize_context_items(integrated_context.get("memories"), source="memory")
        )
        memory_items.extend(
            self._normalize_context_items(integrated_context.get("recall"), source="recall")
        )
        memory_items = self._dedupe_context_items(memory_items)
        continuity_items: List[Dict[str, Any]] = []
        for key in ("continuity", "next_needs", "proactive_continuity"):
            continuity_items.extend(
                self._normalize_context_items(
                    integrated_context.get(key),
                    source=key,
                )
            )
        continuity_items = self._dedupe_context_items(continuity_items)

        instruction_lines = self._instruction_lines(integrated_context.get("instructions"))

        return PromptAssemblyRequest(
            system_instructions="\n".join(instruction_lines),
            persona=persona_result.data,
            profile=profile_payload,
            memory_items=memory_items,
            continuity_items=continuity_items,
            cortex_intent=dict(cortex_intent or {}),
            workflow_context=dict(workflow_context or {}),
            token_budget=self._normalize_token_budget(token_budget),
            messages=[dict(message) for message in messages],
            prompt_id=prompt_id,
            prompt_version=prompt_version,
        )

    def render_text_prompt(self, messages: List[Dict[str, Any]]) -> str:
        """Render canonical assembled messages for plain-text provider transports."""
        return self.assembler.render_text_prompt(messages)

    @staticmethod
    def _normalize_context_items(value: Any, *, source: str) -> List[Dict[str, Any]]:
        if not isinstance(value, list):
            return []
        normalized: List[Dict[str, Any]] = []
        for index, item in enumerate(value):
            if isinstance(item, dict):
                content = str(item.get("content") or item.get("text") or "").strip()
                if not content:
                    continue
                normalized_item = dict(item)
                normalized_item.setdefault("id", f"{source}-{index}")
                normalized_item.setdefault("source", source)
                normalized_item["content"] = content
                normalized.append(normalized_item)
            elif item is not None:
                content = str(item).strip()
                if content:
                    normalized.append(
                        {"id": f"{source}-{index}", "source": source, "content": content}
                    )
        return normalized

    @staticmethod
    def _dedupe_context_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen: set[tuple[str, str]] = set()
        deduped: List[Dict[str, Any]] = []
        for item in items:
            key = (str(item.get("id") or ""), str(item.get("content") or "").strip())
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    @staticmethod
    def _normalize_token_budget(value: Any, default: int = 4096) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, parsed)

    @staticmethod
    def _instruction_lines(value: Any) -> List[str]:
        if not isinstance(value, list):
            return []
        lines: List[str] = []
        for item in value:
            if isinstance(item, dict):
                content = str(item.get("content") or item.get("text") or "").strip()
            else:
                content = str(item or "").strip()
            if content and content not in lines:
                lines.append(content)
        return lines

    def require_active_prompt_definition(
        self, prompt_id: Optional[str], version: Optional[str]
    ) -> PromptDefinition:
        """Resolve an explicit active, nonempty contract without fallback."""
        if not prompt_id or not version:
            raise PromptNotFoundError("explicit_versioned_prompt_required")
        definition = self.registry.get_prompt(prompt_id, version)
        if (
            definition.status != PromptLifecycleStatus.ACTIVE
            or not definition.system_instructions.strip()
        ):
            raise PromptNotFoundError("active_nonempty_prompt_required")
        return definition

    def get_prompt_definition(
        self,
        prompt_id: str,
        version: Optional[str] = None,
    ) -> PromptDefinition:
        return self.registry.get_prompt(prompt_id, version)

    def register_prompt_definition(self, prompt: PromptDefinition) -> PromptDefinition:
        return self.registry.register_prompt(prompt)

    def list_prompt_definitions(self) -> List[PromptDefinition]:
        return self.registry.list_prompts()

    def get_prompt_provenance(
        self,
        prompt_id: str,
        version: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.registry.get_prompt_provenance(prompt_id, version)

    def validate_output(
        self,
        prompt_id: str,
        output: Any,
        version: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.registry.validate_output_schema(prompt_id, output, version)

    def estimate_tokens(self, request: PromptAssemblyRequest) -> TokenEstimate:
        """Estimate request fields only; assembly reports the rendered budget floor."""
        return self.registry.estimate_tokens(request)


_prompt_runtime_service: Optional[PromptRuntimeService] = None


def get_prompt_runtime_service() -> PromptRuntimeService:
    """Return the process-local PromptRuntime service facade.

    The service is stateless for request execution aside from the canonical
    prompt registry cache. Runtime remains the orchestration authority.
    """
    global _prompt_runtime_service
    if _prompt_runtime_service is None:
        _prompt_runtime_service = PromptRuntimeService()
    return _prompt_runtime_service
