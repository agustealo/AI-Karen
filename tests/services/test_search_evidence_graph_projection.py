"""Provenance-only search graph contracts.

No mock graph store or inferred claims: inputs are the exact authorized
source/passages response shape that the canonical search service emits.
"""

from ai_karen_engine.services.search.evidence_graph_projection import (
    MAX_EVIDENCE_PASSAGES,
    MAX_EVIDENCE_SOURCES,
    project_search_evidence_graph,
)


def _source(url: str, level: str = "fetched_page") -> dict:
    return {
        "id": "source_0",
        "url": url,
        "title": "Source",
        "evidence_level": level,
    }


def _passage(url: str, content: str = "Verified excerpt") -> dict:
    return {
        "id": "chunk_0",
        "url": url,
        "title": "Passage",
        "content": content,
    }


def test_graph_only_links_passages_to_exact_fetched_source():
    url = "https://example.org/article"
    response = project_search_evidence_graph([_source(url)], [_passage(url)])
    assert response["status"] == "available"
    assert len(response["nodes"]) == 2
    assert len(response["edges"]) == 1
    edge = response["edges"][0]
    assert edge["type"] == "DERIVED_FROM"
    assert edge["verification_state"] == "source_matched"
    assert edge["provenance_url"] == url
    assert edge["from"] != edge["to"]


def test_discovery_only_result_never_claims_fetched_page_provenance():
    url = "https://example.org/discovery"
    response = project_search_evidence_graph(
        [_source(url, "search_snippet")], [_passage(url)]
    )
    assert [node["kind"] for node in response["nodes"]] == ["source"]
    assert response["nodes"][0]["evidence_level"] == "search_snippet"
    assert response["edges"] == []


def test_mismatched_url_cannot_be_related_to_source():
    response = project_search_evidence_graph(
        [_source("https://example.org/a")],
        [_passage("https://example.org/b")],
    )
    assert response["edges"] == []
    assert len(response["nodes"]) == 1


def test_empty_or_invalid_urls_never_create_nodes_or_edges():
    response = project_search_evidence_graph(
        [
            _source("file:///etc/passwd"),
            _source("https://user:pass@example.org/private"),
        ],
        [_passage("file:///etc/passwd")],
    )
    assert response["status"] == "empty"
    assert response["nodes"] == []
    assert response["edges"] == []


def test_stable_ids_dedup_and_bounded_response():
    url = "https://example.org/a"
    duplicate = project_search_evidence_graph(
        [_source(url), _source(url)], [_passage(url), _passage(url)]
    )
    once = project_search_evidence_graph([_source(url)], [_passage(url)])
    assert duplicate["nodes"] == once["nodes"]
    assert duplicate["edges"] == once["edges"]

    sources = [
        _source(f"https://example.org/{i}")
        for i in range(MAX_EVIDENCE_SOURCES + 5)
    ]
    passages = [
        _passage("https://example.org/0", str(i))
        for i in range(MAX_EVIDENCE_PASSAGES + 5)
    ]
    bounded = project_search_evidence_graph(sources, passages)
    assert bounded["truncated"] is True
    assert len(bounded["nodes"]) <= MAX_EVIDENCE_SOURCES + MAX_EVIDENCE_PASSAGES
    assert len(bounded["edges"]) <= MAX_EVIDENCE_PASSAGES


def test_no_claim_or_entity_relationship_inferred_from_text():
    url = "https://example.org/article"
    response = project_search_evidence_graph(
        [_source(url)],
        [_passage(url, "Organization A acquired Organization B")],
    )
    assert {node["kind"] for node in response["nodes"]} == {"source", "passage"}
    assert {edge["type"] for edge in response["edges"]} == {"DERIVED_FROM"}


def test_workspace_keeps_ranked_passages_and_only_exact_source_relationships():
    from ai_karen_engine.services.search.evidence_graph_projection import (
        project_search_workspace_evidence,
    )

    url = "https://example.org/article"
    snippet_url = "https://example.org/discovery"
    result = project_search_workspace_evidence(
        [_source(url), _source(snippet_url, "search_snippet")],
        [
            {**_passage(url, "First"), "score": 0.9, "metadata": {"unsafe": "ignored"}},
            {**_passage(url, "Second"), "id": "second", "score": 0.7},
            {**_passage(snippet_url, "Discovery"), "id": "snippet"},
            {**_passage("https://unmatched.example/private"), "id": "unmatched"},
            {**_passage(url, "Discovery-only"), "id": "not-fetched",
             "metadata": {"evidence_level": "search_snippet"}},
            {**_passage(url, "Duplicate"), "id": "second"},
        ],
    )
    assert [row["id"] for row in result["results"]] == [
        "chunk_0", "second", "snippet", "not-fetched",
    ]
    assert result["results"][0]["score"] == 0.9
    assert "metadata" not in result["results"][0]
    assert len(result["evidenceGraph"]["edges"]) == 2
    assert all(edge["provenance_url"] == url for edge in result["evidenceGraph"]["edges"])


def test_workspace_projection_bounds_passages_and_rejects_malformed_rows():
    from ai_karen_engine.services.search.evidence_graph_projection import (
        project_search_workspace_evidence,
    )

    url = "https://example.org/article"
    rows = [None, {**_passage(url, " "), "id": "empty"}] + [
        {**_passage(url, "x" * 5000), "id": str(i), "score": float("inf")}
        for i in range(MAX_EVIDENCE_PASSAGES)
    ]
    result = project_search_workspace_evidence([_source(url)], rows)
    assert len(result["results"]) == MAX_EVIDENCE_PASSAGES - 2
    assert result["evidenceGraph"]["truncated"] is True
    assert all(len(row["content"]) == 1500 and "score" not in row for row in result["results"])


def test_workspace_diagnostics_preserve_observation_and_reject_unvalidated_data():
    from ai_karen_engine.services.search.evidence_graph_projection import (
        project_search_workspace_evidence,
    )

    diag = {
        "mode": "news", "status": "ok", "strategy": "default", "degraded": True,
        "latencyMs": 220, "sourceCount": 2, "urlsFound": 3, "pagesCrawled": 1,
        "chunksProduced": 4, "warnings": ["One crawl failed"], "secret": "ignored",
    }
    crawl = {
        "enabled": True, "engine": "crawl4ai", "status": "degraded",
        "pages_requested": 2, "pages_succeeded": 1, "pages_failed": 1,
        "latency_ms": 120, "capabilities": {"deep_traversal": False, "unknown": True},
        "degraded": True, "degradation_reason": "One crawl failed", "secret": "ignored",
    }
    acquisition = {"mode": "news", "diagnostics": diag, "crawl": crawl, "insights": ["Observed evidence"]}
    projected = project_search_workspace_evidence([], [], acquisition=acquisition)
    assert projected["diagnostics"] == {k: v for k, v in diag.items() if k != "secret"}
    assert projected["crawl"] == {
        **{k: v for k, v in crawl.items() if k not in ("secret", "capabilities")},
        "capabilities": {"deep_traversal": False},
    }
    assert projected["insights"] == acquisition["insights"]
    invalid = project_search_workspace_evidence([], [], acquisition={
        **acquisition, "diagnostics": {**diag, "mode": "docs"},
        "crawl": {**crawl, "pages_requested": True},
    })
    assert "diagnostics" not in invalid and "crawl" not in invalid
