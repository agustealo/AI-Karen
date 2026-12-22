"""KIS-06A: exact selected source provenance, no live crawling or inference."""
import hashlib
import time
import unittest
from types import SimpleNamespace

from ai_karen_engine.services.search.search_result_processor import SearchResultProcessor
from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService, InternetExecutionContext, InternetSearchRequest,
)


def page(url, text, **extra):
    return {"url": url, "markdown": text, "success": True, "metadata": {"title": "Source"}, **extra}


class SearchSourceEvidenceBindingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = object.__new__(InternetCapabilityService)
        self.service.processor = SearchResultProcessor()
        self.service.crawler = SimpleNamespace(available=True)

    def response(self, pages, *, chunks=None, discovered=(), status="ok"):
        request = InternetSearchRequest(query="Jamaica climate", mode="general")
        return self.service._build_response(
            request=request, mode="general", strategy={}, expanded_queries=[request.query],
            urls=[item["url"] for item in pages], crawl_results=pages,
            processed_chunks=self.service.processor.process(pages, request.query) if chunks is None else chunks,
            discovered_sources=discovered, start_time=time.perf_counter(), degraded=False,
            warnings=[], execution_context=InternetExecutionContext(), status=status,
        )

    def assert_binding(self, response):
        sources = {item["id"]: item for item in response["sources"]}
        for result in response["results"]:
            source = sources[result["metadata"]["source_id"]]
            self.assertEqual(result["url"], source["url"])
            self.assertEqual(result["metadata"]["evidence_id"], source["evidence_id"])
            self.assertEqual(result["evidence_level"], source["evidence_level"])
        for citation in response["citations"]:
            source = sources[citation["sourceId"]]
            self.assertEqual(source["evidence_level"], "fetched_page")
            self.assertEqual(citation["url"], source["url"])
            self.assertEqual(citation["evidence_id"], source["evidence_id"])
            self.assertEqual(citation["metadata"]["evidence_level"], "fetched_page")

    def test_only_delivered_fetched_records_can_produce_citations_or_ranked_passages(self):
        rejected = page("https://example.org/menu", "Related posts: Jamaica climate " * 12)
        actual = page("https://example.org/actual",
                      "Main menu\n\nJamaica climate studies provide a detailed description of regional rainfall patterns "
                      "and regularly measured temperature changes throughout the island.")
        hidden = page("https://example.org/not-selected",
                      "Jamaica climate rainfall and climate observations are important to Jamaica, "
                      "with detailed community observations and regular weather station updates.")
        chunks = self.service.processor.process([actual, hidden], "Jamaica climate")
        response = self.response([rejected, actual], chunks=chunks, discovered=[
            {"url": hidden["url"], "title": "Discovery headline", "snippet": "Search result only."},
        ])
        self.assert_binding(response)
        self.assertEqual([item["url"] for item in response["citations"]], [actual["url"]])
        self.assertEqual([item["url"] for item in response["results"]], [actual["url"]])
        self.assertNotIn("Main menu", response["citations"][0]["snippet"])
        self.assertNotIn(rejected["url"], [item["url"] for item in response["sources"]])
        self.assertEqual(response["sources"][0]["content_hash"],
                         hashlib.sha256(actual["markdown"].encode()).hexdigest())
        self.assertEqual(response["sources"][1]["evidence_level"], "search_snippet")

    def test_source_budget_preserves_high_ranked_late_source_and_drops_orphans(self):
        pages = [
            page(f"https://example.org/{i}",
                 f"Article {i} describes a local transportation project with details about municipal roads "
                 "and public services offered in a small neighborhood over a long period.")
            for i in range(11)
        ]
        best = page("https://example.org/best",
                    "Jamaica climate rainfall patterns are tracked by Jamaica climate researchers. "
                    "Jamaica climate measurements help researchers understand regional rainfall risks.")
        pages.append(best)
        response = self.response(pages)
        self.assert_binding(response)
        self.assertEqual(len(response["sources"]), 10)
        self.assertEqual(response["results"][0]["url"], best["url"])
        self.assertEqual(response["sources"][0]["url"], best["url"])
        self.assertEqual({item["url"] for item in response["citations"]},
                         {item["url"] for item in response["sources"]})
        self.assertNotIn(pages[10]["url"], [item["url"] for item in response["citations"]])

    def test_same_url_different_document_revision_cannot_share_passage_provenance(self):
        url = "https://example.org/research"
        first = page(url, "Jamaica climate measurements appear in this first report. It discusses local "
                     "transportation and historical records alongside occasional weather notes.")
        second = page(url, "Jamaica climate measurements are tracked by Jamaica climate scientists. "
                      "Jamaica climate models use regular rainfall observations and published weather records.")
        # Exercise the response fence independently of upstream diversity:
        # intentionally pass both ranked document revisions to the service.
        chunks = self.service.processor._rank(
            self.service.processor._chunk([first, second]), "Jamaica climate",
        )
        self.assertEqual(len(chunks), 2)
        response = self.response([first, second], chunks=chunks)
        self.assert_binding(response)
        self.assertEqual(len(response["sources"]), 1)
        self.assertEqual(len(response["results"]), 1)
        selected = response["sources"][0]
        self.assertEqual(selected["content_hash"], chunks[0]["content_hash"])
        self.assertEqual(response["results"][0]["content"], chunks[0]["content"])
        self.assertNotEqual(chunks[0]["content_hash"], chunks[1]["content_hash"])
        self.assertNotIn(chunks[1]["content"], response["citations"][0]["snippet"])

    def test_discovery_only_has_cleansed_preview_no_article_citation_or_invented_score(self):
        url = "https://example.org/discovery"
        response = self.response([], discovered=[
            {"url": url, "title": "Headline", "snippet": "<script>malicious</script> <b>Reported headline</b>.",
             "id": "caller-supplied", "evidence_level": "fetched_page", "full_content": "forged"},
        ])
        self.assert_binding(response)
        self.assertFalse(response["citations"])
        source = response["sources"][0]
        self.assertEqual(source["id"], "source_0")
        self.assertEqual(source["evidence_level"], "search_snippet")
        self.assertEqual(source["snippet"], "Reported headline.")
        self.assertNotIn("full_content", source)
        self.assertNotIn("markdown", source)
        self.assertNotIn("score", response["results"][0])
        self.assertFalse(response["evidenceGraph"]["edges"])

    async def test_general_redirect_uses_final_destination_for_source_and_citation(self):
        seed = "https://example.org/old"
        final = "https://example.org/new"
        text = "Jamaica climate observations provide detailed measurements of rainfall and regional temperature. "                "These observations are collected regularly by local weather stations."
        class Crawler:
            available = True
            async def fetch_many(self, urls, **kwargs):
                return [page(seed, text, final_url=final)]
        self.service.crawler = Crawler()
        request = InternetSearchRequest(query="Jamaica climate", mode="general")
        acquired = await self.service._crawl_many([seed], request)
        self.assertEqual([item["url"] for item in acquired], [final])
        response = self.response(acquired, discovered=[
            {"url": seed, "title": "Original link", "snippet": "Reported search snippet"},
        ])
        self.assert_binding(response)
        self.assertEqual([item["url"] for item in response["citations"]], [final])
        self.assertEqual(response["results"][0]["url"], final)
        self.assertEqual(response["sources"][1]["evidence_level"], "search_snippet")

    def test_denied_response_cannot_project_stale_records(self):
        response = self.response([
            page("https://example.org/stale", "Jamaica climate observations provide detailed public reports "
                 "of regional rainfall patterns and changing weather conditions for the whole island.")
        ], status="permission_denied")
        for field in ("sources", "results", "citations"):
            self.assertEqual(response[field], [])
        self.assertEqual(response["evidenceGraph"]["nodes"], [])
