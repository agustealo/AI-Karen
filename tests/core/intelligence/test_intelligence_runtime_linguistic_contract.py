"""Production linguistic contract and honest model-provenance regressions."""

from unittest.mock import AsyncMock

import pytest

from ai_karen_engine.core.intelligence.contracts import SignalSourceType, SignalType
from ai_karen_engine.core.intelligence.intelligence_runtime import IntelligenceRuntime
from ai_karen_engine.core.intelligence.linguistic.contracts import (
    LinguisticMetadata,
    ParsedMessage,
)
from ai_karen_engine.core.intelligence.ml.contracts import SemanticEncoding


class _UnavailableML:
    async def encode(self, text, model_id):
        return SemanticEncoding(
            vector=[], dimensions=0, model_id="unavailable",
            model_version="", fallback_used=True,
        )

    async def predict(self, features, task):
        return None


def _runtime(parsed, metadata):
    runtime = IntelligenceRuntime()
    runtime.initialize = AsyncMock()
    runtime._ml_runtime = _UnavailableML()
    runtime._linguistic = type("Analyzer", (), {
        "parse": AsyncMock(return_value=parsed),
        "metadata": AsyncMock(return_value=metadata),
    })()
    return runtime


@pytest.mark.asyncio
async def test_actual_parsed_message_populates_intelligence_signals():
    runtime = _runtime(
        ParsedMessage(
            tokens=["Create", "Troy"],
            entities=[("Troy", "PERSON")],
            noun_phrases=["Troy"],
            sentences=["Create Troy"],
            pos_tags=[("Troy", "PROPN")],
            dependencies=[{"head": "Create", "child": "Troy"}],
        ),
        LinguisticMetadata(model_id="en_core_web_sm", model_version="test"),
    )
    result = await runtime.analyze("Create Troy", tenant_id="tenant-a")
    assert result.entities == [{"text": "Troy", "label": "PERSON"}]
    assert result.key_phrases == ["Troy"]
    signal = next(s for s in result.signals if s.signal_type == SignalType.ENTITY)
    assert signal.source_type == SignalSourceType.SPACY
    assert signal.model_id == "en_core_web_sm"
    assert signal.fallback_used is False


@pytest.mark.asyncio
async def test_missing_embedding_emits_no_fake_model_signal():
    runtime = _runtime(
        ParsedMessage(tokens=["Hello"]),
        LinguisticMetadata(model_id="", fallback_used=True),
    )
    result = await runtime.analyze("Hello")
    assert result.semantic_features["embedding_available"] is False
    assert result.semantic_features["embedding_dim"] == 0
    assert result.degraded is True
    assert not any(s.signal_type == SignalType.EMBEDDING for s in result.signals)


@pytest.mark.asyncio
async def test_fallback_extraction_cannot_claim_loaded_spacy_model():
    runtime = _runtime(
        ParsedMessage(tokens=["Troy"], entities=[("Troy", "PERSON")], used_fallback=True),
        LinguisticMetadata(model_id="en_core_web_sm", fallback_used=True),
    )
    result = await runtime.analyze("Troy")
    signal = next(s for s in result.signals if s.signal_type == SignalType.ENTITY)
    assert signal.source_type == SignalSourceType.FALLBACK
    assert signal.fallback_used is True
    assert signal.model_id == "unavailable"
    assert signal.confidence == 0.0


@pytest.mark.asyncio
async def test_linguistic_exception_marks_observable_degradation_without_leaking_text(caplog):
    class _AvailableML:
        async def encode(self, text, model_id):
            return SemanticEncoding(
                vector=[1.0, 0.0],
                dimensions=2,
                model_id="test-encoder",
                model_version="sha256:abc123",
                fallback_used=False,
            )

        async def predict(self, features, task):
            return None

    secret_canary = "PRIVATE-CANARY-TEXT-9911"
    runtime = IntelligenceRuntime()
    runtime.initialize = AsyncMock()
    runtime._ml_runtime = _AvailableML()
    runtime._linguistic = type("BrokenAnalyzer", (), {
        "parse": AsyncMock(side_effect=RuntimeError(f"boom on {secret_canary}")),
        "metadata": AsyncMock(),
    })()

    with caplog.at_level("WARNING"):
        result = await runtime.analyze(secret_canary, tenant_id="tenant-a")

    assert result.degraded is True
    assert result.semantic_features["linguistic_degraded"] is True
    assert result.semantic_features["linguistic_error_type"] == "RuntimeError"
    assert result.entities == []
    assert secret_canary not in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_uncalibrated_intent_similarity_never_populates_interpretation_confidence():
    from ai_karen_engine.core.intelligence.ml.contracts import Prediction, PredictionTask

    class _UncalibratedIntentML:
        async def encode(self, text, model_id):
            return SemanticEncoding(
                vector=[1.0, 0.0],
                dimensions=2,
                model_id="test-encoder",
                model_version="sha256:abc123",
                fallback_used=False,
            )

        async def predict(self, features, task):
            if task == PredictionTask.INTENT:
                return Prediction(
                    task=PredictionTask.INTENT,
                    label="problem_solving",
                    probability=0.0,
                    confidence=0.0,
                    calibrated=False,
                    model_id="test-encoder",
                    model_version="sha256:abc123",
                    fallback_used=False,
                    inference_method="embedding_similarity",
                    metadata={"similarity_score": 0.91, "score_kind": "raw_cosine_similarity"},
                )
            return None

    runtime = IntelligenceRuntime()
    runtime.initialize = AsyncMock()
    runtime._ml_runtime = _UncalibratedIntentML()
    runtime._linguistic = None

    result = await runtime.analyze("Fix this broken pipeline", tenant_id="tenant-a")
    assert result.intent == "problem_solving"
    assert result.intent_confidence == 0.0
    assert result.interpretation is not None
    assert result.interpretation.confidence is None
