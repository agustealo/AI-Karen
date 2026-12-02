from __future__ import annotations

import logging
import math
from typing import Any

from ai_karen_engine.core.ai_runtime.capability_registry import get_capability_registry
from ai_karen_engine.core.ai_runtime.capability_types import CapabilityStatus
from ai_karen_engine.core.intelligence.features import IntelligenceFeatures
from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask, SemanticEncoding
from ai_karen_engine.core.intelligence.ml.predictors.base import BasePredictor

logger = logging.getLogger(__name__)


class CapabilityPredictor(BasePredictor):
    CAPABILITY_KEYWORDS = {
        "web_search": ["search", "look up", "find", "research", "google"],
        "code_execution": ["run", "execute", "compile", "build", "test", "debug"],
        "filesystem_read": ["read", "open", "show", "display", "cat"],
        "filesystem_write": ["write", "save", "create file", "update", "append"],
        "calendar": ["calendar", "schedule", "appointment", "event"],
        "deep_reasoning": ["analyze", "compare", "evaluate", "complex", "deep"],
        "structured_output": ["json", "table", "list", "format", "csv"],
    }

    def __init__(self, ml_runtime: Any = None, semantic_encoder: Any = None) -> None:
        super().__init__(ml_runtime)
        self._semantic_encoder = semantic_encoder

    @staticmethod
    def _unit_vector(encoding: Any) -> tuple[float, ...] | None:
        """Reject missing, fallback, nonfinite and zero-length observations."""
        if (
            encoding is None
            or encoding.fallback_used is not False
            or not encoding.model_id
            or not encoding.model_version
            or not isinstance(encoding.vector, (list, tuple))
            or not encoding.vector
            or encoding.dimensions != len(encoding.vector)
            or any(type(value) not in (int, float) for value in encoding.vector)
        ):
            return None
        vector = tuple(float(value) for value in encoding.vector)
        if not all(math.isfinite(value) for value in vector):
            return None
        norm = math.hypot(*vector)
        if not math.isfinite(norm) or norm == 0:
            return None
        return tuple(value / norm for value in vector)

    async def _semantic_candidates(
        self, features: IntelligenceFeatures,
    ) -> dict[str, Any]:
        """Rank registered core definitions without selecting or granting actions.

        Only explicit internal evidence requests incur extra encoding.
        The request observation must come from the same analysis; candidate
        observations are compared using the reported encoder identity.
        No cross-request cache or immutable revision claim is made here.
        """
        if features.capability_ranking_requested is not True:
            return {"status": "not_requested", "candidates": []}
        unavailable = {"status": "unavailable", "candidates": []}
        if self._ml_runtime is None or not features.text.strip():
            return unavailable
        try:
            query = SemanticEncoding(
                vector=features.semantic_embedding or [],
                dimensions=len(features.semantic_embedding or []),
                model_id=features.semantic_embedding_model_id,
                model_version=features.semantic_embedding_model_version,
            )
            unit_query = self._unit_vector(query)
            if unit_query is None:
                return unavailable
            definitions = tuple(
                item for item in get_capability_registry().list()
                if item.status is CapabilityStatus.ENABLED
            )
            if not definitions:
                return unavailable
            observations = await self._ml_runtime.encode_batch(
                [f"{item.name}: {item.description}" for item in definitions],
                "default",
            )
            if len(observations) != len(definitions):
                return unavailable
            candidates = []
            for definition, observation in zip(definitions, observations):
                unit_candidate = self._unit_vector(observation)
                if (
                    unit_candidate is None
                    or len(unit_candidate) != len(unit_query)
                    or observation.model_id != query.model_id
                    or observation.model_version != query.model_version
                ):
                    return unavailable
                relevance = math.fsum(
                    left * right for left, right in zip(unit_query, unit_candidate)
                )
                candidates.append({
                    "capability_id": definition.id.value,
                    "relevance": max(-1.0, min(1.0, relevance)),
                })
            candidates.sort(key=lambda item: (-item["relevance"], item["capability_id"]))
            return {
                "status": "ranked_advisory",
                "source": "core_capability_registry",
                "method": "cosine_similarity",
                "encoder_model_id": query.model_id,
                "encoder_model_version": query.model_version,
                "revision_immutable": False,
                "calibrated": False,
                "candidates": candidates,
            }
        except Exception as exc:
            logger.debug("Capability semantic ranking unavailable: %s", type(exc).__name__)
            return unavailable

    async def predict(self, features: IntelligenceFeatures) -> Prediction:
        text = (features.text or "").lower()
        scores: dict[str, float] = {}

        for capability, keywords in self.CAPABILITY_KEYWORDS.items():
            matched = sum(1 for kw in keywords if kw in text)
            scores[capability] = min(matched * 0.25, 1.0)

        # Boost based on topology signals
        topology = features.request_features.get("topology_signals", {})
        if topology.get("external_lookup"):
            scores["web_search"] = max(scores.get("web_search", 0.0), 0.8)
        if topology.get("code_execution"):
            scores["code_execution"] = max(scores.get("code_execution", 0.0), 0.8)
        if topology.get("filesystem_operation"):
            scores["filesystem_read"] = max(scores.get("filesystem_read", 0.0), 0.6)
            scores["filesystem_write"] = max(scores.get("filesystem_write", 0.0), 0.5)

        # Normalize
        total = sum(scores.values())
        if total > 0:
            for k in scores:
                scores[k] = scores[k] / total

        return Prediction(
            task=PredictionTask.CAPABILITY,
            value=scores,
            label="candidates",
            confidence=max(scores.values()) if scores else 0.0,
            feature_version=features.feature_version,
            fallback_used=True,
            inference_method="heuristic_fallback",
            metadata={"semantic_candidates": await self._semantic_candidates(features)},
        )
