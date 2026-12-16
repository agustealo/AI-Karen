"""Non-executing CORTEX recommendations for instruction focus.

Consume the canonical Intelligence analysis; never classify user text again.
These recommendations are for qualification, not model-facing prompt selection.
The current interpretation cannot certify exhaustive behavioral coverage, even
when its primary intent is calibrated. Every result retains the full contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ai_karen_engine.core.intelligence.contracts import (
    IntelligenceAnalysisResult,
    IntelligenceSignal,
    SemanticInterpretation,
    SignalSourceType,
    SignalType,
    TaskAmbiguity,
)


class InstructionFocus(str, Enum):
    """Existing behavioral concerns, not prompt text or executable capabilities."""

    EVIDENCE = "evidence_grounding"
    TASK = "task_delivery_and_continuity"
    EXECUTION_TRUTH = "execution_truth"
    CONVERSATION = "conversational_presentation"


class InstructionSelectionReason(str, Enum):
    UNAVAILABLE = "analysis_unavailable"
    DEGRADED = "analysis_degraded"
    AMBIGUOUS = "interpretation_not_clear"
    MIXED = "multiple_or_conflicting_interpretations"
    UNCALIBRATED = "calibrated_intent_not_observed"
    PROVENANCE = "intent_provenance_unverified"
    UNSUPPORTED = "no_reviewed_focus_mapping"
    ADVISORY = "positive_focus_only_coverage_unproven"


@dataclass(frozen=True, slots=True)
class InstructionSelectionRecommendation:
    """Review-only positive focus. There is deliberately no omission grant."""

    reason: InstructionSelectionReason
    focus: tuple[InstructionFocus, ...] = ()

    @property
    def retain_full_contract(self) -> bool:
        return True

    @property
    def omission_candidates(self) -> tuple[InstructionFocus, ...]:
        return ()


# Project existing IntentPredictor labels onto concerns already present in the
# canonical conversation instruction. This is not a second intent taxonomy,
# keyword classifier, prompt registry or runtime selection table.
_FOCUS_BY_INTENT = {
    "information_seeking": (InstructionFocus.EVIDENCE,),
    "task_completion": (InstructionFocus.TASK, InstructionFocus.EXECUTION_TRUTH),
    "problem_solving": (InstructionFocus.TASK,),
    "creative_assistance": (InstructionFocus.TASK,),
    "decision_making": (InstructionFocus.EVIDENCE, InstructionFocus.TASK),
    "social_interaction": (InstructionFocus.CONVERSATION,),
}


def _observed_confidence(value: object) -> bool:
    # Reject bool, nonfinite/out-of-range numbers, and uncalibrated zero.
    return type(value) in (int, float) and 0 < value <= 1


def _nonempty_string(value: object) -> bool:
    return type(value) is str and bool(value.strip())


def recommend_instruction_selection(
    analysis: IntelligenceAnalysisResult | None,
) -> InstructionSelectionRecommendation:
    """Recommend emphasis without altering, authorizing or assembling a prompt.

    This callable consumes trusted in-process analysis in an offline
    qualification context. Structural consistency is not issuer attestation.
    A positive recommendation never proves secondary intents absent, nor does
    it authorize omission, tools, model calls, memory writes or disclosure.
    Do not populate its input from request metadata.
    """

    def retain(reason: InstructionSelectionReason) -> InstructionSelectionRecommendation:
        return InstructionSelectionRecommendation(reason)

    if type(analysis) is not IntelligenceAnalysisResult:
        return retain(InstructionSelectionReason.UNAVAILABLE)
    if analysis.degraded is not False:
        return retain(InstructionSelectionReason.DEGRADED)
    meaning = analysis.interpretation
    if type(meaning) is not SemanticInterpretation:
        return retain(InstructionSelectionReason.UNAVAILABLE)
    if meaning.ambiguity is not TaskAmbiguity.CLEAR:
        return retain(InstructionSelectionReason.AMBIGUOUS)
    # Candidate interpretations are alternatives, not an exhaustive list of
    # everything a turn means. Even one explicit alternative warrants review.
    if type(meaning.candidate_interpretations) is not tuple or meaning.candidate_interpretations:
        return retain(InstructionSelectionReason.MIXED)
    if not (
        _nonempty_string(meaning.intent_family)
        and _nonempty_string(analysis.intent)
        and meaning.intent_family == analysis.intent
    ):
        return retain(InstructionSelectionReason.MIXED)
    # IntelligenceRuntime only projects interpretation confidence from a
    # non-fallback calibrated intent prediction; raw similarity is not that.
    if not (
        _observed_confidence(meaning.confidence)
        and _observed_confidence(analysis.intent_confidence)
        and meaning.confidence == analysis.intent_confidence
    ):
        return retain(InstructionSelectionReason.UNCALIBRATED)
    if type(analysis.signals) is not list or any(
        type(signal) is not IntelligenceSignal
        or type(signal.signal_type) is not SignalType
        for signal in analysis.signals
    ):
        return retain(InstructionSelectionReason.PROVENANCE)
    intents = [signal for signal in analysis.signals if signal.signal_type is SignalType.INTENT]
    if len(intents) > 1:
        return retain(InstructionSelectionReason.MIXED)
    if not intents:
        return retain(InstructionSelectionReason.PROVENANCE)
    signal = intents[0]
    # The source name is the existing IntelligenceRuntime projection of
    # PredictionTask.INTENT. Never accept caller metadata as provenance.
    if not (
        signal.source_type is SignalSourceType.TRANSFORMER
        and signal.fallback_used is False
        and type(signal.source_id) is str
        and signal.source_id == "MLPredictor.intent"
        and type(meaning.provenance) is tuple
        and all(type(item) is str for item in meaning.provenance)
        # KCOG-CTX-01: the canonical contextual interpreter is a server-owned
        # provenance source; it may accompany the intent signal exactly once.
        and meaning.provenance in (
            (signal.source_id,),
            (signal.source_id, "Intelligence.contextual_interpretation"),
        )
        and _nonempty_string(signal.model_id)
        and _nonempty_string(signal.model_version)
        and _nonempty_string(signal.feature_version)
        and _nonempty_string(signal.inference_method)
        and signal.inference_method not in ("unknown", "embedding_similarity", "heuristic_fallback")
        and _observed_confidence(signal.confidence)
        and signal.confidence == meaning.confidence
    ):
        return retain(InstructionSelectionReason.PROVENANCE)
    if type(signal.value) is not str or signal.value != meaning.intent_family:
        return retain(InstructionSelectionReason.MIXED)
    # Profile and external evidence needs are advisory until Runtime resolves
    # authorization and scope. Avoid suggesting a narrow focus for such turns.
    if meaning.requested_profile_attribute is not None or meaning.evidence_needs != ():
        return retain(InstructionSelectionReason.UNSUPPORTED)
    focus = _FOCUS_BY_INTENT.get(meaning.intent_family)
    if focus is None:
        return retain(InstructionSelectionReason.UNSUPPORTED)
    return InstructionSelectionRecommendation(InstructionSelectionReason.ADVISORY, focus)
