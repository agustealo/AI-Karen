"""KIS-06B: bounded visible lexical evidence and observed research coverage."""
import hashlib
import time
import unittest
from types import SimpleNamespace

from ai_karen_engine.services.search.evidence_graph_projection import (
    MAX_EVIDENCE_PASSAGE_CHARS, MAX_EVIDENCE_PASSAGES, MAX_EVIDENCE_SOURCES,
    project_search_workspace_evidence,
)
from ai_karen_engine.services.search.search_result_processor import SearchResultProcessor
from ai_karen_engine.services.tooling.internet_capability_service import (
    InternetCapabilityService, InternetExecutionContext, InternetSearchRequest,
)


def page(url, text, title="Report"):
    return {"url": url, "markdown": text, "success": True, "metadata": {"title": title}}


class SearchPassageCoverageTests(unittest.TestCase):
    def setUp(self):
        self.processor = SearchResultProcessor()
        self.service = object.__new__(InternetCapabilityService)
        self.service.processor = self.processor
        self.service.crawler = SimpleNamespace(available=True)

    def response(self, pages, query, mode, *, hits=(), discovered=()):
        request = InternetSearchRequest(query=query, mode=mode)
        return self.service._build_response(
            request=request, mode=mode, strategy={},
            expanded_queries=[f"angle {i}" for i in range(len(hits))] or [query],
            urls=[item["url"] for item in pages], crawl_results=pages,
            processed_chunks=self.processor.process(pages, query),
            discovered_sources=discovered, research_hits=hits,
            start_time=time.perf_counter(), degraded=False, warnings=[],
            execution_context=InternetExecutionContext(),
        )

    def test_long_section_tail_is_ranked_as_exact_delivered_text_in_each_mode(self):
        intro = "A background note lists local records and describes daily observations in detail. " * 45
        tail = "The AI study in the UK used 3 measured examples with detailed control observations."
        document = intro + tail
        source = page("https://example.org/report", document)
        self.assertGreater(document.index(tail), 2500)
        for mode in ("general", "news", "docs", "deep_research"):
            with self.subTest(mode=mode):
                response = self.response([source], "What is AI in the UK 3?", mode,
                                         hits=[[source["url"]]])
                first = response["results"][0]
                self.assertIn(tail, first["content"])
                self.assertLessEqual(len(first["content"]), MAX_EVIDENCE_PASSAGE_CHARS)
                self.assertEqual(first["score"], self.processor._calculate_score(
                    first["content"], {"ai", "uk", "3"}))
                self.assertEqual(first["metadata"]["ranking_basis"], "passage_lexical")
                self.assertEqual(first["metadata"]["evidence_id"], response["sources"][0]["evidence_id"])
                self.assertEqual(response["sources"][0]["content_hash"],
                                 hashlib.sha256(document.encode()).hexdigest())
                projected = project_search_workspace_evidence(response["sources"], response["results"])
                self.assertEqual(projected["results"][0]["content"], first["content"])
                self.assertEqual(projected["results"][0]["ranking_basis"], "passage_lexical")
                # The source preview must now derive from the same selected
                # passage rather than its unrelated article prefix.
                self.assertTrue(first["content"].startswith(response["sources"][0]["snippet"].rstrip("…")))
                self.assertEqual(first["metadata"]["content_hash"], response["sources"][0]["content_hash"])
                self.assertEqual(first["metadata"]["passage_sha256"],
                                 hashlib.sha256(first["content"].encode()).hexdigest())
                forged = {**first, "metadata": {**first["metadata"], "content_hash": "0" * 64}}
                self.assertEqual(project_search_workspace_evidence(response["sources"], [forged])["results"], [])

    def test_direct_coverage_precedes_stuffing_and_title_only_context(self):
        pages = [
            page("https://stuff.example/report", "Jamaica " * 80 + "is discussed in a detailed report."),
            page("https://context.example/report", "The annual data describe measured observations "
                 "and published records which are collected to permit comparisons over time.",
                 title="Jamaica climate"),
            page("https://match.example/report", "Jamaica climate observations are collected "
                 "in a carefully controlled survey measuring local weather and rainfall records."),
            page("https://filler.example/report", "What is the meaning of this note? "
                 "These are general remarks on a long document with many observations."),
        ]
        ranked = self.processor.process(pages, "What is the Jamaica climate?")
        self.assertEqual([row["url"] for row in ranked],
                         [pages[2]["url"], pages[0]["url"], pages[1]["url"]])
        self.assertEqual([row["ranking_basis"] for row in ranked],
                         ["passage_lexical", "passage_lexical", "source_context"])

    def test_source_diversity_respects_passage_and_source_budgets(self):
        dominant = page("https://www.one.example/report", "\n\n".join(
            f"Section {i}: Jamaica climate Jamaica climate Jamaica climate observations document "
            f"local conditions and weather variations for distinct measurement series {i}."
            for i in range(30)))
        same_host = page("https://one.example/other", "Jamaica climate data records local conditions "
                         "and the measurements document weather variations over successive periods.")
        other = [page(f"https://host{i}.example/report", f"Survey {i} observes Jamaica climate "
                      "and describes local conditions with separate field measurements and reports.")
                 for i in range(11)]
        pages = [dominant, same_host, *other]
        response = self.response(pages, "Jamaica climate", "general")
        rows = response["results"]
        self.assertEqual(len(rows), MAX_EVIDENCE_PASSAGES)
        self.assertEqual(len({row["url"] for row in rows}), MAX_EVIDENCE_SOURCES)
        self.assertEqual(rows[0]["url"], dominant["url"])
        self.assertEqual(len({row["url"] for row in rows[:MAX_EVIDENCE_SOURCES]}), MAX_EVIDENCE_SOURCES)
        self.assertNotIn(same_host["url"], [row["url"] for row in rows])
        self.assertEqual(len({row["id"] for row in rows}), len(rows))
        self.assertEqual({row["url"] for row in rows}, {row["url"] for row in response["sources"]})

    def test_revision_selection_and_duplicate_content(self):
        url = "https://one.example/article"
        weaker = page(url, "Jamaica conditions are described in a historical record with details "
                      "on transportation and public services in the municipal district.")
        stronger = page(url, "Jamaica climate measurements record regional weather and rainfall "
                        "patterns in regularly published reports from the local research station.")
        duplicate = page("https://copy.example/article", stronger["markdown"])
        ranked = self.processor.process([weaker, stronger, duplicate], "Jamaica climate")
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0]["content_hash"], hashlib.sha256(stronger["markdown"].encode()).hexdigest())
        self.assertEqual(ranked[0]["url"], url)

    def test_research_counts_exact_direct_passage_links_not_context_or_discovery(self):
        direct = page("https://direct.example/news", "Jamaica climate observations are published "
                      "in regularly updated reports that measure temperature and rainfall variations.")
        context = page("https://context.example/news", "The annual record describes monitoring "
                       "stations and the instrumentation protocols used to ensure correct measurements.",
                       title="Jamaica climate")
        plain = page("https://plain.example/news", "A local report describes transportation "
                     "records and municipal funding decisions over several consecutive periods.")
        snippet = {"url": "https://discovery.example/news", "title": "Jamaica climate",
                   "snippet": "Jamaica climate discovery only."}
        hits = [[direct["url"]], [context["url"]], [plain["url"]], [snippet["url"]], [direct["url"]]]
        response = self.response([direct, context, plain], "Jamaica climate", "deep_research",
                                 hits=hits, discovered=[snippet])
        insight = response["insights"][0]
        self.assertIn("5/5 planned searches attempted", insight)
        self.assertIn("4 linked to at least one fetched source; 2 linked to a selected lexical passage", insight)
        self.assertIn("does not establish complete research or verified claims", insight)
        self.assertTrue(any("partial" in warning for warning in response["diagnostics"]["warnings"]))
        # The first source-first card should not be an earlier acquired
        # context-only page when a stronger ranked source exists.
        reordered = self.response([plain, context, direct], "Jamaica climate", "general")
        self.assertEqual(reordered["sources"][0]["url"], direct["url"])
        response = self.response([context], "Jamaica climate", "deep_research", hits=[[context["url"]]])
        self.assertIn("0 linked to a selected lexical passage", response["insights"][0])
        self.assertTrue(any("lack selected lexical passages" in warning
                            for warning in response["diagnostics"]["warnings"]))

    def test_overlong_unbroken_token_does_not_create_a_false_match(self):
        document = "x" * MAX_EVIDENCE_PASSAGE_CHARS + "AI " + (
            "Observations were published in a regular report describing measured local conditions. " * 3
        )
        ranked = self.processor.process([page("https://example.org/report", document)], "AI")
        self.assertEqual(ranked, [])


if __name__ == "__main__":
    unittest.main()
