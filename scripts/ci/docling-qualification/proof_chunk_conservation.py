"""Qualification-only chunk policy; reuse the SDK and never fetch a tokenizer.

The local WordLevel tokenizer is an authored budget fixture, not a production
embedding tokenizer. Neither semantic retrieval nor split/overlap quality is
qualified by this one-page proof.
"""
from __future__ import annotations

import math
import re
from importlib.metadata import version

from docling_core.transforms.chunker.hierarchical_chunker import (
    ChunkingSerializerProvider, HierarchicalChunker,
)
from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
from docling_core.types.doc import DoclingDocument
from docling_core.types.doc.document import DocItem
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace
from transformers import PreTrainedTokenizerFast

BUDGET = 64
EXPECTED_PHRASES = (
    "Component Inventory",
    "The following table lists inventory quantities.",
    "End of inventory report.",
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


class PictureTraversingChunkProvider(ChunkingSerializerProvider):
    """Preserve upstream triplet table serializer and all other parameters."""

    def get_serializer(self, doc: DoclingDocument):
        serializer = super().get_serializer(doc)
        serializer.params = serializer.params.model_copy(update={"traverse_pictures": True})
        return serializer


def fixture_tokenizer() -> HuggingFaceTokenizer:
    # Static small vocabulary; unknown words still consume actual tokens.
    vocabulary = {word: i for i, word in enumerate((
        "[UNK]", "Component", "Inventory", "The", "following", "table", "lists",
        "inventory", "quantities", "End", "of", "report", "Quantity", "Copper",
        "Steel", "17", "29", ".", ",", "=", "1", "0",
    ))}
    backend = Tokenizer(WordLevel(vocab=vocabulary, unk_token="[UNK]"))
    backend.pre_tokenizer = Whitespace()
    fast = PreTrainedTokenizerFast(tokenizer_object=backend, unk_token="[UNK]",
                                   model_max_length=BUDGET)
    return HuggingFaceTokenizer(tokenizer=fast, max_tokens=BUDGET)


def verify_chunk_source(item: DocItem, source: DocItem, *, mode: str, record) -> str:
    """Validate exact SDK metadata; the original document owns full source data.

    HybridChunker round-trips fitting chunks through DocChunk.export_json_dict().
    DocMeta.doc_items is declared as list[DocItem]; subtype-only fields are not
    carried by that JSON representation. The full source snapshot is checked
    independently, and every base field, including provenance, must match.
    """
    actual = item.model_dump(mode="json")
    if type(item) is type(source):
        expected = source.model_dump(mode="json")
        representation = "full"
    elif mode == "hybrid" and type(item) is DocItem:
        expected = source.model_dump(mode="json", include=set(DocItem.model_fields))
        representation = "base_doc_item_projection"
    else:
        raise RuntimeError(f"{mode}: unexpected source metadata type {type(item).__name__}")
    if actual != expected:
        record("chunk_source_mismatch", mode=mode, ref=item.self_ref,
               representation=representation, actual=actual, expected=expected)
    require(actual == expected, f"{mode}: source item altered")
    return representation


def prove_chunks(doc: DoclingDocument, *, record) -> dict:
    require(version("docling-core") == "2.109.0", "chunk candidate changed")
    original = doc.model_dump(mode="json")
    source_items = {item.self_ref: item for item in [*doc.texts, *doc.tables]}
    source_snapshots = {ref: item.model_dump(mode="json") for ref, item in source_items.items()}
    expected_refs = set(source_items)
    require(len(expected_refs) == 4, "unexpected fixture source items")
    baseline = list(HierarchicalChunker().chunk(dl_doc=doc))
    provider = PictureTraversingChunkProvider()
    tokenizer = fixture_tokenizer()
    modes = {
        "hierarchical": HierarchicalChunker(serializer_provider=provider),
        "hybrid": HybridChunker(serializer_provider=provider, tokenizer=tokenizer,
                                merge_peers=False, repeat_table_header=False),
    }
    receipts = {}
    for mode, chunker in modes.items():
        chunks = list(chunker.chunk(dl_doc=doc))
        entries = [{"text": chunk.text,
                    "contextualized": chunker.contextualize(chunk),
                    "refs": [item.self_ref for item in chunk.meta.doc_items],
                    "headings": chunk.meta.headings,
                    "tokens": tokenizer.count_tokens(chunker.contextualize(chunk))}
                   for chunk in chunks]
        record("chunk_conservation", mode=mode, entries=entries)
        require(bool(entries), f"{mode}: no chunks")
        joined = "\n".join(entry["text"] for entry in entries)
        require(all(joined.count(phrase) == 1 for phrase in EXPECTED_PHRASES),
                f"{mode}: text conservation failed")
        require([joined.index(p) for p in EXPECTED_PHRASES] ==
                sorted(joined.index(p) for p in EXPECTED_PHRASES), f"{mode}: order changed")
        # Triplet serialization of this header-unqualified fixture must retain
        # each row key/value pair; no inferred header semantics are accepted.
        for row, value in (("Component", "Quantity"), ("Copper", "17"), ("Steel", "29")):
            require(len(re.findall(rf"\b{row},[^=\n]*=\s*{value}\b", joined)) == 1,
                    f"{mode}: row association missing or duplicated: {row}")
        refs = [ref for entry in entries for ref in entry["refs"]]
        require(set(refs) == expected_refs and len(refs) == len(expected_refs),
                f"{mode}: missing, duplicated or unknown source references")
        representations = set()
        for chunk in chunks:
            require(not chunk.meta.headings, f"{mode}: fabricated heading metadata")
            for item in chunk.meta.doc_items:
                source = source_items[item.self_ref]
                require(source.model_dump(mode="json") == source_snapshots[item.self_ref],
                        f"{mode}: canonical source item altered")
                representations.add(verify_chunk_source(item, source, mode=mode, record=record))
                require(len(item.prov) == 1 and item.prov[0].page_no == 1,
                        f"{mode}: invalid source page")
                box = item.prov[0].bbox
                require(all(math.isfinite(v) for v in (box.l, box.r, box.t, box.b)),
                        f"{mode}: nonfinite source locator")
                require(0 <= min(box.l, box.r) < max(box.l, box.r) <= 612 and
                        0 <= min(box.t, box.b) < max(box.t, box.b) <= 792,
                        f"{mode}: invalid source locator bounds")
        # A copied metadata item with lost provenance must fail even if its
        # source reference still resolves to the unchanged original document.
        control = chunks[0].meta.doc_items[0]
        damaged = control.model_copy(update={"prov": []})
        try:
            verify_chunk_source(damaged, source_items[control.self_ref],
                                mode=mode, record=lambda *args, **kwargs: None)
        except RuntimeError as exc:
            require(str(exc) == f"{mode}: source item altered",
                    f"{mode}: negative control rejected for unexpected reason")
        else:
            raise RuntimeError(f"{mode}: missing provenance accepted")
        require(doc.model_dump(mode="json") == original, f"{mode}: chunking mutated document")
        if mode == "hybrid":
            require(all(entry["tokens"] <= BUDGET for entry in entries),
                    "hybrid: contextualized token budget exceeded")
        receipts[mode] = {"chunks": len(chunks), "source_refs": len(refs),
                          "source_metadata_representations": sorted(representations),
                          "lost_provenance_negative_control": "rejected",
                          "max_contextualized_fixture_tokens": max(e["tokens"] for e in entries)}
    require(doc.model_dump(mode="json") == original, "chunking mutated document")
    return {"scope": "one_page_advanced_chunk_conservation",
            "docling_core": version("docling-core"),
            "tokenizer": "authored_local_wordlevel_fixture",
            "fixture_token_budget": BUDGET,
            "default_hierarchical_title_count": sum(c.text.count(EXPECTED_PHRASES[0]) for c in baseline),
            "modes": receipts, "production_tokenizer_qualified": False,
            "layout_classification_qualified": False, "status": "passed"}
