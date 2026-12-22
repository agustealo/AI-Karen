"""Canonical search document chunking, boilerplate rejection, and lexical ranking."""

from __future__ import annotations

import hashlib
import html
import logging
import re
from typing import Any, Dict, Iterator, List
from urllib.parse import urlparse

from .evidence_graph_projection import (
    MAX_EVIDENCE_PASSAGE_CHARS, MAX_EVIDENCE_PASSAGES, MAX_EVIDENCE_SOURCES,
)
from .search_query_planner import SearchQueryPlanner

logger = logging.getLogger(__name__)

_MARKDOWN_IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(r"\[([^\]\n]+)\]\((?:\\.|[^)\n])*\)", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s)]+", re.IGNORECASE)
_WORD = re.compile(r"\b\w+\b", re.UNICODE)
# Conservative lexical scaffolding only: retain negations, dates, numeric
# versions, comparison terms and technical identifiers. No semantic inference.
_QUERY_STOP_WORDS = frozenset(
    "a an the and or of in to for on is are was were what how when where which "
    "who me you can could would should with about this that it by as from "
    "please tell give show find".split()
)
_TAG = re.compile(r"<[^>\n]{1,500}>")
_UNTRUSTED_HTML_BLOCK = re.compile(
    r"<(script|style|nav|aside|footer)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_INLINE_CITATION = re.compile(r"\[(?:\d+|citation needed|edit)\]", re.IGNORECASE)
_NAVIGATION = re.compile(
    r"^(?:jump to content|main menu|navigation|personal tools|contribute|"
    r"contents|toggle the table of contents|tools|print/export|in other projects|"
    r"appearance|languages|edit links|from wikipedia|read|view history|"
    r"create account|log in|donate|sidebar|move to sidebar|hide)$",
    re.IGNORECASE,
)
# Page furniture is NOT evidence, regardless of how many tokens it contains.
# Match section starts only, never reject a factual paragraph just because it
# mentions "references" or "navigation" in the middle of a sentence.
_BOILERPLATE_START = re.compile(
    r"^(?:related posts?|recommended articles?|reader interactions?|"
    r"leave a reply|cancel reply|recent posts?|this day in history|"
    r"references(?:\s*\[edit\]|\s*\d+[.)]|:)|"
    r"notes(?:\s*\[edit\]|\s*\d+[.)]|:)|"
    r"external links|see also|further reading|"
    r"navigation|personal tools|tools|print/export|appearance|"
    r"main menu|jump to content|table of contents|posted in|"
    r"edit links|in other projects)(?:\s|:|\[|$)",
    re.IGNORECASE,
)

def _plain_text(text: str) -> str:
    """Canonical display/evidence text; never render untrusted markup."""
    normalized = html.unescape(str(text or ""))
    normalized = _UNTRUSTED_HTML_BLOCK.sub(" ", normalized)
    normalized = _MARKDOWN_IMAGE.sub("", normalized)
    normalized = _MARKDOWN_LINK.sub(lambda match: match.group(1), normalized)
    normalized = _TAG.sub(" ", normalized)
    normalized = _INLINE_CITATION.sub("", normalized)
    normalized = _URL.sub("", normalized)
    normalized = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", normalized)
    normalized = re.sub(r"(?m)^\s{0,3}>\s?", "", normalized)
    normalized = re.sub(r"\*\*(\S(?:.*?\S)?)\*\*", r"\1", normalized)
    # Preserve __init__, _field_name and ** operators in technical docs.
    normalized = normalized.replace(chr(96), "")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"[ \t]*\n[ \t]*", "\n", normalized)
    # Removing HTML tags can leave spaces before punctuation. Do not alter
    # meaningful operators or identifiers in technical source text.
    normalized = re.sub(r" +([,.;:!?])", r"\1", normalized)
    return normalized.strip()


def _is_article_content(section: str) -> bool:
    """Reject navigation, recommendations and footnotes before ranking."""
    stripped = section.strip()
    if not stripped:
        return False
    raw_lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    first = _plain_text(raw_lines[0]).strip(" *#.:") if raw_lines else ""
    if _BOILERPLATE_START.match(first) or _NAVIGATION.fullmatch(first):
        return False
    plain = _plain_text(stripped)
    if len(plain) < 90:
        return False
    # Reject link-heavy directories and headings dressed as page content.
    link_count = len(_MARKDOWN_LINK.findall(stripped)) + len(_MARKDOWN_IMAGE.findall(stripped))
    if link_count >= 3 and (
        link_count * 40 > len(plain)
        or (len(raw_lines) > 2 and
            sum(line.startswith(("* ", "- ", "![", "[ ")) for line in raw_lines) * 2 >= len(raw_lines))
    ):
        return False
    sentences = re.findall(r"[.!?](?:\s|$)", plain)
    if not sentences and len(plain.split()) < 28:
        return False
    return True


class SearchResultProcessor:
    """One canonical owner for search chunk extraction and lexical relevance."""

    def process(self, results: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        if not results:
            return []
        return self._select_passages(
            self._rank(self._deduplicate(self._chunk(results)), query)
        )

    @staticmethod
    def clean_excerpt(text: str, limit: int = MAX_EVIDENCE_PASSAGE_CHARS) -> str:
        """Bounded, presentation-safe text for user-visible discovery excerpts."""
        if not isinstance(text, str) or limit <= 0:
            return ""
        cleaned = " ".join(_plain_text(text[: max(limit * 5, 2000)]).split())
        if _BOILERPLATE_START.match(cleaned):
            return ""
        return cleaned[:limit].rstrip()

    def readable_preview(self, result: Dict[str, Any], limit: int = 12000) -> str:
        """Return source article prose, not the original web page chrome.

        This is only a preview; provenance and full document storage remain
        separate. Results are sourced from the same filter as evidence ranking.
        """
        if limit <= 0:
            return ""
        paragraphs: List[str] = []
        used: set[str] = set()
        length = 0
        for chunk in self._chunk([result]):
            paragraph = chunk["content"]
            fingerprint = hashlib.sha256(paragraph.casefold().encode()).hexdigest()
            if fingerprint in used:
                continue
            used.add(fingerprint)
            if length + len(paragraph) + 2 > limit:
                if not paragraphs:
                    paragraphs.append(paragraph[:limit].rstrip())
                break
            paragraphs.append(paragraph)
            length += len(paragraph) + 2
        return "\n\n".join(paragraphs)

    @staticmethod
    def document_text(result: Dict[str, Any]) -> str:
        """Exact selected document representation shared by rank and source projection."""
        return str(result.get("markdown") or result.get("text") or "")

    def _chunk(self, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        chunks: List[Dict[str, Any]] = []
        for result in results:
            document = self.document_text(result)
            url = str(result.get("url") or "")
            if not document or not urlparse(url).netloc:
                continue
            content_hash = hashlib.sha256(document.encode()).hexdigest()
            url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
            bounded = document[:500_000]
            if (len(document) > len(bounded) and not bounded[-1].isspace()
                    and not document[len(bounded)].isspace()):
                # Do not turn a clipped token at the acquisition limit into
                # an invented exact lexical match. Scan once, from the end.
                boundary = next((i for i in range(len(bounded) - 1, -1, -1)
                                 if bounded[i].isspace()), -1)
                bounded = bounded[:boundary + 1]
            for index, section in enumerate(re.split(r"\n\s*\n", bounded)):
                if not _is_article_content(section):
                    continue
                content = _plain_text(section)
                for window_index, passage in enumerate(self._passage_windows(content)):
                    chunks.append({
                        "url": url,
                        "content_hash": content_hash,
                        "content": passage,
                        "source_metadata": result.get("metadata", {}),
                        "chunk_id": f"{url_hash}_{content_hash}_{index}_{window_index}",
                    })
        return chunks

    @staticmethod
    def _passage_windows(content: str) -> Iterator[str]:
        """Rank the exact bounded text delivered, including long-section tails.

        Split at whitespace, not within identifiers. An unbroken token larger
        than the public evidence limit cannot be delivered faithfully; skip it
        rather than inventing a matching token by clipping it.
        """
        start = 0
        while start < len(content):
            end = min(start + MAX_EVIDENCE_PASSAGE_CHARS, len(content))
            if end < len(content) and not content[end].isspace():
                boundary = max((match.start() for match in re.finditer(
                    r"\s", content[start:end]
                )), default=-1)
                if boundary < 0:
                    remainder = re.search(r"\s", content[end:])
                    if remainder is None:
                        break
                    start = end + remainder.end()
                    continue
                end = start + boundary
            passage = content[start:end].strip()
            if passage:
                yield passage
            start = end
            while start < len(content) and content[start].isspace():
                start += 1

    def _deduplicate(self, chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen: set[str] = set()
        unique = []
        for chunk in chunks:
            fingerprint = hashlib.sha256(" ".join(chunk["content"].casefold().split()).encode()).hexdigest()
            if fingerprint not in seen:
                seen.add(fingerprint)
                unique.append(chunk)
        return unique

    def _rank(self, chunks: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        terms = {
            word.casefold()
            for word in _WORD.findall(SearchQueryPlanner.normalize_query(query))
            if (len(word) >= 2 or word.isdigit() or word.isupper())
            and word.casefold() not in _QUERY_STOP_WORDS
        }
        ranked = []
        for chunk in chunks:
            matched = len(terms.intersection(_WORD.findall(chunk["content"].casefold())))
            score = self._calculate_score(chunk["content"], terms)
            context = str((chunk.get("source_metadata") or {}).get("title") or "") + " " + urlparse(chunk["url"]).path.replace("_", " ")
            # Article-level context is a useful hint, not a passage match.
            if score == 0 and self._calculate_score(context, terms) > 0:
                score = 0.5
            if score > 0:
                chunk["score"] = score
                chunk["ranking_basis"] = "passage_lexical" if matched else "source_context"
                chunk["_matched_terms"] = matched
                ranked.append(chunk)
        return sorted(ranked, key=lambda item: (item["_matched_terms"], item["score"]), reverse=True)

    @staticmethod
    def _select_passages(ranked: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Reserve bounded space for distinct directly matching source URLs.

        Prefer a new host, then another URL, then repeated passages. The
        strongest direct match stays first. Host diversity is not publisher
        independence. Title/path context never displaces direct matches.
        """
        revisions: Dict[str, str] = {}
        direct, contextual = [], []
        for chunk in ranked:
            url = chunk["url"]
            digest = chunk["content_hash"]
            if revisions.setdefault(url, digest) != digest:
                continue
            (direct if chunk["ranking_basis"] == "passage_lexical" else contextual).append(chunk)

        selected: List[Dict[str, Any]] = []
        selected_ids: set[str] = set()
        urls: set[str] = set()
        hosts: set[str] = set()

        def host(chunk: Dict[str, Any]) -> str:
            return (urlparse(chunk["url"]).hostname or "").casefold().removeprefix("www.")

        def add(chunk: Dict[str, Any]) -> None:
            url = chunk["url"]
            if len(selected) >= MAX_EVIDENCE_PASSAGES or chunk["chunk_id"] in selected_ids:
                return
            if url not in urls and len(urls) >= MAX_EVIDENCE_SOURCES:
                return
            selected.append(chunk)
            selected_ids.add(chunk["chunk_id"])
            urls.add(url)
            hosts.add(host(chunk))

        for candidates in (direct, contextual):
            for chunk in candidates:
                if host(chunk) not in hosts:
                    add(chunk)
            for chunk in candidates:
                if chunk["url"] not in urls:
                    add(chunk)
            for chunk in candidates:
                add(chunk)
        return selected

    def _calculate_score(self, content: str, query_words: set[str]) -> float:
        frequencies: Dict[str, int] = {}
        for word in _WORD.findall(content.casefold()):
            frequencies[word] = frequencies.get(word, 0) + 1
        if not query_words:
            return 0.0
        matched = sum(1 for word in query_words if frequencies.get(word, 0))
        if not matched:
            return 0.0
        raw_score = float(sum(min(frequencies.get(word, 0), 5) for word in query_words))
        coverage = matched / len(query_words)
        score = raw_score * coverage
        if content.startswith("#"):
            score *= 1.5
        total_terms = sum(frequencies.values())
        if len(frequencies) > 1 and total_terms > 10:
            score = round(score / (1.0 + 0.005 * (total_terms - 10)), 4)
        return score
