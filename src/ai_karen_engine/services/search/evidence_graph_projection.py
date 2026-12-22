"""Read-only evidence relationship projection for authorized search responses.

This is not the durable memory graph or an entity/claim extraction engine.
It exposes only exact URL provenance between source records and passages
already selected by InternetCapabilityService. Never invent semantic edges.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

MAX_EVIDENCE_SOURCES = 10
MAX_EVIDENCE_PASSAGES = 12
MAX_EVIDENCE_PASSAGE_CHARS = 1500


def _url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if len(candidate) > 2048:
        return None
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    return candidate


def _id(kind: str, key: str) -> str:
    return f"{kind}_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}"


def bound_ranked_search_passages(
    sources: object, passages: object,
) -> Iterator[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """Join the canonical producer's ranked rows to exact selected revisions.

    This is a receipt consistency check, not acquisition or claim verification.
    The caller must already own an authorized successful retrieval.
    """
    if not isinstance(sources, list) or not isinstance(passages, list):
        return
    by_url: dict[str, Mapping[str, Any]] = {}
    ambiguous: set[str] = set()
    for source in sources[:MAX_EVIDENCE_SOURCES]:
        if not isinstance(source, Mapping):
            continue
        url = _url(source.get("url"))
        if url is None or url != source.get("url"):
            continue
        if url in by_url:
            ambiguous.add(url)
        by_url[url] = source
    seen_ids: set[str] = set()
    for passage in passages[:MAX_EVIDENCE_PASSAGES]:
        if not isinstance(passage, Mapping):
            continue
        url = _url(passage.get("url"))
        source = by_url.get(url) if url is not None else None
        metadata = passage.get("metadata")
        if source is None or url in ambiguous or url != passage.get("url") or not isinstance(metadata, Mapping):
            continue
        digest = source.get("content_hash")
        passage_id = passage.get("id")
        content = passage.get("content")
        score = passage.get("score")
        if (
            source.get("evidence_level") != "fetched_page"
            or passage.get("evidence_level") != "fetched_page"
            or metadata.get("evidence_level") != "fetched_page"
            or metadata.get("ranking_basis") not in ("passage_lexical", "source_context")
            or not isinstance(digest, str) or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or metadata.get("content_hash") != digest
            or any(
                not isinstance(source.get(key), str) or not source[key]
                or metadata.get(other) != source[key]
                for key, other in (("id", "source_id"), ("evidence_id", "evidence_id"))
            )
            or not isinstance(passage_id, str) or not 0 < len(passage_id) <= 256
            or passage_id in seen_ids
            or not isinstance(content, str) or not content.strip()
            or len(content) > MAX_EVIDENCE_PASSAGE_CHARS
            or metadata.get("passage_sha256") != hashlib.sha256(content.encode("utf-8")).hexdigest()
            or type(score) not in (int, float) or not 0 < score <= 1e9
            or not math.isfinite(score)
        ):
            continue
        seen_ids.add(passage_id)
        yield source, passage


def project_search_evidence_graph(
    sources: Sequence[Mapping[str, Any]],
    passages: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Make a bounded evidence-only graph from an already-authorized search result.

    The only edge type is DERIVED_FROM. It is emitted when a fetched-page
    passage has exactly the same source URL. Search-snippet-only links and
    unmatched passages never imply the underlying page was verified.
    """
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    fetched_by_url: dict[str, str] = {}
    observed_urls: set[str] = set()

    for source in sources[:MAX_EVIDENCE_SOURCES]:
        url = _url(source.get("url"))
        if not url or url in observed_urls:
            continue
        observed_urls.add(url)
        level = (
            "fetched_page"
            if source.get("evidence_level") == "fetched_page"
            else "search_snippet"
        )
        node_id = _id("source", url)
        nodes.append(
            {
                "id": node_id,
                "kind": "source",
                "label": str(source.get("title") or url)[:180],
                "url": url,
                "evidence_level": level,
                "article_id": (
                    source.get("article_id")
                    if isinstance(source.get("article_id"), str)
                    else None
                ),
                "published_at": (
                    source.get("publishedDate")
                    if isinstance(source.get("publishedDate"), str)
                    else None
                ),
            }
        )
        if level == "fetched_page":
            fetched_by_url[url] = node_id

    seen_passage_ids: set[str] = set()
    for passage in passages[:MAX_EVIDENCE_PASSAGES]:
        url = _url(passage.get("url"))
        if not url or url not in fetched_by_url:
            continue
        raw_key = str(passage.get("id") or "")
        raw_content = str(passage.get("content") or passage.get("snippet") or "")
        passage_id = _id("passage", f"{url}\0{raw_key}\0{raw_content[:512]}")
        if passage_id in seen_passage_ids:
            continue
        seen_passage_ids.add(passage_id)
        nodes.append(
            {
                "id": passage_id,
                "kind": "passage",
                "label": str(passage.get("title") or "Retrieved passage")[:180],
                "url": url,
                "evidence_level": "fetched_page",
            }
        )
        source_id = fetched_by_url[url]
        edges.append(
            {
                "id": _id("edge", f"{passage_id}\0{source_id}"),
                "from": passage_id,
                "to": source_id,
                "type": "DERIVED_FROM",
                "provenance_url": url,
                "verification_state": "source_matched",
            }
        )

    return {
        "version": 1,
        "kind": "retrieval_evidence",
        "status": "available" if nodes else "empty",
        "nodes": nodes,
        "edges": edges,
        "truncated": (
            len(sources) > MAX_EVIDENCE_SOURCES
            or len(passages) > MAX_EVIDENCE_PASSAGES
        ),
    }


def project_search_workspace_evidence(
    sources: Sequence[Mapping[str, Any]],
    passages: object,
    *,
    acquisition: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Bound the live workspace projection to sources delivered by ChatRuntime.

    Do not copy adapter metadata, crawler bodies, or precomputed edges. Keep
    ranked passages in the producer's order and reuse the evidence graph owner.
    This response-only projection is not a persisted presentation envelope.
    """
    source_rows = [
        source for source in sources
        if isinstance(source, Mapping) and _url(source.get("url"))
    ]
    source_urls = {_url(source.get("url")) for source in source_rows}
    ranked: list[dict[str, Any]] = []
    fetched_passages: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    rows = passages if isinstance(passages, list) else []
    bound_rows = {id(passage) for _, passage in bound_ranked_search_passages(source_rows, rows)}
    for passage in rows[:MAX_EVIDENCE_PASSAGES]:
        if not isinstance(passage, Mapping):
            continue
        metadata = passage.get("metadata")
        if isinstance(metadata, Mapping) and metadata.get("ranking_basis") is not None and id(passage) not in bound_rows:
            continue
        url = _url(passage.get("url"))
        if url is None or url not in source_urls:
            continue
        passage_id = passage.get("id")
        if not isinstance(passage_id, str) or not passage_id or len(passage_id) > 256 or passage_id in seen_ids:
            continue
        row: dict[str, Any] = {"id": passage_id, "url": url}
        for key, limit in (("title", 180), ("snippet", 280), ("content", MAX_EVIDENCE_PASSAGE_CHARS)):
            value = passage.get(key)
            if isinstance(value, str):
                row[key] = value[:limit]
        if not any(row.get(key, "").strip() for key in ("snippet", "content")):
            continue
        row["title"] = row.get("title") or url
        score = passage.get("score")
        if type(score) in (int, float) and -1e9 <= score <= 1e9 and math.isfinite(score):
            row["score"] = score
        seen_ids.add(passage_id)
        ranked.append(row)
        if id(passage) in bound_rows:
            row["ranking_basis"] = metadata["ranking_basis"]
        if not isinstance(metadata, Mapping) or metadata.get("evidence_level") != "search_snippet":
            fetched_passages.append(row)
    graph = project_search_evidence_graph(source_rows, fetched_passages)
    graph["truncated"] = graph["truncated"] or len(rows) > MAX_EVIDENCE_PASSAGES
    result = {"results": ranked, "evidenceGraph": graph}
    if acquisition is not None:
        result.update(_project_workspace_diagnostics(acquisition))
    return result


def _project_workspace_diagnostics(acquisition: Mapping[str, Any]) -> dict[str, Any]:
    """Allowlist observed acquisition data; never manufacture counters."""
    def count(value: object) -> bool:
        return type(value) is int and 0 <= value <= (2 ** 53 - 1)

    def texts(value: object) -> list[str]:
        return [item[:512] for item in value[:8] if isinstance(item, str)] if isinstance(value, list) else []

    projected: dict[str, Any] = {}
    diag = acquisition.get("diagnostics")
    metrics = ("latencyMs", "sourceCount", "urlsFound", "pagesCrawled", "chunksProduced")
    if (
        isinstance(diag, Mapping)
        and diag.get("mode") == acquisition.get("mode")
        and diag.get("status") in ("ok", "degraded")
        and isinstance(diag.get("strategy"), str)
        and type(diag.get("degraded")) is bool
        and all(count(diag.get(key)) for key in metrics)
    ):
        projected["diagnostics"] = {
            "mode": diag["mode"], "status": diag["status"],
            "strategy": diag["strategy"][:100], "degraded": diag["degraded"],
            "warnings": texts(diag.get("warnings")),
            **{key: diag[key] for key in metrics},
        }
    crawl = acquisition.get("crawl")
    counters = ("pages_requested", "pages_succeeded", "pages_failed", "latency_ms")
    if (
        isinstance(crawl, Mapping)
        and crawl.get("engine") in ("crawl4ai", "unavailable")
        and crawl.get("status") in ("ok", "degraded")
        and type(crawl.get("enabled")) is bool
        and type(crawl.get("degraded")) is bool
        and all(count(crawl.get(key)) for key in counters)
        and isinstance(crawl.get("capabilities"), Mapping)
        and type(crawl["capabilities"].get("deep_traversal")) is bool
    ):
        projected["crawl"] = {
            "engine": crawl["engine"], "status": crawl["status"],
            "enabled": crawl["enabled"], "degraded": crawl["degraded"],
            "capabilities": {"deep_traversal": crawl["capabilities"]["deep_traversal"]},
            **{key: crawl[key] for key in counters},
            **({"degradation_reason": crawl["degradation_reason"][:512]}
               if isinstance(crawl.get("degradation_reason"), str) else {}),
        }
    if isinstance(acquisition.get("insights"), list):
        projected["insights"] = texts(acquisition["insights"])
    return projected
