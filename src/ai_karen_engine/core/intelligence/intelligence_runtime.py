from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ai_karen_engine.core.intelligence.model_memory_candidates import (
        ModelCandidateReview,
    )

from ai_karen_engine.core.intelligence.contracts import (
    IntelligenceAnalysisResult,
    IntelligenceSignal,
    SemanticInterpretation,
    TaskAmbiguity,
    SignalSourceType,
    SignalType,
)
from ai_karen_engine.core.intelligence.profile_attribute import (
    negated_state_continuation_attribute,
    referenced_profile_attribute,
    requested_profile_query,
)
from ai_karen_engine.core.intelligence.contextual_interpretation import (
    bounded_conversation_context,
    candidate_interpretations_for,
    conversation_context_summary,
    infer_interpretation_subject,
    infer_temporal_reference,
)
from ai_karen_engine.core.intelligence.features import IntelligenceFeatures
from ai_karen_engine.core.intelligence.linguistic.contracts import ParsedMessage
from ai_karen_engine.core.intelligence.ml.contracts import PredictionTask
from ai_karen_engine.core.intelligence.ml.ml_runtime import MLRuntime
from ai_karen_engine.core.intelligence.ml.predictors.ambiguity import AmbiguityPredictor
from ai_karen_engine.core.intelligence.ml.predictors.capability import CapabilityPredictor
from ai_karen_engine.core.intelligence.ml.predictors.complexity import ComplexityPredictor
from ai_karen_engine.core.intelligence.ml.predictors.domain import DomainClassifier
from ai_karen_engine.core.intelligence.ml.predictors.intent import IntentPredictor
from ai_karen_engine.core.intelligence.ml.predictors.memory_relevance import MemoryRelevancePredictor
from ai_karen_engine.core.intelligence.ml.predictors.registry_classifier import RegistryBackedClassifier
from ai_karen_engine.core.intelligence.ml.registry import MLModelRegistry
from ai_karen_engine.core.intelligence.task_signature_builder import TaskSignatureBuilder

logger = logging.getLogger(__name__)


class IntelligenceRuntime:
    def __init__(self, registry: MLModelRegistry | None = None) -> None:
        self._linguistic = None
        self._registry = registry or MLModelRegistry()
        self._ml_runtime = MLRuntime(registry=self._registry)
        self._builder = TaskSignatureBuilder()
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized:
            return
        try:
            from ai_karen_engine.core.intelligence.linguistic.spacy_analyzer import SpacyAnalyzer

            self._linguistic = SpacyAnalyzer()
        except Exception as exc:
            logger.warning("IntelligenceRuntime: LinguisticAnalyzer unavailable: %s", exc)
            self._linguistic = None

        await self._ml_runtime.initialize()
        self._register_predictors()
        self._initialized = True

    def _register_predictors(self) -> None:
        semantic_encoder = self._ml_runtime.get_encoder("default")
        self._ml_runtime.register_predictor(
            PredictionTask.INTENT,
            IntentPredictor(self._ml_runtime, semantic_encoder),
        )
        self._ml_runtime.register_predictor(
            PredictionTask.DOMAIN,
            DomainClassifier(self._ml_runtime, semantic_encoder),
        )
        self._ml_runtime.register_predictor(
            PredictionTask.COMPLEXITY,
            ComplexityPredictor(self._ml_runtime, semantic_encoder),
        )
        self._ml_runtime.register_predictor(
            PredictionTask.AMBIGUITY,
            AmbiguityPredictor(self._ml_runtime, semantic_encoder),
        )
        self._ml_runtime.register_predictor(
            PredictionTask.MEMORY_RELEVANCE,
            MemoryRelevancePredictor(self._ml_runtime, semantic_encoder),
        )
        self._ml_runtime.register_predictor(
            PredictionTask.CAPABILITY,
            CapabilityPredictor(self._ml_runtime, semantic_encoder),
        )

        try:
            from ai_karen_engine.core.intelligence.ml.predictors.topology import (
                ExecutionTopologyPredictor,
            )

            self._ml_runtime.register_predictor(
                PredictionTask.EXECUTION_TOPOLOGY,
                ExecutionTopologyPredictor(self._ml_runtime, semantic_encoder),
            )
        except Exception as exc:
            logger.warning(
                "IntelligenceRuntime: execution topology predictor unavailable: %s",
                exc,
            )

        for adaptive_task in (
            PredictionTask.AFFECT,
            PredictionTask.PREFERENCE,
            PredictionTask.OUTCOME_FORECAST,
            PredictionTask.BEHAVIOR_PATTERN,
        ):
            self._ml_runtime.register_predictor(
                adaptive_task,
                RegistryBackedClassifier(
                    adaptive_task,
                    self._ml_runtime,
                    registry=self._registry,
                ),
            )

    async def analyze(
        self,
        text: str,
        context: dict[str, Any] | None = None,
        *,
        tenant_id: str | None = None,
        capability_ranking_requested: bool = False,
        messages: list[dict[str, Any]] | None = None,
    ) -> IntelligenceAnalysisResult:
        start = time.time()
        context = context or {}
        result = IntelligenceAnalysisResult()
        if not text or not text.strip():
            result.degraded = True
            result.latency_ms = (time.time() - start) * 1000.0
            return result

        await self.initialize()
        signals: list[IntelligenceSignal] = []
        features = IntelligenceFeatures(
            text=text, tenant_id=tenant_id,
            capability_ranking_requested=capability_ranking_requested is True,
        )
        # KCOG-CTX-01: bounded server-side conversation context. Raw turns are
        # used transiently for deterministic resolution below and never copied
        # into features, receipts, logs or persisted payloads.
        bounded_context = bounded_conversation_context(messages)
        features.conversation_features = conversation_context_summary(bounded_context)

        if self._linguistic is not None:
            try:
                parsed: ParsedMessage = await self._linguistic.parse(text)
                metadata = await self._linguistic.metadata()
                fallback_used = bool(parsed.used_fallback or metadata.fallback_used)
                result.entities = [
                    {"text": entity_text, "label": entity_label}
                    for entity_text, entity_label in parsed.entities
                ]
                result.key_phrases = parsed.noun_phrases[:10]
                features.token_count = len(parsed.tokens)
                features.sentence_count = len(parsed.sentences)
                features.entity_count = len(parsed.entities)
                features.entity_labels = [label for _, label in parsed.entities]
                features.key_phrases = parsed.noun_phrases[:10]
                features.linguistic_features = {"pos_tags": parsed.pos_tags}
                features.syntax_features = {"dependencies": parsed.dependencies}
                if parsed.entities:
                    signals.append(
                        IntelligenceSignal(
                            signal_type=SignalType.ENTITY,
                            value=result.entities,
                            confidence=0.0,  # NER probabilities are not calibrated.
                            source_type=(
                                SignalSourceType.FALLBACK
                                if fallback_used else SignalSourceType.SPACY
                            ),
                            source_id="LinguisticAnalyzer",
                            model_id=metadata.model_id if not fallback_used else "unavailable",
                            model_version=metadata.model_version if not fallback_used else "",
                            feature_version="v1",
                            fallback_used=fallback_used,
                            latency_ms=parsed.processing_time * 1000.0,
                            inference_method=(
                                "fallback_tokenization" if fallback_used else "spacy_pipeline"
                            ),
                        )
                    )
                if fallback_used:
                    result.semantic_features["linguistic_degraded"] = True
            except Exception as exc:
                result.semantic_features["linguistic_degraded"] = True
                result.semantic_features["linguistic_error_type"] = type(exc).__name__
                logger.warning(
                    "IntelligenceRuntime linguistic analysis failed (%s)",
                    type(exc).__name__,
                )

        semantic_encoding = await self._ml_runtime.encode(text, "default")
        embedding_available = bool(
            semantic_encoding is not None
            and not semantic_encoding.fallback_used
            and semantic_encoding.vector
        )
        result.semantic_features["embedding_available"] = embedding_available
        if semantic_encoding is not None:
            result.semantic_features["embedding_dim"] = (
                semantic_encoding.dimensions if embedding_available else 0
            )
            if embedding_available:
                features.semantic_embedding = semantic_encoding.vector
                features.semantic_embedding_model_id = semantic_encoding.model_id
                features.semantic_embedding_model_version = semantic_encoding.model_version
                signals.append(
                    IntelligenceSignal(
                        signal_type=SignalType.EMBEDDING,
                        value=semantic_encoding.vector,
                        confidence=0.0,  # Embeddings have no calibrated confidence.
                        source_type=SignalSourceType.TRANSFORMER,
                        source_id="SemanticEncoder",
                        model_id=semantic_encoding.model_id,
                        model_version=semantic_encoding.model_version,
                        feature_version="v1",
                        fallback_used=False,
                        encoder_model=semantic_encoding.model_id,
                        metadata=dict(semantic_encoding.metadata),
                        inference_method="transformer",
                        latency_ms=semantic_encoding.latency_ms,
                    )
                )

        predictions: dict[PredictionTask, Any] = {}
        for task in PredictionTask:
            pred = await self._ml_runtime.predict(features, task)
            if pred is None:
                continue
            predictions[task] = pred

            if task == PredictionTask.INTENT:
                signal_type = SignalType.INTENT
            elif task == PredictionTask.DOMAIN:
                signal_type = SignalType.TOPIC
            elif task in {PredictionTask.COMPLEXITY, PredictionTask.AMBIGUITY}:
                signal_type = SignalType.TASK_COMPLEXITY
            elif task == PredictionTask.MEMORY_RELEVANCE:
                signal_type = SignalType.MEMORY_RELEVANCE
            elif task == PredictionTask.AFFECT:
                signal_type = SignalType.SENTIMENT
            elif task == PredictionTask.PREFERENCE:
                signal_type = SignalType.PREFERENCE
            elif task == PredictionTask.OUTCOME_FORECAST:
                signal_type = SignalType.FORECAST
            elif task == PredictionTask.BEHAVIOR_PATTERN:
                signal_type = SignalType.BEHAVIOR_PATTERN
            else:
                signal_type = SignalType.RISK

            if (
                task
                in {
                    PredictionTask.AFFECT,
                    PredictionTask.PREFERENCE,
                    PredictionTask.OUTCOME_FORECAST,
                    PredictionTask.BEHAVIOR_PATTERN,
                }
                and pred.fallback_used
                and (pred.label or "unknown") == "unknown"
            ):
                continue

            signals.append(
                IntelligenceSignal(
                    signal_type=signal_type,
                    value=pred.label or pred.value,
                    confidence=pred.confidence,
                    source_type=(
                        SignalSourceType.FALLBACK
                        if pred.fallback_used
                        else SignalSourceType.HEURISTIC
                        if task == PredictionTask.COMPLEXITY
                        else SignalSourceType.TRANSFORMER
                    ),
                    source_id=f"MLPredictor.{task.value}",
                    model_id=pred.model_id,
                    model_version=pred.model_version,
                    feature_version=pred.feature_version,
                    fallback_used=pred.fallback_used,
                    inference_method=pred.inference_method,
                    latency_ms=pred.latency_ms,
                )
            )

            if task == PredictionTask.INTENT:
                result.intent = pred.label or "general_assist"
                result.intent_confidence = pred.confidence
            elif task == PredictionTask.DOMAIN:
                result.topics = [pred.label] if pred.label else []
            elif task == PredictionTask.COMPLEXITY:
                result.task_complexity = pred.label or "simple"
            elif task == PredictionTask.MEMORY_RELEVANCE:
                result.memory_relevance = float(pred.value or 0.0)
            elif task == PredictionTask.CAPABILITY:
                # Advisory evidence only; never fold cosine relevance into policy hints.
                candidate_evidence = pred.metadata.get("semantic_candidates")
                if isinstance(candidate_evidence, dict):
                    result.semantic_features["capability_candidates"] = candidate_evidence
                cap_value = pred.value or {}
                if isinstance(cap_value, dict):
                    result.capability_hints = {
                        key: bool(value > 0.2) for key, value in cap_value.items()
                    }
            elif task == PredictionTask.EXECUTION_TOPOLOGY:
                result.topology_signals["ml_prediction"] = {
                    "label": pred.label,
                    "confidence": pred.confidence,
                    "probability": pred.probability,
                    "model_id": pred.model_id,
                    "model_version": pred.model_version,
                    "feature_version": pred.feature_version,
                    "calibration_version": pred.calibration_version,
                    "calibrated": pred.calibrated,
                    "fallback_used": pred.fallback_used,
                    "inference_method": pred.inference_method,
                    "probabilities": pred.metadata.get("probabilities", {}),
                }
            elif task in {
                PredictionTask.AFFECT,
                PredictionTask.PREFERENCE,
                PredictionTask.OUTCOME_FORECAST,
                PredictionTask.BEHAVIOR_PATTERN,
            }:
                result.adaptive_signals[task.value] = {
                    "label": pred.label,
                    "confidence": pred.confidence,
                    "probability": pred.probability,
                    "model_id": pred.model_id,
                    "model_version": pred.model_version,
                    "feature_version": pred.feature_version,
                    "calibration_version": pred.calibration_version,
                    "calibrated": pred.calibrated,
                    "fallback_used": pred.fallback_used,
                    "inference_method": pred.inference_method,
                    "probabilities": pred.metadata.get("probabilities", {}),
                }

        if predictions.get(PredictionTask.COMPLEXITY) is None:
            result.task_complexity = self._heuristic_complexity(text, result)
        if predictions.get(PredictionTask.MEMORY_RELEVANCE) is None:
            result.memory_relevance = self._heuristic_memory_relevance(text)

        result.topology_signals = self._assess_topology_signals(text, result)
        result.risk_signals = self._assess_risk_signals(text, result)
        if not result.capability_hints:
            result.capability_hints = self._assess_capability_hints(text, result)

        # Project established Intelligence signals into the canonical semantic
        # envelope. This does not infer new personal facts or grant evidence access.
        ambiguity_prediction = predictions.get(PredictionTask.AMBIGUITY)
        ambiguity_label = str(
            getattr(ambiguity_prediction, "label", "") or ""
        ).casefold()
        ambiguity = next(
            (candidate for candidate in TaskAmbiguity
             if candidate.value == ambiguity_label),
            TaskAmbiguity.UNKNOWN,
        )
        intent_signal = next(
            (signal for signal in signals if signal.signal_type == SignalType.INTENT),
            None,
        )
        intent_pred = predictions.get(PredictionTask.INTENT)
        interpretation_confidence = (
            float(result.intent_confidence)
            if (
                intent_signal is not None
                and not intent_signal.fallback_used
                and intent_pred is not None
                and getattr(intent_pred, "calibrated", False) is True
                and 0.0 <= float(result.intent_confidence) <= 1.0
            )
            else None
        )
        # KCOG-CTX-02 correction: the canonical structured ProfileQueryIntent
        # is authoritative for predicate, qualifiers and unsupported
        # historical/scope semantics. Resolving the raw utterance through
        # the structured contract — rather than the bare attribute resolver
        # — guarantees a scoped question ("What is my favorite color for
        # project alpha?") keeps its canonical attribute and qualifier
        # instead of collapsing into a compound string
        # ("favorite_color_for_project_alpha") that no projection stores and
        # that would bypass the structured query scope. Historical and
        # unresolved-scope restrictions surface downstream through the same
        # structured intent; the interpretation never strips them.
        structured_intent = requested_profile_query(text)
        explicit_attribute = structured_intent.attribute
        resolved_attribute = explicit_attribute
        referenced_resolved = False
        if (
            resolved_attribute is None
            and structured_intent.unsupported_context is None
            and bounded_context
        ):
            resolved_attribute = referenced_profile_attribute(text, bounded_context)
            referenced_resolved = resolved_attribute is not None
        # KCOG-CTX-04: a negated-state continuation ("Not anymore.") bound to
        # the immediately preceding user turn rejects that attribute's
        # current value. It is a denial, not an affirmative recall request:
        # it requests no memory evidence and never discloses a recall
        # candidate, and the replacement value stays unknown until the user
        # states one through canonical formation.
        negated_continuation = (
            negated_state_continuation_attribute(text, bounded_context)
            if bounded_context
            else None
        )
        temporal_reference = infer_temporal_reference(text)
        if temporal_reference is not None:
            features.temporal_features = {"temporal_reference": temporal_reference}
        interpretation_subject = infer_interpretation_subject(
            text, resolved_attribute=resolved_attribute,
        )
        evidence_needs: tuple[str, ...] = ()
        if resolved_attribute is not None and negated_continuation is None:
            # KCOG-CTX-04: a resolved affirmative attribute requests memory
            # evidence; a negated-state continuation denies a remembered
            # value and requests none.
            evidence_needs = ("memory",)
        candidate_interpretations = candidate_interpretations_for(
            resolved_attribute=resolved_attribute,
            intent_label=result.intent or None,
            intent_calibrated=bool(
                getattr(intent_pred, "calibrated", False) is True
            ),
            intent_confidence=(
                float(result.intent_confidence)
                if result.intent_confidence else None
            ),
        )
        if negated_continuation is not None:
            candidate_interpretations = tuple(
                candidate for candidate in candidate_interpretations
                if candidate != "memory.recall"
            )
        interpretation_provenance = tuple(
            signal.source_id for signal in signals
            if signal.signal_type == SignalType.INTENT and signal.source_id
        )
        if referenced_resolved:
            interpretation_provenance = interpretation_provenance + (
                "Intelligence.contextual_interpretation",
            )
        result.interpretation = SemanticInterpretation(
            intent_family=result.intent or "unknown",
            requested_profile_attribute=resolved_attribute,
            subject=interpretation_subject,
            speech_act=(
                "negated_continuation"
                if negated_continuation is not None
                else None
            ),
            temporal_reference=temporal_reference,
            ambiguity=ambiguity,
            candidate_interpretations=candidate_interpretations,
            evidence_needs=evidence_needs,
            confidence=interpretation_confidence,
            provenance=interpretation_provenance,
        )
        result.signals = signals
        result.latency_ms = (time.time() - start) * 1000.0
        result.degraded = (
            bool(result.semantic_features.get("linguistic_degraded"))
            or not embedding_available
            or (not signals and not predictions)
        )
        return result

    @staticmethod
    def review_model_memory_candidate_output(
        *,
        raw_output: str,
        source_text: str,
        tenant_id: str,
        user_id: str,
        source_event_id: str,
        source_message_id: str,
        observed_at: "datetime",
        prompt_id: str,
        prompt_version: str,
    ) -> "ModelCandidateReview":
        """Interpret model output for review, NEVER for automatic persistence.

        CORTEX decides whether extraction is eligible; Runtime owns executing
        a registered provider/prompt. This Intelligence method only validates
        the untrusted result against the authenticated source message.
        """
        from ai_karen_engine.core.intelligence.model_memory_candidates import (
            review_model_memory_candidates,
        )

        return review_model_memory_candidates(
            raw_output=raw_output,
            source_text=source_text,
            tenant_id=tenant_id,
            user_id=user_id,
            source_event_id=source_event_id,
            source_message_id=source_message_id,
            observed_at=observed_at,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
        )

    async def embed(self, texts: list[str]) -> list[list[float] | None]:
        await self.initialize()
        encodings = await self._ml_runtime.encode_batch(texts, "default")
        return [
            encoding.vector if encoding is not None else None for encoding in encodings
        ]

    async def classify(self, task: str, text: str, *, tenant_id: str | None = None) -> dict[str, Any]:
        """Return one predictor signal without promoting Intelligence to CORTEX authority."""

        await self.initialize()
        started = time.time()
        normalized_task = task.strip().lower()
        try:
            prediction_task = PredictionTask(normalized_task)
        except ValueError:
            return {
                "task": normalized_task or task,
                "label": "unknown",
                "confidence": 0.0,
                "probability": 0.0,
                "source_type": SignalSourceType.FALLBACK.value,
                "model_id": "",
                "model_version": "",
                "feature_version": "v1",
                "fallback_used": True,
                "inference_method": "unsupported_task",
                "latency_ms": (time.time() - started) * 1000.0,
                "metadata": {"reason": "unsupported_prediction_task"},
            }

        features = IntelligenceFeatures(text=text, tenant_id=tenant_id)
        prediction = await self._ml_runtime.predict(features, prediction_task)
        if prediction is None:
            return {
                "task": prediction_task.value,
                "label": "unknown",
                "confidence": 0.0,
                "probability": 0.0,
                "source_type": SignalSourceType.FALLBACK.value,
                "model_id": "",
                "model_version": "",
                "feature_version": features.feature_version,
                "fallback_used": True,
                "inference_method": "predictor_unavailable",
                "latency_ms": (time.time() - started) * 1000.0,
                "metadata": {"reason": "predictor_unavailable"},
            }

        return {
            "task": prediction_task.value,
            "label": prediction.label or "unknown",
            "confidence": prediction.confidence,
            "probability": prediction.probability,
            "source_type": (
                SignalSourceType.FALLBACK.value
                if prediction.fallback_used
                else SignalSourceType.HEURISTIC.value
                if prediction_task == PredictionTask.COMPLEXITY
                else SignalSourceType.TRANSFORMER.value
            ),
            "model_id": prediction.model_id,
            "model_version": prediction.model_version,
            "feature_version": prediction.feature_version,
            "fallback_used": prediction.fallback_used,
            "inference_method": prediction.inference_method,
            "latency_ms": prediction.latency_ms,
            "metadata": dict(prediction.metadata),
        }

    async def health(self) -> dict[str, Any]:
        await self.initialize()
        linguistic_health = {
            "available": self._linguistic is not None,
            "status": "unavailable",
        }
        if self._linguistic is not None:
            try:
                linguistic_health = await self._linguistic.health()
            except Exception as exc:
                linguistic_health = {"status": "error", "error": str(exc)}

        ml_health = await self._ml_runtime.health()
        overall = "healthy"
        if linguistic_health.get("status") in ("degraded", "unavailable", "error"):
            overall = "degraded"
        if ml_health.get("overall") in ("degraded", "unavailable", "error"):
            overall = "degraded"

        return {
            "linguistic": linguistic_health,
            "semantic": ml_health.get("encoders", {}),
            "predictors": ml_health.get("predictors", {}),
            "registry": ml_health.get("registry", {}),
            "overall": overall,
        }

    def _heuristic_complexity(
        self,
        text: str,
        analysis: IntelligenceAnalysisResult,
    ) -> str:
        sentence_count = len(
            [
                sentence
                for sentence in text.replace("!", ".").replace("?", ".").split(".")
                if sentence.strip()
            ]
        )
        entity_count = len(analysis.entities)
        tool_count = len(analysis.topology_signals.get("tool_requirements", []))
        if sentence_count > 5 or entity_count > 5 or tool_count > 2:
            return "complex"
        if sentence_count > 2 or entity_count > 2 or tool_count > 0:
            return "moderate"
        return "simple"

    def _heuristic_memory_relevance(self, text: str) -> float:
        return MemoryRelevancePredictor.heuristic_score(text)

    def _assess_topology_signals(
        self,
        text: str,
        analysis: IntelligenceAnalysisResult,
    ) -> dict[str, Any]:
        lower = text.lower()
        return {
            "multiple_actions": any(
                keyword in lower for keyword in [" and then ", "followed by", "next,"]
            ),
            "dependency_chain": bool(
                re.search(r"\b(?:after|before|once|depending on)\b", lower)
            ),
            "external_lookup": bool(
                re.search(r"\b(?:search|look up|find|research)\b", lower)
            ),
            "code_execution": bool(
                re.search(r"\b(?:run|execute|compile|build)\b", lower)
            ),
            "filesystem_operation": bool(
                re.search(r"\b(?:file|folder|directory|save|write)\b", lower)
            ),
            "parallelizable": any(
                keyword in lower
                for keyword in ["simultaneously", "in parallel", "at the same time"]
            ),
            "requires_followup": text.endswith("?") or "?" in text,
        }

    def _assess_risk_signals(
        self,
        text: str,
        analysis: IntelligenceAnalysisResult,
    ) -> dict[str, Any]:
        lower = text.lower()
        risk_cues = [
            ("delete", "destructive_action"),
            ("remove", "destructive_action"),
            ("drop ", "destructive_action"),
            ("reset", "destructive_action"),
            ("urgent", "production_impact"),
            ("critical", "production_impact"),
            ("system failure", "production_impact"),
            ("emergency", "production_impact"),
            ("admin", "admin_scope"),
            ("password", "credential_access"),
            ("secret", "credential_access"),
            ("payment", "financial_consequence"),
            ("production", "production_impact"),
        ]
        detected: dict[str, Any] = {"categories": [], "score": 0.0}
        for cue, category in risk_cues:
            if cue in lower:
                detected["categories"].append(category)
                detected["score"] += 0.2
        detected["score"] = min(1.0, detected["score"])
        return detected

    def _assess_capability_hints(
        self,
        text: str,
        analysis: IntelligenceAnalysisResult,
    ) -> dict[str, Any]:
        lower = text.lower()
        return {
            "web_search": any(
                keyword in lower for keyword in ["search", "look up", "find", "research"]
            ),
            "code_execution": any(
                keyword in lower for keyword in ["run", "execute", "compile", "build", "test"]
            ),
            "filesystem_read": any(
                keyword in lower for keyword in ["read", "open", "show", "display"]
            ),
            "filesystem_write": any(
                keyword in lower for keyword in ["write", "save", "create file", "update"]
            ),
            "tool_use": len(analysis.topology_signals.get("tool_requirements", [])) > 0,
            "deep_reasoning": analysis.task_complexity in {"complex", "multi_step"},
            "structured_output": any(
                keyword in lower for keyword in ["json", "table", "list", "format"]
            ),
        }


_intelligence_runtime: IntelligenceRuntime | None = None


def get_intelligence_runtime() -> IntelligenceRuntime:
    global _intelligence_runtime
    if _intelligence_runtime is None:
        _intelligence_runtime = IntelligenceRuntime()
    return _intelligence_runtime
