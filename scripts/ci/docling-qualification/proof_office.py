"""Trusted model-free OOXML fixtures: structure, values and provenance.

Authors synthetic files using the format-native writers, then independently
checks Docling output against explicit expected semantics. This is not
untrusted-document, formula-engine, rendered-layout or production acceptance.
"""
from __future__ import annotations

import hashlib
import json
import math
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.document_converter import DocumentConverter
from docling.exceptions import ConversionError
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def write_word(path: Path) -> None:
    document = Document()
    document.add_heading("KKNOW WORD ROOT", level=1)
    document.add_paragraph("KKNOW WORD ALPHA")
    document.add_heading("KKNOW WORD CHILD", level=2)
    document.add_paragraph("KKNOW WORD OMEGA")
    table = document.add_table(rows=3, cols=2)
    for i, row in enumerate((("Component", "Quantity"), ("Copper", "17"), ("Steel", "29"))):
        for j, value in enumerate(row):
            table.cell(i, j).text = value
    document.save(path)


def write_workbook(path: Path) -> None:
    workbook = Workbook()
    first = workbook.active
    require(first is not None, "missing first worksheet")
    first.title = "Inventory"
    for row in (("Part", "Units"), ("Copper", 17), ("Steel", 29)):
        first.append(row)
    second = workbook.create_sheet("Costs")
    for row in (("Cost", "USD"), ("Shipping", 43), ("Handling", 59)):
        second.append(row)
    workbook.save(path)
    workbook.close()


def write_slides(path: Path) -> None:
    presentation = Presentation()
    for label in ("KKNOW SLIDE ALPHA", "KKNOW SLIDE OMEGA"):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        textbox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
        textbox.text_frame.text = label
        if label.endswith("OMEGA"):
            table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(5), Inches(1)).table
            for i, row in enumerate((("Part", "Count"), ("Cable", "71"))):
                for j, value in enumerate(row):
                    table.cell(i, j).text = value
    presentation.save(path)


def check_table(table, expected: tuple[tuple[str, ...], ...]) -> None:
    data = table.data
    require(data.num_rows == len(expected) and data.num_cols == len(expected[0]),
            "table dimensions changed")
    cells = {}
    for cell in data.table_cells:
        key = (cell.start_row_offset_idx, cell.start_col_offset_idx)
        require(key not in cells, "duplicate cell coordinate")
        require(cell.end_row_offset_idx == key[0] + 1 and cell.end_col_offset_idx == key[1] + 1,
                "unexpected cell span")
        cells[key] = cell.text.strip()
    require(cells == {(i, j): value for i, row in enumerate(expected)
                      for j, value in enumerate(row)}, "table cell associations changed")


def check_word(doc) -> dict:
    texts = [item.text for item in doc.texts]
    expected = ("KKNOW WORD ROOT", "KKNOW WORD ALPHA", "KKNOW WORD CHILD", "KKNOW WORD OMEGA")
    require(all(texts.count(value) == 1 for value in expected), "missing or duplicate Word text")
    require([texts.index(value) for value in expected] == sorted(texts.index(value) for value in expected),
            "Word text order changed")
    headings = {item.text: getattr(item, "level", None) for item in doc.texts if item.text in expected}
    require(headings["KKNOW WORD ROOT"] == 1 and headings["KKNOW WORD CHILD"] == 2,
            "Word heading levels changed")
    require(len(doc.tables) == 1, "Word table missing")
    check_table(doc.tables[0], (("Component", "Quantity"), ("Copper", "17"), ("Steel", "29")))
    # DOCX structure is not proof of rendered pagination.
    return {"headings": 2, "tables": 1, "location_basis": "document_structure"}


def page_of(item) -> int:
    pages = {loc.page_no for loc in item.prov}
    require(len(pages) == 1, "missing or ambiguous page/slide provenance")
    return next(iter(pages))


def check_workbook(doc) -> dict:
    require(set(doc.pages) == {1, 2}, "worksheet page identities changed")
    require(len(doc.tables) == 2, "worksheet tables missing")
    tables = {page_of(table): table for table in doc.tables}
    require(set(tables) == {1, 2}, "worksheet table provenance mismatch")
    check_table(tables[1], (("Part", "Units"), ("Copper", "17"), ("Steel", "29")))
    check_table(tables[2], (("Cost", "USD"), ("Shipping", "43"), ("Handling", "59")))
    return {"worksheets": 2, "tables": 2, "location_basis": "worksheet_order_and_cell_offsets"}


def check_slides(doc) -> dict:
    require(set(doc.pages) == {1, 2}, "slide identities changed")
    for number, text in enumerate(("KKNOW SLIDE ALPHA", "KKNOW SLIDE OMEGA"), 1):
        items = [item for item in doc.texts if item.text == text]
        require(len(items) == 1 and page_of(items[0]) == number, "slide text provenance mismatch")
        for loc in items[0].prov:
            box = loc.bbox
            size = doc.pages[number].size
            require(all(math.isfinite(v) for v in (box.l, box.r, box.t, box.b)), "invalid slide coordinates")
            require(0 <= min(box.l, box.r) < max(box.l, box.r) <= size.width, "slide x bounds")
            require(0 <= min(box.t, box.b) < max(box.t, box.b) <= size.height, "slide y bounds")
    require(len(doc.tables) == 1 and page_of(doc.tables[0]) == 2, "slide table provenance mismatch")
    check_table(doc.tables[0], (("Part", "Count"), ("Cable", "71")))
    return {"slides": 2, "tables": 1, "location_basis": "slide_and_shape_provenance"}


def main() -> None:
    require(version("docling-slim") == "2.152.0", "unexpected candidate release")
    start = time.monotonic()
    results = {}
    profiles = (
        ("docx", InputFormat.DOCX, write_word, check_word),
        ("xlsx", InputFormat.XLSX, write_workbook, check_workbook),
        ("pptx", InputFormat.PPTX, write_slides, check_slides),
    )
    with tempfile.TemporaryDirectory() as directory:
        for ext, input_format, author, check in profiles:
            path = Path(directory) / f"fixture.{ext}"
            author(path)
            original = path.read_bytes()
            require(0 < len(original) < 262144, "fixture byte budget exceeded")
            converter = DocumentConverter(allowed_formats=[input_format])
            result = converter.convert(path, max_file_size=262144)
            require(result.status == ConversionStatus.SUCCESS, f"{ext} conversion not fully successful")
            details = check(result.document)
            try:
                converter.convert(path, max_file_size=len(original) - 1)
            except ConversionError as exc:
                require("max_file_size" in str(exc), f"{ext} unexpected byte limit rejection")
            else:
                raise RuntimeError(f"{ext} byte limit not enforced")
            require(path.read_bytes() == original, f"{ext} source was mutated")
            results[ext] = {
                **details,
                "fixture_sha256": hashlib.sha256(original).hexdigest(),
                "byte_limit_rejected": True,
            }
    print(json.dumps({
        "scope": "trusted_model_free_office_only",
        "status": "passed",
        "docling_slim": version("docling-slim"),
        "writers": {name: version(name) for name in ("python-docx", "openpyxl", "python-pptx")},
        "formats": results,
        "elapsed_seconds": round(time.monotonic() - start, 3),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
