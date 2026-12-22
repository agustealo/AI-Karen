"""General search requests must acquire pages, not only discovery snippets."""

from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetSearchRequest,
)


def test_general_search_defaults_to_a_bounded_page_crawl():
    request = InternetSearchRequest.from_payload("pgvector docs", {"mode": "general"})
    assert request.crawl_enabled is True
    assert request.crawl_max_pages == 1
    assert request.crawl_max_depth == 0


def test_general_search_crawl_stays_within_the_requested_result_count():
    request = InternetSearchRequest.from_payload(
        "pgvector docs", {"mode": "general", "max_urls": 2},
    )
    assert request.crawl_enabled is True
    assert request.crawl_max_pages == 1


def test_explicit_crawl_disable_is_respected():
    request = InternetSearchRequest.from_payload(
        "pgvector docs", {"mode": "general", "crawl_enabled": False},
    )
    assert request.crawl_enabled is False


def test_explicit_crawl_policy_is_respected():
    request = InternetSearchRequest.from_payload(
        "pgvector docs",
        {"mode": "general", "crawl": {"enabled": False, "max_pages": 4}},
    )
    assert request.crawl_enabled is False
    assert request.crawl_max_pages == 4


def test_non_search_modes_do_not_gain_an_implicit_crawl():
    request = InternetSearchRequest.from_payload("pgvector docs", {"mode": "docs"})
    assert request.crawl_enabled is False
    request = InternetSearchRequest.from_payload(
        "What is the weather?", {"mode": "weather"},
    )
    assert request.crawl_enabled is False
