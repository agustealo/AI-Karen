"""Bounded deterministic extraction from acquired pages; never performs I/O."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

MAX_FIELDS = 12
MAX_TEXT_CHARS = 64_000
MAX_HTML_CHARS = 256_000
MAX_VALUE_CHARS = 512

# Literal tokens and character classes, optionally a single capture. A repeated
# atom may only be terminal, so patterns cannot request nested/ambiguous
# repetition, backreferences, lookarounds or arbitrary regex programs.
_ATOM = r"(?:\\[dDsSwW.\\\\+*?{}|()\[\]^$-]|\[(?:\\[dDsSwW\\\\\]\-]|[^\[\]\\\r\n]){1,64}\]|[^\\\[\]()+*?{}|.^$\r\n])"
_PATTERN = re.compile(rf"\^?(?:{_ATOM}*\({_ATOM}+(?:\+)?\)|{_ATOM}+(?:\+)?)")
_CSS = re.compile(r"(?:[A-Za-z][\w-]*)?(?:[.#][A-Za-z_][\w-]*)*", re.ASCII)
_XPATH = re.compile(r"/{1,2}[A-Za-z][\w-]*(?:/[A-Za-z][\w-]*)*", re.ASCII)
_ATTR = re.compile(r"[A-Za-z_:][\w:.-]*")


@dataclass(frozen=True)
class FieldRule:
    name: str
    selector: str
    attribute: str | None = None


@dataclass(frozen=True)
class ExtractionSpec:
    method: str
    rules: tuple[FieldRule, ...]


@dataclass(frozen=True)
class PageExtraction:
    fields: dict[str, dict[str, str]]


class SemanticExtractionUnqualified(ValueError):
    """Model extraction requires a separately qualified runtime admission."""


def extraction_spec(config: Mapping[str, Any] | None) -> ExtractionSpec:
    if config is not None and not isinstance(config, Mapping):
        raise ValueError("Extraction configuration must be an object.")
    config = config or {}
    method = config.get("type") or ("schema" if config.get("schema") else "css")
    if method in ("llm", "instruction", "semantic"):
        raise SemanticExtractionUnqualified(
            "Semantic extraction is unavailable until a source-bound model capability is qualified."
        )
    raw = config.get("schema") if method == "schema" else config.get("target_selectors")
    if method == "schema" and isinstance(raw, Mapping) and "fields" in raw:
        raw = raw["fields"]
    if method not in ("schema", "css", "xpath") or not isinstance(raw, Mapping) or not 1 <= len(raw) <= MAX_FIELDS:
        raise ValueError("Provide 1–12 named field patterns or supported CSS/XPath selectors; instruction-only and model extraction are not available.")
    rules = []
    for name, value in raw.items():
        if not isinstance(name, str) or not name.strip() or len(name) > 64:
            raise ValueError("Extraction field names must contain 1–64 characters.")
        attr = None
        if method != "schema" and isinstance(value, Mapping):
            attr = value.get("attr")
            value = value.get(method) or value.get("selector")
        if not isinstance(value, str) or not value or len(value) > 256:
            raise ValueError("Extraction patterns/selectors must contain 1–256 characters.")
        if attr is not None and (not isinstance(attr, str) or len(attr) > 64 or not _ATTR.fullmatch(attr)):
            raise ValueError("Unsupported extraction attribute.")
        if method == "schema":
            if not _PATTERN.fullmatch(value):
                raise ValueError("Unsupported field pattern: use literals, character classes, one capture and terminal + only.")
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError("Invalid extraction field pattern.") from exc
        elif method == "css":
            if not _CSS.fullmatch(value):
                raise ValueError("Use simple CSS tag, class or ID selectors.")
        elif not _XPATH.fullmatch(value):
            raise ValueError("Use simple XPath element paths.")
        rules.append(FieldRule(name, value, attr))
    return ExtractionSpec(method, tuple(rules))


def extract_page(page: Mapping[str, Any], spec: ExtractionSpec) -> PageExtraction:
    fields: dict[str, dict[str, str]] = {}
    if spec.method == "schema":
        source = page.get("markdown") or page.get("text") or ""
        if not isinstance(source, str):
            return PageExtraction(fields)
        bounded = source[:MAX_TEXT_CHARS]
        for rule in spec.rules:
            match = re.search(rule.selector, bounded, re.IGNORECASE)
            if not match or (match.end() == len(bounded) and len(source) > len(bounded)):
                continue
            value = match.group(1) if match.groups() else match.group(0)
            evidence = match.group(0)
            if value.strip() and len(value) <= MAX_VALUE_CHARS and len(evidence) <= MAX_VALUE_CHARS:
                fields[rule.name] = {"value": value, "evidence": evidence, "method": "schema"}
        return PageExtraction(fields)

    source = page.get("html") or page.get("cleaned_html") or ""
    if not isinstance(source, str) or not source or len(source) > MAX_HTML_CHARS:
        return PageExtraction(fields)
    if spec.method == "css":
        from bs4 import BeautifulSoup

        tree = BeautifulSoup(source, "html.parser")
        for rule in spec.rules:
            node = tree.select_one(rule.selector)
            if node is None:
                continue
            value = node.get(rule.attribute) if rule.attribute else node.get_text(" ", strip=True)
            if isinstance(value, list):
                value = " ".join(value)
            if isinstance(value, str) and value.strip() and len(value) <= MAX_VALUE_CHARS:
                fields[rule.name] = {"value": value, "evidence": value, "method": "css", "selector": rule.selector, **({"attribute": rule.attribute} if rule.attribute else {})}
    else:
        from lxml import etree, html

        try:
            tree = html.fromstring(source)
        except (ValueError, etree.ParserError):
            return PageExtraction(fields)
        for rule in spec.rules:
            nodes = tree.xpath(rule.selector)
            if not nodes:
                continue
            value = nodes[0].get(rule.attribute) if rule.attribute else nodes[0].text_content().strip()
            if isinstance(value, str) and value.strip() and len(value) <= MAX_VALUE_CHARS:
                fields[rule.name] = {"value": value, "evidence": value, "method": "xpath", "selector": rule.selector, **({"attribute": rule.attribute} if rule.attribute else {})}
    return PageExtraction(fields)
