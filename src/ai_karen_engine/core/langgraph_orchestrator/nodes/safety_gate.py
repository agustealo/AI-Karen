import logging
from typing import Any, Optional

from ai_karen_engine.core.memory.profile_synthesis.profile_manager import (
    ProfileManager,
    Guardrails,
)
from ai_karen_engine.middleware.content_safety_checker import ContentSafetyChecker
from ..contracts.orchestration_state import LangGraphOrchestrationState

logger = logging.getLogger(__name__)


class SafetyGateNode:
    """Safety and guardrails gate.

    The compatibility DistilBERT service never shipped a safety classifier
    (its ``filter_safety`` truthfully reports ``model_unavailable``), which
    made this gate fail closed for every orchestrated execution regardless of
    content. The gate now consumes the single implemented content-safety
    authority: the canonical rule-based ``ContentSafetyChecker`` owned by the
    middleware. The rules are deterministic, bounded and offline; HIGH/CRITICAL
    risk matches still fail closed, an evaluation error still fails closed, and
    the guardrails shortcut (``content_filtering`` disabled on the active
    profile) still bypasses rule evaluation.
    """

    def __init__(self, profile_manager=None):
        self._profile_manager = profile_manager or ProfileManager()
        self._safety_checker: Optional[ContentSafetyChecker] = None

    def _ensure_safety_checker(self) -> ContentSafetyChecker:
        """Lazy instantiate the canonical rule-based checker."""
        if self._safety_checker is None:
            self._safety_checker = ContentSafetyChecker()
        return self._safety_checker

    async def __call__(
        self, state: LangGraphOrchestrationState
    ) -> LangGraphOrchestrationState:
        """Process safety checks"""
        logger.info("Safety gate processing")

        try:
            errors = state.setdefault("errors", [])
            warnings = state.setdefault("warnings", [])
            messages = state.get("messages", [])

            if not messages:
                state["safety_status"] = "safe"
                state["safety_evaluation"] = {"reason": "no_messages"}
                return state

            last_message = (
                messages[-1].content
                if hasattr(messages[-1], "content")
                else str(messages[-1])
            )

            profile = self._profile_manager.get_active_profile()
            guardrails: Optional[Guardrails] = getattr(profile, "guardrails", None)

            if guardrails and not guardrails.content_filtering:
                state["safety_status"] = "safe"
                state["safety_evaluation"] = {"reason": "guardrails_disabled"}
                return state

            checker = self._ensure_safety_checker()
            validation = checker.check_content_safety(str(last_message))
            violations = list(getattr(validation, "violations", ()) or ())
            matched = list(getattr(validation, "matched_patterns", ()) or ())
            risk_level = getattr(getattr(validation, "risk_level", None), "value", None)
            state["safety_evaluation"] = {
                "source": "canonical_content_safety_checker",
                "is_safe": bool(validation.is_safe),
                "confidence": float(getattr(validation, "confidence", 0.0) or 0.0),
                "risk_level": risk_level,
                "violations": violations,
                "matched_patterns": matched,
            }

            if validation.is_safe:
                state["safety_status"] = "safe"
                state["safety_flags"] = []
                if violations:
                    # Low/medium risk matches are recorded, not blocking.
                    warnings.append(
                        "Safety rules matched (non-blocking): "
                        + ", ".join(violations)
                    )
            else:
                flags = [str(item) for item in violations] or ["content_risk"]
                state["safety_status"] = "review_required"
                state["safety_flags"] = flags
                warnings.append(
                    "Safety rules flagged content for review: "
                    + ", ".join(str(item) for item in flags)
                )
                state["degraded_mode"] = True
                state.setdefault("degradation_reasons", []).append("safety_flag")

        except Exception as e:
            logger.error(f"Safety gate error: {e}")
            state["safety_status"] = "unsafe"
            state.setdefault("errors", []).append(f"Safety check error: {str(e)}")
            state["degraded_mode"] = True
            state.setdefault("degradation_reasons", []).append("safety_error")

        return state


async def safety_gate_node(
    state: LangGraphOrchestrationState,
    profile_manager=None,
) -> LangGraphOrchestrationState:
    """Convenience wrapper for SafetyGateNode"""
    node = SafetyGateNode(profile_manager)
    return await node(state)
