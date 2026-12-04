"""Trusted synthetic fixture only: real Docling Markdown and chunking proof."""
from __future__ import annotations

import hashlib
import json
import time
from importlib.metadata import version
from pathlib import Path

from docling.chunking import HierarchicalChunker
from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    start = time.monotonic()
    fixture = Path(__file__).with_name("fixture.md")
    require(version("docling-slim") == "2.152.0", "unexpected Docling candidate version")
    result = DocumentConverter(allowed_formats=[InputFormat.MD]).convert(fixture)
    document = result.document
    markdown = document.export_to_markdown()
    tokens = ("KKNOW-TEST-ALPHA", "Copper", "17", "Steel", "29", "KKNOW-TEST-OMEGA")
    positions = [markdown.find(token) for token in tokens]
    require(all(pos >= 0 for pos in positions) and positions == sorted(positions),
            "missing or reordered fixture content")
    require(len(document.tables) == 1, "table structure missing")
    cells = document.tables[0].data.table_cells
    expected = {"Item", "Quantity", "Copper", "17", "Steel", "29"}
    require({cell.text.strip() for cell in cells} == expected, "table cell content mismatch")
    by_row: dict[int, set[str]] = {}
    for cell in cells:
        by_row.setdefault(cell.start_row_offset_idx, set()).add(cell.text.strip())
    require(by_row == {0: {"Item", "Quantity"}, 1: {"Copper", "17"}, 2: {"Steel", "29"}},
            "table row associations changed")
    chunker = HierarchicalChunker()
    chunks = list(chunker.chunk(dl_doc=document))
    require(bool(chunks), "no native chunks")
    require(any("KKNOW-TEST-ALPHA" in chunk.text for chunk in chunks), "missing alpha chunk")
    require(any("KKNOW-TEST-OMEGA" in chunk.text for chunk in chunks), "missing omega chunk")
    require(any("Scope" in chunker.contextualize(chunk) and
                "KKNOW-TEST-ALPHA" in chunk.text for chunk in chunks), "heading context lost")
    print(json.dumps({
        "scope": "trusted_markdown_fixture_only",
        "docling_slim": version("docling-slim"),
        "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        "tables": len(document.tables),
        "chunks": len(chunks),
        "elapsed_seconds": round(time.monotonic() - start, 3),
        "status": "passed",
    }, sort_keys=True))


if __name__ == "__main__":
    main()
