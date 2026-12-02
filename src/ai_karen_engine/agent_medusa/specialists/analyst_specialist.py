from typing import Any, Dict, Optional
import json
import logging
from .specialist_base import SpecialistBase
from ..contracts.subagent_contract import SubagentContract, AgentCapability
from ..contracts.specialist_execution import SpecialistExecutionContext
from ..specialists.bridges import GenerationBridge

logger = logging.getLogger(__name__)

def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("analyst_response_duplicate_key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise ValueError("analyst_response_invalid_json_constant")


class AnalystSpecialist(SpecialistBase):
    """The Analyst: specialized in parsing intent and structuring data.

    PromptRuntime owns the versioned Analyst contract and final assembly.
    Model work flows through GenerationBridge without inline fallback.
    """

    PROMPT_CONTRACT_ID = "karen.agent.analyst.intent"
    PROMPT_VERSION = "v1.0.0"

    def __init__(self):
        contract = SubagentContract(
            agent_id="analyst",
            role="Specialist in query analysis, intent detection, and structuring raw inputs",
            capabilities=[AgentCapability.REASONING]
        )
        super().__init__(contract)

    async def _process(
        self,
        input_data: Dict[str, Any],
        context: Dict[str, Any],
        execution: Optional[SpecialistExecutionContext] = None,
    ) -> Dict[str, Any]:
        query = input_data.get("query", "")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("analyst_query_required")
        self.logger.info("medusa_analyst_processing_query")

        messages = [{"role": "user", "content": query}]

        bridge = GenerationBridge()
        try:
            full_response = await bridge.invoke(
                request_id=execution.trajectory_id if execution else "analyst",
                correlation_id=execution.correlation_id if execution else "analyst",
                messages=messages,
                prompt_contract_id=self.PROMPT_CONTRACT_ID,
                prompt_version=self.PROMPT_VERSION,
                policy_decision_id=execution.policy_decision_id if execution else None,
                provider_constraints=getattr(execution.authorized_plan, "provider_constraints", {}) if execution else None,
                model_constraints=getattr(execution.authorized_plan, "model_constraints", {}) if execution else None,
                execution=execution,
            )

            if not isinstance(full_response, str) or not full_response.strip():
                raise ValueError("analyst_response_missing_json")
            result = json.loads(
                full_response,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("intent"), str)
                or not result["intent"].strip()
                or not isinstance(result.get("key_terms"), list)
                or not all(isinstance(term, str) for term in result["key_terms"])
                or type(result.get("requires_research")) is not bool
            ):
                raise ValueError("analyst_response_invalid_schema")
            return {
                "intent": result["intent"],
                "structured_query": {"raw": query, "key_terms": result["key_terms"]},
                "suggested_next_specialist": (
                    "researcher" if result["requires_research"] else None
                ),
            }
        except Exception as exc:
            self.logger.warning(
                "medusa_analyst_analysis_failed",
                extra={"error_type": type(exc).__name__},
            )
            # Preserve permission/budget/receipt errors for the coordinator.
            # Invalid model output is a failed step, not a guessed intent.
            raise
