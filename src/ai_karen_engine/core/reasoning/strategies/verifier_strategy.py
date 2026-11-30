"""Core verification strategy with explicit unverified disposition.

A ReasoningRequest contains an objective and evidence, not a generated
candidate answer. Soft Reasoning's heuristic response scorer is not an
entailment verifier and cannot certify this pre-generation request.
"""

from __future__ import annotations

from typing import Any, List

from ai_karen_engine.core.reasoning.contracts import (
    ReasoningAssessment,
    ReasoningBudget,
    ReasoningDisposition,
    ReasoningEvidence,
    ReasoningResult,
    ReasoningStatus,
)
from ai_karen_engine.core.reasoning.strategy import ReasoningStrategyEngine
from ai_karen_engine.core.runtime.contracts import ExecutionContext


class Verifier(ReasoningStrategyEngine):
    """Report the absence of an authorized claim-verification operation."""

    strategy_id = "verify"
    version = "v2"
    capabilities = ["verification"]
    required_inputs = ["objective", "evidence"]
    supports_model_calls = False
    supports_tools = False
    expected_cost = "low"
    max_steps = 1
    output_contract = {
        "contradictions": True,
        "verification": True,
    }
    determinism = "deterministic"

    async def execute(
        self,
        request: Any,
        context: ExecutionContext,
        evidence: List[ReasoningEvidence],
        budget: ReasoningBudget,
    ) -> ReasoningResult:
        # Do not substitute the user's objective, untrusted metadata or the
        # evidence list for a generated response. A future semantic verifier
        # must have its own explicitly authorized, candidate-bound execution.
        reason = "claim_verification_not_established"
        return ReasoningResult(
            reasoning_id="",
            disposition=ReasoningDisposition.ABSTAIN.value,
            conclusion="Claim verification has not been established.",
            hypotheses=[],
            evidence=list(evidence),
            assumptions=[],
            unknowns=[reason],
            contradictions=[],
            assessment=ReasoningAssessment(uncertainty_reasons=[reason]),
            evidence_needs=[],
            suggested_next_actions=[],
            status=ReasoningStatus.ABSTAINED.value,
            diagnostics={
                "strategy": self.strategy_id,
                "passed": False,
                "independent_verification_proven": False,
                "reason": reason,
                "model_calls": 0,
                "tool_requests": 0,
            },
        )
