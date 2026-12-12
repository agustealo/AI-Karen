"""Offline advanced digital PDF layout/table proof with reviewed local assets.

Synthetic scope only; no OCR, production runtime, or quality benchmark claim.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import resource
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

import torch
import pypdfium2
from docling_core.types.doc import DocItemLabel
from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.object_detection_engine_options import TransformersObjectDetectionEngineOptions
from docling.datamodel.pipeline_options import (
    LayoutObjectDetectionOptions, TableFormerMode, TableStructureOptions,
    ThreadedPdfPipelineOptions,
)
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
from docling.models.stages.layout.layout_postprocessing_model import LayoutPostprocessingModel

from proof_native_pdf import pdf, require, stream
from layout_profiles import LAYOUT_PROFILES, select_models
from heron_label_compatibility import derive_assets, SOURCE_LABELS
from proof_chunk_conservation import prove_chunks
from proof_multipage import prove_multipage
from proof_semantic_layout import measure_layout
from semantic_corpus import CalibrationAnnotationInput, build_calibration_handoff, measure_corpus
from layout_stage_observation import ObservedLayoutPostprocessor

ASSETS = Path("/assets")
MANIFEST = Path(__file__).with_name("advanced-model-candidates.json")


def verify_assets(profile: str = "heron") -> dict:
    manifest = json.loads(MANIFEST.read_text())
    expected = {}
    models = {}
    selected = select_models(manifest, profile)
    for model in selected:
        models[model["role"]] = model
        folder = model["repo_id"].replace("/", "--")
        for name, digest in model["file_sha256"].items():
            expected[folder + "/" + name] = digest
    paths = list(ASSETS.rglob("*"))
    require(not ASSETS.is_symlink() and not any(p.is_symlink() for p in paths),
            "symlink asset rejected")
    actual = {p.relative_to(ASSETS).as_posix() for p in paths if p.is_file()}
    require(actual == set(expected), "local asset inventory mismatch")
    for name, digest in expected.items():
        path = ASSETS / name
        require(not path.is_symlink(), "symlink asset rejected")
        with path.open("rb") as source:
            require(hashlib.file_digest(source, "sha256").hexdigest() == digest, "local asset hash mismatch")
    require(set(models) == {"layout", "table_structure"}, "unexpected model roles")
    return models


def fixture() -> bytes:
    commands = [
        "BT /F2 24 Tf 60 740 Td (Component Inventory) Tj ET",
        "BT /F1 12 Tf 60 704 Td (The following table lists inventory quantities.) Tj ET",
        "0.9 w 0 G",
    ]
    for y in (665, 630, 595, 560):
        commands.append(f"60 {y} m 400 {y} l S")
    for x in (60, 250, 400):
        commands.append(f"{x} 560 m {x} 665 l S")
    for i, (name, count) in enumerate((("Component", "Quantity"), ("Copper", "17"), ("Steel", "29"))):
        y = 643 - 35 * i
        for x, value in ((73, name), (263, count)):
            font = "F2" if i == 0 else "F1"
            commands.append(f"BT /{font} 13 Tf {x} {y} Td ({value}) Tj ET")
    commands.append("BT /F1 12 Tf 60 520 Td (End of inventory report.) Tj ET")
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        stream("\n".join(commands).encode()),
    ])


# Only synthetic authored fixture content is emitted; never use this diagnostic
# recorder with user documents or arbitrary input paths.
EXPECTED_TEXT = (
    "Component Inventory",
    "The following table lists inventory quantities.",
    "End of inventory report.",
)


def source_text(raw: bytes) -> str:
    """Independent PDFium text-layer control for the identical PDF bytes."""
    document = pypdfium2.PdfDocument(raw)
    try:
        require(len(document) == 1, "source fixture must have one page")
        page = document[0]
        try:
            text_page = page.get_textpage()
            try:
                return text_page.get_text_bounded()
            finally:
                text_page.close()
        finally:
            page.close()
    finally:
        document.close()


def diagnostic(event: str, **payload: object) -> None:
    print(json.dumps({"scope": "synthetic_advanced_pdf_diagnostics",
                      "event": event, **payload}, ensure_ascii=True,
                     sort_keys=True), file=sys.stderr, flush=True)


def record_calibration_annotation_inputs(inputs: tuple[CalibrationAnnotationInput, ...]) -> None:
    """Record handoff identity, not the payload or an inference claim."""
    for entry in inputs:
        payload = entry.payload.encode("ascii")
        diagnostic("calibration_annotation_input_captured",
                   fixture_id=entry.fixture_id, fixture_sha256=entry.source_sha256,
                   payload_sha256=hashlib.sha256(payload).hexdigest(),
                   payload_bytes=len(payload), source_digest=json.loads(entry.payload)["source_digest"],
                   inference_executed=False, layout_classification_qualified=False)


def record_conversion(result, native_text: str, elapsed: float) -> str:
    """Capture actual evidence before assertions, including on quality failure."""
    doc = result.document
    default_markdown = doc.export_to_markdown()
    # Upstream-supported traversal preserves text under picture containers.
    # This is a serialization policy, not a correction to model classification.
    markdown = doc.export_to_markdown(traverse_pictures=True)
    diagnostic(
        "advanced_conversion",
        status=str(result.status),
        markdown=markdown,
        default_markdown=default_markdown,
        default_text_counts={value: default_markdown.count(value) for value in EXPECTED_TEXT},
        pictures=[item.model_dump(mode="json", exclude_none=True) for item in doc.pictures],
        source_text=native_text,
        expected_text_counts={value: markdown.count(value) for value in EXPECTED_TEXT},
        source_text_counts={value: native_text.count(value) for value in EXPECTED_TEXT},
        texts=[item.model_dump(mode="json", exclude_none=True) for item in doc.texts],
        tables=[table.model_dump(mode="json", exclude_none=True) for table in doc.tables],
        pages=[page.model_dump(mode="json", exclude_none=True) for page in doc.pages.values()],
        elapsed_seconds=round(elapsed, 3),
        peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    return markdown


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layout", choices=tuple(LAYOUT_PROFILES), default="heron")
    args = parser.parse_args()
    start = time.monotonic()
    models = verify_assets(args.layout)
    require(version("docling-slim") == "2.152.0", "candidate changed")
    require(version("torch") == "2.8.0+cpu" and version("torchvision") == "0.23.0+cpu",
            "CPU baseline changed")
    require(not torch.cuda.is_available() and torch.version.cuda is None, "unexpected GPU runtime")
    folder = models["layout"]["repo_id"].replace("/", "--")
    if args.layout == "heron":
        # Preserve the established baseline-only compatibility derivation.
        with tempfile.TemporaryDirectory() as directory:
            view = Path(directory) / "runtime-assets"
            compatibility = derive_assets(ASSETS, view, folder)
            validate_vocabulary(json.loads((view / folder / "config.json").read_text()))
            execute(models, view, compatibility, start, args.layout)
    else:
        # Alternative candidates have canonical labels; use verified source bytes directly.
        config_path = ASSETS / folder / "config.json"
        raw = config_path.read_bytes()
        config = json.loads(raw)
        validate_vocabulary(config)
        digest = hashlib.sha256(raw).hexdigest()
        execute(models, ASSETS, {"source_config_sha256": digest,
                                 "derived_config_sha256": digest,
                                 "class_count": len(config["id2label"]),
                                 "changed_class_spellings": 0,
                                 "derived_fields": []}, start, args.layout)
        require(config_path.read_bytes() == raw, "alternative config mutated")


def validate_vocabulary(config: dict) -> None:
    expected = {str(i): label.lower().replace("-", "_").replace(" ", "_")
                for i, label in enumerate(SOURCE_LABELS)}
    require(config.get("id2label") == expected, "unexpected layout class vocabulary")
    require(config.get("label2id") == {label: int(i) for i, label in expected.items()},
            "unexpected inverse layout class vocabulary")
    require(all(label.upper() in DocItemLabel.__members__ for label in expected.values()),
            "unsupported Docling layout vocabulary")


def require_table_structure(doc) -> dict:
    require(len(doc.tables) == 1, "expected exactly one reconstructed table")
    table = doc.tables[0]
    require(table.data.num_rows == 3 and table.data.num_cols == 2, "table dimensions mismatch")
    cells = {}
    for cell in table.data.table_cells:
        key = (cell.start_row_offset_idx, cell.start_col_offset_idx)
        require(key not in cells, "duplicate table coordinate")
        require(cell.end_row_offset_idx == key[0] + 1 and cell.end_col_offset_idx == key[1] + 1,
                "unexpected cell span")
        cells[key] = cell.text.strip()
    expected = {(0, 0): "Component", (0, 1): "Quantity", (1, 0): "Copper",
                (1, 1): "17", (2, 0): "Steel", (2, 1): "29"}
    require(cells == expected, "table cell associations mismatch")
    require(len(table.prov) == 1 and table.prov[0].page_no == 1, "table provenance missing")
    box = table.prov[0].bbox
    require(all(math.isfinite(x) for x in (box.l, box.t, box.r, box.b)), "invalid table coordinates")
    require(0 <= min(box.l, box.r) < max(box.l, box.r) <= 612, "table x bounds")
    require(0 <= min(box.t, box.b) < max(box.t, box.b) <= 792, "table y bounds")
    return cells


class CalibrationObservationPipeline(StandardPdfPipeline):
    """Qualification-only extension of the pinned pipeline's stage setup."""

    def _init_models(self) -> None:
        require(version("docling-slim") == "2.152.0", "unexpected Docling version")
        super()._init_models()
        original = self.layout_postprocessing_model
        require(type(original) is LayoutPostprocessingModel,
                "unexpected layout observation boundary")
        self.layout_postprocessing_model = ObservedLayoutPostprocessor(
            options=original.options, record=diagnostic)


def execute(models: dict, view: Path, compatibility: dict, start: float,
            profile: str = "heron") -> None:
    layout = LayoutObjectDetectionOptions.from_preset(
        LAYOUT_PROFILES[profile][1])
    require(layout.model_spec.repo_id == models["layout"]["repo_id"], "layout model changed")
    layout.model_spec.revision = models["layout"]["source_ref"]
    layout.engine_options = TransformersObjectDetectionEngineOptions(torch_dtype="float32", compile_model=False)
    options = ThreadedPdfPipelineOptions(
        artifacts_path=view,
        accelerator_options=AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=2),
        layout_options=layout,
        table_structure_options=TableStructureOptions(mode=TableFormerMode.ACCURATE, do_cell_matching=True),
        do_ocr=False, do_table_structure=True,
        enable_remote_services=False, allow_external_plugins=False,
        generate_page_images=False, generate_picture_images=False, generate_table_images=False,
        document_timeout=120,
    )
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={InputFormat.PDF: PdfFormatOption(
            pipeline_cls=CalibrationObservationPipeline, pipeline_options=options)},
    )
    raw = fixture()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "inventory.pdf"
        path.write_bytes(raw)
        native_text = source_text(raw)
        diagnostic("independent_source_text", fixture_sha256=hashlib.sha256(raw).hexdigest(),
                   text=native_text)
        # Exact source phrases (apart from PDF line separators) must exist before
        # the advanced model is evaluated. Do not substitute this for model proof.
        normalized_source = " ".join(native_text.split())
        require(all(normalized_source.count(value) == 1 for value in EXPECTED_TEXT),
                "independent source fixture text mismatch")
        require(all(value in normalized_source.split() for value in ("Copper", "17", "Steel", "29")),
                "independent source fixture table tokens missing")
        result = converter.convert(path, max_num_pages=1, max_file_size=65536)
        require(result.status == ConversionStatus.SUCCESS, "advanced PDF conversion incomplete")
        doc = result.document
        text = record_conversion(result, native_text, time.monotonic() - start)
        require(set(doc.pages) == {1}, "page identity mismatch")
        expected_text = EXPECTED_TEXT
        require(all(text.count(value) == 1 for value in expected_text), "missing or duplicate document text")
        require([text.index(value) for value in expected_text] == sorted(text.index(value) for value in expected_text),
                "document reading order mismatch")
        # Source integrity is a prerequisite for any further measurement.
        require(path.read_bytes() == raw, "source mutated")
        structural_error = None
        chunk_receipt = None
        try:
            require_table_structure(doc)
        except RuntimeError as error:
            structural_error = str(error)
            diagnostic("mandatory_structure_rejected", layout_profile=profile,
                       reason=structural_error, observed_tables=len(doc.tables))
        require(path.read_bytes() == raw, "source mutated during structure validation")
        if structural_error is None:
            chunk_receipt = prove_chunks(doc, record=diagnostic)
            require(path.read_bytes() == raw, "source mutated during chunking")
    multipage_receipt = prove_multipage(diagnostic)
    semantic_receipt = measure_layout(converter, diagnostic)
    captures: list[CalibrationAnnotationInput] = []

    def capture_inputs(inputs: tuple[CalibrationAnnotationInput, ...]) -> None:
        record_calibration_annotation_inputs(inputs)
        captures.extend(inputs)

    corpus_receipt = (measure_corpus(
        converter, diagnostic, capture_calibration_inputs=capture_inputs,
    ) if structural_error is None else None)
    handoff = build_calibration_handoff(tuple(captures)) if structural_error is None else None
    print(json.dumps({
        "calibration_annotation_handoff": handoff,
        "multipage_conservation": multipage_receipt,
        "semantic_layout_measurement": semantic_receipt,
        "semantic_corpus_measurement": corpus_receipt,
        "scope": "trusted_advanced_digital_pdf_cpu_only",
        "status": "failed" if structural_error else "passed",
        "mandatory_structure_failure": structural_error,
        "docling_slim": version("docling-slim"), "torch": version("torch"),
        "torchvision": version("torchvision"), "docling_ibm_models": version("docling-ibm-models"),
        "opencv_headless": version("opencv-python-headless"), "numpy": version("numpy"),
        "rtree": version("rtree"), "scipy": version("scipy"),
        "fixture_sha256": hashlib.sha256(raw).hexdigest(),
        "model_revisions": {role: model["source_ref"] for role, model in models.items()},
        "layout_profile": profile,
        "layout_config_compatibility": compatibility,
        "serialization_policy": "traverse_picture_children",
        "chunk_conservation": chunk_receipt,
        "layout_classification_qualified": False,
        "default_markdown_text_counts": {value: doc.export_to_markdown().count(value) for value in EXPECTED_TEXT},
        "pages": 1, "tables": len(doc.tables),
        "table_cells": sum(len(table.data.table_cells) for table in doc.tables),
        "elapsed_seconds": round(time.monotonic() - start, 3),
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }, sort_keys=True), flush=True)
    require(structural_error is None, structural_error or "mandatory structure rejected")


if __name__ == "__main__":
    main()
