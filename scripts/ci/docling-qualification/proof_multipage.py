"""Offline three-page native PDF and oversized structured-item chunk proof."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2
from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.pipeline_options import NativePdfPipelineOptions
from docling.document_converter import DocumentConverter, NativePdfFormatOption
from docling_core.transforms.chunker.hierarchical_chunker import HierarchicalChunker
from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
from docling_core.types.doc import DoclingDocument, DocItemLabel
from proof_native_pdf import pdf, stream, require
from proof_chunk_conservation import (
    BUDGET, PictureTraversingChunkProvider, fixture_tokenizer, verify_chunk_source,
)

PAGES = ("Alpha page source begins", "Beta page source continues", "Gamma page source ends")
HEADING = "Inventory section"
WORDS = tuple(f"segment{i:03d}" for i in range(180))


def fixture() -> bytes:
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>"]
    for i in range(3):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 6 0 R >> >> /Contents {7+i} 0 R >>".encode()
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.extend(stream(f"BT /F1 18 Tf 72 700 Td ({text}) Tj ET".encode()) for text in PAGES)
    return pdf(objects)


def check_source(raw: bytes) -> None:
    document = pypdfium2.PdfDocument(raw)
    try:
        require(len(document) == len(PAGES), "PDFium page count mismatch")
        for index, expected in enumerate(PAGES):
            page = document[index]
            try:
                text_page = page.get_textpage()
                try:
                    require(text_page.get_text_bounded().split() == expected.split(),
                            "PDFium page text mismatch")
                finally:
                    text_page.close()
            finally:
                page.close()
    finally:
        document.close()


def chunkers():
    provider = PictureTraversingChunkProvider()
    tokenizer = fixture_tokenizer()
    return tokenizer, {
        "hierarchical": HierarchicalChunker(serializer_provider=provider),
        "hybrid": HybridChunker(serializer_provider=provider, tokenizer=tokenizer,
                                merge_peers=False, repeat_table_header=False),
    }


def deterministic_chunks(chunker, doc):
    first = list(chunker.chunk(dl_doc=doc))
    second = list(chunker.chunk(dl_doc=doc))
    require(bool(first), "empty chunks")
    require([c.model_dump(mode="json", serialize_as_any=True) for c in first] ==
            [c.model_dump(mode="json", serialize_as_any=True) for c in second],
            "nondeterministic chunks")
    return first


def prove_pdf(record) -> dict:
    raw = fixture()
    check_source(raw)
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={InputFormat.PDF: NativePdfFormatOption(
            pipeline_options=NativePdfPipelineOptions(
                parser_threads=1, generate_page_images=False,
                generate_picture_images=False, enable_remote_services=False,
                allow_external_plugins=False, document_timeout=30,
            ),
        )},
    )
    with TemporaryDirectory() as directory:
        path = Path(directory) / "multipage.pdf"
        path.write_bytes(raw)
        result = converter.convert(path, max_num_pages=3, max_file_size=len(raw))
        require(result.status == ConversionStatus.SUCCESS, "native multipage conversion failed")
        doc = result.document
        require(set(doc.pages) == {1, 2, 3}, "page identity mismatch")
        require(not doc.tables, "native mode inferred table")
        original = doc.model_dump(mode="json")
        sources = {item.self_ref: item for item in doc.texts}
        require(len(sources) == 3, "unexpected native text item count")
        for item, expected, page in zip(doc.texts, PAGES, range(1, 4), strict=True):
            require(item.text == expected, "source text mismatch")
            require(len(item.prov) == 1 and item.prov[0].page_no == page, "source page mismatch")
            loc = item.prov[0]
            require(tuple(loc.charspan) == (0, len(expected)), "source charspan mismatch")
            box = loc.bbox
            require(all(math.isfinite(v) for v in (box.l, box.r, box.t, box.b)), "nonfinite bbox")
            require(0 <= min(box.l, box.r) < max(box.l, box.r) <= 612 and
                    0 <= min(box.t, box.b) < max(box.t, box.b) <= 792, "invalid bbox")
        tokenizer, modes = chunkers()
        receipts = {}
        for mode, chunker in modes.items():
            chunks = deterministic_chunks(chunker, doc)
            record("multipage_chunks", mode=mode, entries=[
                {"text": c.text, "refs": [i.self_ref for i in c.meta.doc_items]} for c in chunks])
            require(" ".join(c.text for c in chunks).split() == " ".join(PAGES).split(),
                    "multipage text conservation/order failed")
            refs = []
            for chunk in chunks:
                for item in chunk.meta.doc_items:
                    require(item.self_ref in sources, "unknown reference")
                    verify_chunk_source(item, sources[item.self_ref], mode=mode, record=record)
                    refs.append(item.self_ref)
                if mode == "hybrid":
                    require(tokenizer.count_tokens(chunker.contextualize(chunk)) <= BUDGET,
                            "multipage token overflow")
            require(refs == [item.self_ref for item in doc.texts], "multipage reference order/coverage")
            require(doc.model_dump(mode="json") == original, "multipage document mutated")
            require(path.read_bytes() == raw, "multipage PDF mutated")
            receipts[mode] = {"chunks": len(chunks), "refs": len(refs)}
    return {"pages": 3, "fixture_sha256": hashlib.sha256(raw).hexdigest(), "modes": receipts}


def prove_oversized(record) -> dict:
    doc = DoclingDocument(name="oversized-structured-fixture")
    doc.add_heading(text=HEADING, level=1)
    source = doc.add_text(label=DocItemLabel.TEXT, text=" ".join(WORDS))
    original = doc.model_dump(mode="json")
    tokenizer, modes = chunkers()
    require(tokenizer.count_tokens(source.text) > BUDGET, "fixture is not oversized")
    receipts = {}
    for mode, chunker in modes.items():
        chunks = deterministic_chunks(chunker, doc)
        record("oversized_chunks", mode=mode, entries=[
            {"text": c.text, "headings": c.meta.headings,
             "refs": [i.self_ref for i in c.meta.doc_items],
             "tokens": tokenizer.count_tokens(chunker.contextualize(c))} for c in chunks])
        require(" ".join(c.text for c in chunks).split() == list(WORDS),
                "oversized text loss, duplication or reorder")
        counts = []
        for chunk in chunks:
            require(chunk.meta.headings == [HEADING], "heading context lost")
            require([i.self_ref for i in chunk.meta.doc_items] == [source.self_ref],
                    "incorrect repeated source reference")
            verify_chunk_source(chunk.meta.doc_items[0], source, mode=mode, record=record)
            count = tokenizer.count_tokens(chunker.contextualize(chunk))
            require(count > tokenizer.count_tokens(chunk.text), "heading overhead missing")
            counts.append(count)
        if mode == "hybrid":
            require(len(chunks) > 1 and max(counts) <= BUDGET, "actual bounded splitting not demonstrated")
        else:
            require(len(chunks) == 1 and counts[0] > BUDGET, "hierarchical control did not remain oversized")
        require(doc.model_dump(mode="json") == original, "structured source mutated")
        receipts[mode] = {"chunks": len(chunks), "max_tokens": max(counts)}
    return {"words": len(WORDS), "budget": BUDGET, "modes": receipts,
            "locator_scope": "structured fixture has no physical page locators"}


def verify_section_context(refs, headings, contextualized, text, expected, *, mode):
    """Validate actual SDK metadata against independently authored source paths."""
    require(bool(refs), f"{mode}: chunk without source references")
    require(all(ref in expected for ref in refs), f"{mode}: unknown section source")
    paths = {expected[ref] for ref in refs}
    require(len(paths) == 1, f"{mode}: mixed section ancestry")
    path = next(iter(paths))
    require(tuple(headings or ()) == path, f"{mode}: incorrect section ancestry")
    require(contextualized.split() == " ".join((*path, text)).split(),
            f"{mode}: contextualized ancestry mismatch")


def prove_nested_sections(record) -> dict:
    """Known-correct structured input isolates chunking from layout inference.

    This tests logical SDK heading context, not inferred PDF hierarchy or
    physical document-tree parent pointers.
    """
    doc = DoclingDocument(name="nested-section-context-control")
    # Author the expected paths explicitly; do not derive them from SDK output.
    doc.add_heading(text="Treatment", level=1)
    doc.add_heading(text="Screening", level=2)
    first = doc.add_text(label=DocItemLabel.TEXT, text="Remove coarse debris.")
    doc.add_heading(text="Inspection", level=2)
    long_words = tuple(f"inspection{i:03d}" for i in range(180))
    second = doc.add_text(label=DocItemLabel.TEXT, text=" ".join(long_words))
    doc.add_heading(text="Storage", level=1)
    third = doc.add_text(label=DocItemLabel.TEXT, text="Seal verified containers.")
    doc.add_heading(text="Monitoring", level=2)
    fourth = doc.add_text(label=DocItemLabel.TEXT, text="Record humidity daily.")
    bodies = (first, second, third, fourth)
    paths = (("Treatment", "Screening"), ("Treatment", "Inspection"),
             ("Storage",), ("Storage", "Monitoring"))
    expected = {item.self_ref: path for item, path in zip(bodies, paths, strict=True)}
    sources = {item.self_ref: item for item in bodies}
    original = doc.model_dump(mode="json")
    tokenizer, modes = chunkers()
    require(tokenizer.count_tokens(second.text) > BUDGET, "nested fixture is not oversized")
    receipts = {}
    for mode, chunker in modes.items():
        chunks = deterministic_chunks(chunker, doc)
        refs = []
        counts = []
        source_words = {ref: [] for ref in sources}
        entries = []
        for chunk in chunks:
            chunk_refs = [item.self_ref for item in chunk.meta.doc_items]
            contextualized = chunker.contextualize(chunk)
            verify_section_context(chunk_refs, chunk.meta.headings, contextualized,
                                   chunk.text, expected, mode=mode)
            # Exactly one authored body per chunk in this control. Oversized
            # fragments may repeat that body's reference, but never its text.
            require(len(chunk_refs) == 1, f"{mode}: unexpected section source count")
            for item in chunk.meta.doc_items:
                verify_chunk_source(item, sources[item.self_ref], mode=mode, record=record)
            ref = chunk_refs[0]
            source_words[ref].extend(chunk.text.split())
            refs.append(ref)
            count = tokenizer.count_tokens(contextualized)
            counts.append(count)
            entries.append({"ref": ref, "headings": chunk.meta.headings,
                            "text": chunk.text, "contextualized": contextualized,
                            "tokens": count})
        record("nested_section_chunks", mode=mode, entries=entries)
        require(list(dict.fromkeys(refs)) == list(expected), f"{mode}: section order/coverage changed")
        require(refs == [ref for ref in expected for _ in range(refs.count(ref))],
                f"{mode}: interleaved section fragments")
        require(all(source_words[ref] == item.text.split() for ref, item in sources.items()),
                f"{mode}: section text loss, duplication or reorder")
        require(doc.model_dump(mode="json") == original, f"{mode}: nested source mutated")
        oversized_fragments = refs.count(second.self_ref)
        if mode == "hybrid":
            require(oversized_fragments > 1 and max(counts) <= BUDGET,
                    "hybrid: bounded nested splitting not demonstrated")
        else:
            require(oversized_fragments == 1 and max(counts) > BUDGET,
                    "hierarchical: oversized nested control changed")
        receipts[mode] = {"chunks": len(chunks), "source_bodies": len(sources),
                          "exact_context_chunks": len(chunks),
                          "oversized_fragments": oversized_fragments,
                          "max_contextualized_fixture_tokens": max(counts)}
    return {"status": "passed", "scope": "authored_structured_nested_sections",
            "source_bodies": len(sources), "heading_levels": [1, 2],
            "modes": receipts, "production_tokenizer_qualified": False,
            "pdf_hierarchy_qualified": False,
            "physical_parent_pointers_qualified": False,
            "locator_scope": "structured fixture has no physical page locators"}



def prove_multipage(record) -> dict:
    return {"status": "passed", "native_pdf": prove_pdf(record),
            "structured_split": prove_oversized(record),
            "nested_sections": prove_nested_sections(record),
            "production_tokenizer_qualified": False, "advanced_multipage_layout_qualified": False}
