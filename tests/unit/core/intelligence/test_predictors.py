from __future__ import annotations

import pytest

from ai_karen_engine.core.intelligence.ml.ml_runtime import MLRuntime
from ai_karen_engine.core.intelligence.ml.predictors.ambiguity import AmbiguityPredictor
from ai_karen_engine.core.intelligence.ml.predictors.base import BasePredictor
from ai_karen_engine.core.intelligence.ml.predictors.capability import CapabilityPredictor
from ai_karen_engine.core.intelligence.ml.predictors.complexity import ComplexityPredictor
from ai_karen_engine.core.intelligence.ml.predictors.domain import DomainClassifier
from ai_karen_engine.core.intelligence.ml.predictors.intent import IntentPredictor
from ai_karen_engine.core.intelligence.ml.predictors.memory_relevance import MemoryRelevancePredictor
from ai_karen_engine.core.intelligence.features import IntelligenceFeatures


@pytest.mark.asyncio
async def test_intent_predictor():
    predictor = IntentPredictor()
    features = IntelligenceFeatures(text="What is the weather today?")
    result = await predictor.predict(features)
    assert result.task.value == "intent"
    assert result.label in ("information_seeking", "unknown")
    assert result.fallback_used is True


@pytest.mark.asyncio
async def test_domain_classifier():
    predictor = DomainClassifier()
    features = IntelligenceFeatures(text="I need to write some code in Python.")
    result = await predictor.predict(features)
    assert result.task.value == "domain"
    assert result.label == "software_development"


@pytest.mark.asyncio
async def test_complexity_predictor():
    predictor = ComplexityPredictor()
    features = IntelligenceFeatures(text="Run the tests and deploy.", token_count=5, sentence_count=1)
    result = await predictor.predict(features)
    assert result.task.value == "complexity"
    assert result.label in ("simple", "moderate", "complex")
    assert result.inference_method == "deterministic_baseline"
    assert result.fallback_used is True


@pytest.mark.asyncio
@pytest.mark.parametrize("vector", [[1.0, 0.0], [-0.5, 0.5], [0.0, 1.0]])
@pytest.mark.parametrize(
    ("tokens", "phrases", "label", "score"),
    [(2, [], "simple", 0.04), (20, [], "moderate", 0.4),
     (20, ["alpha", "beta"], "complex", 1.0)],
)
async def test_complexity_score_depends_on_lexical_features_not_vector(vector, tokens, phrases, label, score):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    encoder = SimpleNamespace(encode=AsyncMock(return_value=SimpleNamespace(vector=vector, fallback_used=False)))
    prediction = await ComplexityPredictor(semantic_encoder=encoder).predict(
        IntelligenceFeatures(text="request", token_count=tokens, sentence_count=1, key_phrases=phrases)
    )
    assert prediction.label == label
    assert prediction.confidence == pytest.approx(score)
    assert prediction.inference_method == "deterministic_baseline"
    assert prediction.fallback_used is False
    assert prediction.model_id == prediction.model_version == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["absent", "empty", "degraded", "error"])
async def test_complexity_degraded_execution_still_has_lexical_attribution(mode):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    encoder = None if mode == "absent" else SimpleNamespace(encode=AsyncMock(
        return_value=SimpleNamespace(vector=[] if mode == "empty" else [1.0], fallback_used=mode == "degraded"),
        side_effect=RuntimeError("encoder unavailable") if mode == "error" else None,
    ))
    prediction = await ComplexityPredictor(semantic_encoder=encoder).predict(
        IntelligenceFeatures(text="request", sentence_count=6)
    )
    assert prediction.label == "complex"
    assert prediction.inference_method == "deterministic_baseline"
    assert prediction.fallback_used is True
    assert prediction.model_id == prediction.model_version == ""


@pytest.mark.asyncio
async def test_ambiguity_predictor():
    predictor = AmbiguityPredictor()
    features = IntelligenceFeatures(text="Do it.", token_count=2, entity_count=0)
    result = await predictor.predict(features)
    assert result.task.value == "ambiguity"
    assert result.label in ("clear", "moderate", "ambiguous")


@pytest.mark.asyncio
async def test_memory_relevance_predictor():
    predictor = MemoryRelevancePredictor()
    features = IntelligenceFeatures(text="Remember what we discussed yesterday.")
    result = await predictor.predict(features)
    assert result.task.value == "memory_relevance"
    assert result.value > 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "What's my name?",
        "What is my favorite color?",
        "What are my goals?",
        "Do I have an upcoming interview?",
        "What did I leave unfinished?",
        "What should I do next?",
        "Continue.",
        "Pick up where we left off.",
        "Where were we?",
        "Who is my wife?",
        "Where do I work?",
        "What skills do I have?",
        "What am I working on?",
        "What are my interests?",
        "What are my travel plans?",
    ],
)
async def test_direct_continuity_queries_request_memory_without_embeddings(text):
    predictor = MemoryRelevancePredictor()
    result = await predictor.predict(IntelligenceFeatures(text=text))

    assert result.value >= 0.5
    assert result.label == "relevant"
    assert result.fallback_used is True


@pytest.mark.asyncio
async def test_capability_predictor():
    predictor = CapabilityPredictor()
    features = IntelligenceFeatures(text="Search for Python tutorials and run the code.")
    result = await predictor.predict(features)
    assert result.task.value == "capability"
    assert isinstance(result.value, dict)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "fallback", "model", "version", "dimension", "nan", "zero", "short"])
async def test_core_capability_candidates_are_advisory_and_fail_closed(monkeypatch, failure):
    from unittest.mock import AsyncMock
    from ai_karen_engine.core.ai_runtime.capability_registry import CapabilityRegistry
    from ai_karen_engine.core.ai_runtime.capability_types import (
        CapabilityDefinition, CapabilityId, CapabilityStatus,
    )
    from ai_karen_engine.core.intelligence.ml.contracts import SemanticEncoding

    registry = CapabilityRegistry()
    registry.register(CapabilityDefinition(CapabilityId.TEXT_SUMMARIZE, "Summarize", "Condense text"))
    registry.register(CapabilityDefinition(CapabilityId.TEXT_GENERATE, "Generate", "Draft text"))
    registry.register(CapabilityDefinition(
        CapabilityId.VISION_ANALYZE, "Vision", "Analyze images",
        status=CapabilityStatus.DISABLED,
    ))
    monkeypatch.setattr(
        "ai_karen_engine.core.intelligence.ml.predictors.capability.get_capability_registry",
        lambda: registry,
    )
    def encoding(vector):
        return SemanticEncoding(vector=vector, dimensions=len(vector), model_id="encoder", model_version="current")

    # Registry order: text.generate, text.summarize.
    batch = [encoding([0.0, 1.0]), encoding([1.0, 0.0])]
    if failure == "fallback":
        batch[0].fallback_used = True
    elif failure == "model":
        batch[0].model_id = "other"
    elif failure == "version":
        batch[0].model_version = "other"
    elif failure == "dimension":
        batch[0] = encoding([1.0])
    elif failure == "nan":
        batch[1] = encoding([float("nan"), 0.0])
    elif failure == "zero":
        batch[1] = encoding([0.0, 0.0])
    elif failure == "short":
        batch.pop()
    from types import SimpleNamespace
    runtime = SimpleNamespace(encode_batch=AsyncMock(return_value=batch))
    features = IntelligenceFeatures(
        text="Make this shorter", capability_ranking_requested=True,
        semantic_embedding=[1.0, 0.0],
        semantic_embedding_model_id="encoder",
        semantic_embedding_model_version="current",
    )
    baseline = await CapabilityPredictor().predict(features)
    result = await CapabilityPredictor(ml_runtime=runtime).predict(features)
    assert result.value == baseline.value
    assert result.fallback_used is True
    assert result.inference_method == "heuristic_fallback"
    evidence = result.metadata["semantic_candidates"]
    runtime.encode_batch.assert_awaited_once_with(
        ["Generate: Draft text", "Summarize: Condense text"], "default"
    )
    if failure:
        assert evidence == {"status": "unavailable", "candidates": []}
    else:
        assert evidence["status"] == "ranked_advisory"
        assert evidence["calibrated"] is False
        assert evidence["revision_immutable"] is False
        assert evidence["candidates"] == [
            {"capability_id": "text.summarize", "relevance": 1.0},
            {"capability_id": "text.generate", "relevance": 0.0},
        ]
        assert evidence["encoder_model_id"] == "encoder"
        assert evidence["encoder_model_version"] == "current"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "vector", "model_id", "version", "status"),
    [
        (False, [1.0, 0.0], "encoder", "current", "not_requested"),
        (True, None, "encoder", "current", "unavailable"),
        (True, [1.0, 0.0], "", "current", "unavailable"),
        (True, [1.0, 0.0], "encoder", "", "unavailable"),
        (True, [float("nan"), 0.0], "encoder", "current", "unavailable"),
    ],
)
async def test_capability_ranking_avoids_unneeded_or_invalid_inference(
    requested, vector, model_id, version, status,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    runtime = SimpleNamespace(encode_batch=AsyncMock())
    features = IntelligenceFeatures(
        text="Make this shorter",
        capability_ranking_requested=requested,
        semantic_embedding=vector,
        semantic_embedding_model_id=model_id,
        semantic_embedding_model_version=version,
    )
    result = await CapabilityPredictor(ml_runtime=runtime).predict(features)
    runtime.encode_batch.assert_not_awaited()
    assert result.metadata["semantic_candidates"] == {
        "status": status, "candidates": [],
    }
