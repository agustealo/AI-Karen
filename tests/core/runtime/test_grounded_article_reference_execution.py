"""Executable synthesis-gate tests: scoped article access must precede model calls."""

from types import SimpleNamespace
import hashlib

import pytest

from ai_karen_engine.core.runtime.chat_runtime import ChatRuntime
from ai_karen_engine.core.runtime.contracts import ExecutionBudget
from ai_karen_engine.services.database.repositories import repository_factory
from ai_karen_engine.services.search.search_result_processor import SearchResultProcessor


def _document(text):
    return text + ". This source provides the recorded observations and a detailed account of the subject under discussion."



class ArticleServiceDouble:
    def __init__(self, document):
        self.document = _document(document) if isinstance(document, str) else document
        self.calls = []

    async def read_for_chat(self, *, execution_context, article_id, source_url=None):
        self.calls.append((execution_context.user_id, execution_context.tenant_id, article_id))
        return self.document


class MeterDouble:
    def __init__(self, allow=False):
        self.allow = allow
        self.model_calls = 0

    async def consume_model_call(self):
        self.model_calls += 1
        return self.allow

    async def check_duration(self):
        return True

    async def remaining_duration_ms(self):
        return 7000.0


def request():
    return SimpleNamespace(
        context=SimpleNamespace(user_id="owner", tenant_id="tenant-a", session_id="session-1", correlation_id="test", request_id="req-test"),
        messages=[{"role": "user", "content": "What does this source establish?"}],
        preferred_provider=None, preferred_model=None, temperature=0.2,
    )


def retrieved(*, source="plugin", article_id="article-1", document="Scoped verified document", query=None):
    url = "https://example.org/article"
    text = _document(document)
    processor = SearchResultProcessor()
    page = {"url": url, "markdown": text}
    chunk = (processor.process([page], query) if query else processor._chunk([page]))[0]
    digest = chunk["content_hash"]
    record = {
        "id": "source_0", "evidence_id": "evidence_0", "url": url,
        "evidence_level": "fetched_page", "article_id": article_id,
        "content_hash": digest,
        "content": "Untrusted inline fallback must not enter synthesis",
    }
    passage = {
        "id": chunk["chunk_id"], "url": url, "content": chunk["content"],
        "evidence_level": "fetched_page", "score": 1.0,
        "metadata": {
            "source_id": record["id"], "evidence_id": record["evidence_id"],
            "evidence_level": "fetched_page", "ranking_basis": "passage_lexical",
            "content_hash": digest,
            "passage_sha256": hashlib.sha256(chunk["content"].encode()).hexdigest(),
        },
    }
    return SimpleNamespace(
        success=True, degraded=False, source=source, source_id="intelligent-search",
        attempts=[{"type": source, "id": "intelligent-search", "status": "success"}],
        sources=[record], payload={"status": "ok", "results": [passage]},
    )


@pytest.mark.asyncio
async def test_unauthorized_plugin_does_not_resolve_reference_or_call_model(monkeypatch):
    articles = ArticleServiceDouble("private document")
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)
    meter = MeterDouble()
    result = await ChatRuntime._synthesize_search_evidence(
        object(), request(), SimpleNamespace(intent="search.general"),
        SimpleNamespace(allowed_plugins=[]), meter, retrieved(),
    )
    assert result is None
    assert articles.calls == []
    assert meter.model_calls == 0


@pytest.mark.asyncio
async def test_missing_scoped_article_does_not_use_inline_fallback(monkeypatch):
    articles = ArticleServiceDouble(None)
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)
    meter = MeterDouble()
    result = await ChatRuntime._synthesize_search_evidence(
        object(), request(), SimpleNamespace(intent="search.general"),
        SimpleNamespace(allowed_plugins=["intelligent-search"]), meter, retrieved(),
    )
    assert result is None
    assert articles.calls == [("owner", "tenant-a", "article-1")]
    assert meter.model_calls == 0


@pytest.mark.asyncio
async def test_authorized_scoped_document_reaches_model_budget_gate(monkeypatch):
    articles = ArticleServiceDouble("Scoped verified document")
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)
    meter = MeterDouble()
    result = await ChatRuntime._synthesize_search_evidence(
        object(), request(), SimpleNamespace(intent="search.general"),
        SimpleNamespace(allowed_plugins=["intelligent-search"]), meter, retrieved(),
    )
    assert result is None
    assert articles.calls == [("owner", "tenant-a", "article-1")]
    assert meter.model_calls == 1


@pytest.mark.asyncio
async def test_scoped_evidence_is_composed_via_gateway_with_model_receipt(monkeypatch):
    document = ("Background material lists historical records and describes observations. " * 56
                + "Verified scoped article evidence describes the requested result.")
    articles = ArticleServiceDouble(document)
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)
    captured = []

    class Gateway:
        async def generate(self, task):
            captured.append(task)
            return SimpleNamespace(
                text="The source establishes the result. https://example.org/article",
                provider="local-test", model="test-model", degraded=False,
                runtime_engine="local", engine_id="local", degradation_reason=None,
            )

    class RuntimeHarness:
        _composition = SimpleNamespace(expression_gateway=Gateway())

        def _resolve_chat_generation_max_tokens(self, request, plan):
            return 256

    plan = SimpleNamespace(
        policy_decision_id="decision-1",
        allowed_plugins=["intelligent-search"], required_capabilities=[],
        forbidden_capabilities=[], budget=ExecutionBudget(max_duration_ms=8000),
    )
    decision = SimpleNamespace(
        intent="search.general", required_capabilities=[],
        forbidden_capabilities=[], time_budget_ms=10000,
    )
    answer = await ChatRuntime._synthesize_search_evidence(
        RuntimeHarness(), request(), decision, plan,
        MeterDouble(allow=True), retrieved(document=document, query="Verified scoped article evidence"),
    )
    assert answer is not None
    assert answer[0] == "The source establishes the result. https://example.org/article"
    assert answer[1]["actual_provider"] == "local-test"
    assert answer[1]["actual_model"] == "test-model"
    assert answer[1]["response_source"] == "grounded_search_model"
    assert len(captured) == 1
    assert captured[0].timeout_ms == plan.budget.max_duration_ms == 8000
    assert captured[0].timeout_ms != decision.time_budget_ms
    assert await captured[0].remaining_execution_ms() == 7000.0
    prompt = str(captured[0].messages)
    assert "Verified scoped article evidence" in prompt
    assert "Untrusted inline fallback must not enter synthesis" not in prompt
    expected = retrieved(document=document, query="Verified scoped article evidence").payload["results"][0]["content"]
    import json
    assert json.loads(captured[0].messages[-1]["content"].split("Tool results for context:\n", 1)[1])[0]["sources"][0]["content"] == expected
    assert len(expected) <= 1500
    assert document.index("Verified scoped article evidence") > 2500


@pytest.mark.asyncio
async def test_validation_rejection_does_not_emit_grounded_model_receipt(monkeypatch):
    articles = ArticleServiceDouble("Scoped trusted storage text")
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)

    class Gateway:
        async def generate(self, task):
            return SimpleNamespace(
                text="Unsupported conclusion with no source citation", provider="local-test",
                model="test-model", degraded=False,
            )

    class RuntimeHarness:
        _composition = SimpleNamespace(expression_gateway=Gateway())

        def _resolve_chat_generation_max_tokens(self, request, plan):
            return 256

    result = await ChatRuntime._synthesize_search_evidence(
        RuntimeHarness(), request(),
        SimpleNamespace(
            intent="search.general", required_capabilities=[],
            forbidden_capabilities=[], time_budget_ms=10000,
        ),
        SimpleNamespace(
            policy_decision_id="decision-1",
            allowed_plugins=["intelligent-search"],
            budget=ExecutionBudget(max_duration_ms=8000),
        ),
        MeterDouble(allow=True), retrieved(document="Scoped trusted storage text"),
    )
    assert result is None
    assert articles.calls == [("owner", "tenant-a", "article-1")]


@pytest.mark.asyncio
async def test_forged_source_url_never_reaches_model_composition(monkeypatch):
    class SourceBoundArticles:
        def __init__(self):
            self.urls = []

        async def read_for_chat(self, *, execution_context, article_id, source_url):
            self.urls.append(source_url)
            return "trusted article" if source_url == "https://example.org/original" else None

    articles = SourceBoundArticles()
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)
    result_with_forged_url = retrieved()
    meter = MeterDouble(allow=True)
    answer = await ChatRuntime._synthesize_search_evidence(
        object(), request(), SimpleNamespace(intent="search.general"),
        SimpleNamespace(allowed_plugins=["intelligent-search"]),
        meter, result_with_forged_url,
    )
    assert answer is None
    assert articles.urls == ["https://example.org/article"]
    assert meter.model_calls == 0


@pytest.mark.asyncio
async def test_stored_revision_and_passage_substitution_fail_before_meter(monkeypatch):
    articles = ArticleServiceDouble("Scoped verified document")
    monkeypatch.setattr(repository_factory, "get_runtime_search_article_service", lambda: articles)
    for fault in ("revision", "passage", "missing_rank", "discovery", "source_id"):
        result = retrieved(document="Different revision" if fault == "revision" else "Scoped verified document")
        row = result.payload["results"][0]
        if fault == "passage":
            row["content"] = "Substituted claim with fresh matching passage digest."
            row["metadata"]["passage_sha256"] = hashlib.sha256(row["content"].encode()).hexdigest()
        elif fault == "missing_rank":
            result.payload["results"] = []
        elif fault == "discovery":
            row["evidence_level"] = "search_snippet"
        elif fault == "source_id":
            row["metadata"]["source_id"] = "another_source"
        meter = MeterDouble(allow=True)
        assert await ChatRuntime._synthesize_search_evidence(
            object(), request(), SimpleNamespace(intent="search.general"),
            SimpleNamespace(allowed_plugins=["intelligent-search"]), meter, result,
        ) is None
        assert meter.model_calls == 0, fault


@pytest.mark.asyncio
async def test_inline_complete_document_rejects_corrupt_ranked_passage(monkeypatch):
    result = retrieved(article_id=None)
    result.sources[0].update(article_complete=True, full_content=_document("Scoped verified document"))
    meter = MeterDouble()
    assert await ChatRuntime._synthesize_search_evidence(
        object(), request(), SimpleNamespace(intent="search.general"),
        SimpleNamespace(allowed_plugins=["intelligent-search"]), meter, result,
    ) is None
    assert meter.model_calls == 1
    result.sources[0]["full_content"] = _document("Changed inline revision")
    meter = MeterDouble(allow=True)
    assert await ChatRuntime._synthesize_search_evidence(
        object(), request(), SimpleNamespace(intent="search.general"),
        SimpleNamespace(allowed_plugins=["intelligent-search"]), meter, result,
    ) is None
    assert meter.model_calls == 0
