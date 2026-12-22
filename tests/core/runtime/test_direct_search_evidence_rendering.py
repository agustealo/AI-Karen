"""Direct capability search responses show source attribution instead of anonymous excerpts."""

from ai_karen_engine.core.runtime.direct_capability_executor import DirectCapabilityExecutor


def test_live_search_passages_have_source_urls():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.general", "Jamaica history", {
        "sources": [{"snippet": "Jamaica became independent in 1962.", "url": "https://example.org/history"}]
    })
    assert "Jamaica became independent in 1962." in text
    assert "Source: https://example.org/history" in text
    assert "not a synthesized answer" in text


def test_anonymous_snippet_does_not_look_cited():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.general", "history", {
        "sources": [{"snippet": "Unsupported anonymous claim"}],
        "summary": "No fetched evidence available",
    })
    assert "Unsupported anonymous claim" not in text
    assert "No fetched evidence available" in text


def test_weather_without_page_link_still_reports_live_measurement():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.weather", "weather Detroit", {
        "extractedData": {
            "city": "Detroit",
            "temperature": "61°F",
            "conditions": "light rain",
        }
    })
    assert "city: Detroit" in text
    assert "temperature: 61°F" in text
    assert "conditions: light rain" in text


def test_evidence_rendering_uses_actual_line_breaks():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.general", "history", {
        "sources": [
            {"snippet": "First claim", "url": "https://example.org/first"},
            {"snippet": "Second claim", "url": "https://example.org/second"},
        ]
    })
    assert "First claim\nSource: https://example.org/first" in text
    assert "\n\nSecond claim\nSource: https://example.org/second" in text
    assert r"\nSource:" not in text


def test_generic_search_excerpt_cannot_pose_as_weather_measurement():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.weather", "Detroit weather", {
        "sources": [{"snippet": "61 F and rain", "url": "https://example.org/blog"}]
    })
    assert text == "Live weather measurements are unavailable from the configured providers."
    assert "61 F" not in text


def test_news_excerpts_preserve_headline_and_provider_publication_time():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.general", "What's the latest in Jamaica news?", {
        "sources": [{
            "title": "Kingston transport announcement",
            "publishedDate": "2026-10-14T12:30:00-05:00",
            "snippet": "The transport agency published an update.",
            "url": "https://example.org/jamaica/transport",
        }]
    })
    assert "Headline: Kingston transport announcement" in text
    assert "Published (provider-reported): 2026-10-14T12:30:00-05:00" in text
    assert "Source: https://example.org/jamaica/transport" in text


def test_missing_publication_date_is_not_invented():
    executor = object.__new__(DirectCapabilityExecutor)
    text = executor._render("search.general", "Jamaica news", {
        "sources": [{
            "title": "Undated article",
            "snippet": "A source excerpt",
            "url": "https://example.org/undated",
        }]
    })
    assert "Headline: Undated article" in text
    assert "Published" not in text


def test_search_result_without_canonical_source_cannot_create_source_or_excerpt():
    executor = object.__new__(DirectCapabilityExecutor)
    payload = {
        "results": [{
            "title": "Jamaica news update",
            "published_at": "2026-10-15T10:00:00Z",
            "snippet": "An article with provider evidence.",
            "url": "https://example.org/jamaica",
        }]
    }
    result = executor._success(
        0.0, "search.general", "latest Jamaica news", payload,
        source="tool", source_id="web_search", attempts=[],
    )
    assert result.success is True
    assert result.sources == []
    assert "An article with provider evidence." not in result.text
    assert "https://example.org/jamaica" not in result.text


def test_search_response_sources_deduplicate_provider_entries():
    executor = object.__new__(DirectCapabilityExecutor)
    original = {"url": "https://example.org/news", "snippet": "Sourced article"}
    payload = {"sources": [original], "results": [dict(original), {
        "url": "https://example.org/unbound", "snippet": "Unbound excerpt",
    }]}
    result = executor._success(
        0.0, "search.general", "Jamaica news", payload,
        source="tool", source_id="web_search", attempts=[],
    )
    assert result.sources == [original]
    assert "Sourced article" in result.text
    assert "Unbound excerpt" not in result.text


def test_search_response_does_not_promote_unsourced_result_to_source():
    executor = object.__new__(DirectCapabilityExecutor)
    result = executor._success(
        0.0, "search.general", "Jamaica news",
        {"results": [{"snippet": "No verifiable link"}]},
        source="tool", source_id="web_search", attempts=[],
    )
    assert result.sources == []
