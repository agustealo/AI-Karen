"""Prespecified semantic-layout measurement, not a production qualification."""
from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2
from docling.datamodel.base_models import ConversionStatus
from proof_native_pdf import pdf, stream, require

# Ground truth is authored independently of model output. Each text role is
# intentionally unambiguous in the fixture; no relabeling of predictions.
PAGES = (
    (
        ("Laboratory inventory report", "title", 26, 740),
        ("Materials and supplies", "section_header", 17, 690),
        ("Inventory was counted on Monday.", "text", 12, 650),
        ("All quantities are recorded below.", "text", 12, 625),
    ),
    (
        ("Quality control results", "section_header", 17, 740),
        ("The samples were tested separately.", "text", 12, 700),
        ("Results are retained for review.", "text", 12, 675),
    ),
    (
        ("Final observations", "section_header", 17, 740),
        ("No additional samples were received.", "text", 12, 700),
        ("The inspection is complete.", "text", 12, 675),
    ),
)
CELLS = (("Material", "Count"), ("Copper", "17"), ("Steel", "29"))
# Header annotations apply to the first row only; no inferred row headers.
EXPECTED_HEADER = {(0, 0), (0, 1)}


def fixture() -> bytes:
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>"]
    for i in range(3):
        objects.append(
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
             f"/Resources << /Font << /F1 6 0 R /F2 7 0 R >> >> "
             f"/Contents {8+i} 0 R >>").encode()
        )
    objects.extend((b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                    b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"))
    for page, rows in enumerate(PAGES, 1):
        commands = []
        for text, role, size, y in rows:
            font = "F1" if role == "text" else "F2"
            commands.append(f"BT /{font} {size} Tf 60 {y} Td ({text}) Tj ET")
        if page == 2:
            for y in (600, 565, 530, 495):
                commands.append(f"60 {y} m 400 {y} l S")
            for x in (60, 250, 400):
                commands.append(f"{x} 495 m {x} 600 l S")
            for row, values in enumerate(CELLS):
                for x, value in zip((73, 263), values, strict=True):
                    font = "F2" if row == 0 else "F1"
                    commands.append(f"BT /{font} 13 Tf {x} {578-35*row} Td ({value}) Tj ET")
        objects.append(stream("\n".join(commands).encode()))
    return pdf(objects)


def source_oracle(raw: bytes) -> None:
    document = pypdfium2.PdfDocument(raw)
    try:
        require(len(document) == len(PAGES), "layout fixture page count")
        for i, rows in enumerate(PAGES):
            expected = [row[0] for row in rows]
            if i == 1:
                expected.extend(value for row in CELLS for value in row)
            page = document[i]
            try:
                text_page = page.get_textpage()
                try:
                    require(text_page.get_text_bounded().split() == " ".join(expected).split(),
                            "layout source oracle mismatch")
                finally:
                    text_page.close()
            finally:
                page.close()
    finally:
        document.close()


def score_text(expected, observed):
    """Exact page/text matching; missing or ambiguous matches never score correct."""
    matches = []
    for page, text, role in expected:
        candidates = [row for row in observed if row["page"] == page and row["text"] == text]
        actual = candidates[0]["role"] if len(candidates) == 1 else None
        matches.append({"page": page, "text": text, "expected": role,
                        "actual": actual, "matches": len(candidates), "correct": actual == role})
    expected_keys = Counter((page, text) for page, text, _ in expected)
    actual_keys = Counter((row["page"], row["text"]) for row in observed)
    return {"expected": len(expected), "correct": sum(row["correct"] for row in matches),
            "missing": sum((expected_keys - actual_keys).values()),
            "unexpected": sum((actual_keys - expected_keys).values()),
            "exact_order": [(page, text) for page, text, _ in expected] ==
                           [(row["page"], row["text"]) for row in observed],
            "matches": matches}


def score_aligned_content(expected, observed):
    """Separate ordered page-token conservation from item-boundary fidelity.

    Align only when the entire page token sequence agrees. No fuzzy matching,
    substring credit, label substitution or dropping unmatched tokens.
    Roles remain the actual predicted roles on each token. An unalignable
    page contributes zero correct passages, never silently disappears.
    """
    expected_tokens = [(page, token) for page, text, _ in expected for token in text.split()]
    observed_tokens = [(row["page"], token) for row in observed for token in row["text"].split()]
    expected_counts = Counter(expected_tokens)
    observed_counts = Counter(observed_tokens)
    page_results = []
    matches = []
    for page in dict.fromkeys(page for page, _, _ in expected):
        passages = [(text, role) for p, text, role in expected if p == page]
        actual = [(token, row["role"]) for row in observed if row["page"] == page
                  for token in row["text"].split()]
        words = [token for text, _ in passages for token in text.split()]
        aligned = words == [token for token, _ in actual]
        page_results.append({"page": page, "aligned": aligned})
        offset = 0
        for text, role in passages:
            length = len(text.split())
            roles = [label for _, label in actual[offset:offset+length]] if aligned else []
            matches.append({"page": page, "text": text, "expected": role,
                            "actual_roles": sorted(set(roles)), "aligned": aligned,
                            "correct": aligned and len(roles) == length and all(r == role for r in roles)})
            offset += length
    return {"expected_passages": len(expected), "correct_passages": sum(m["correct"] for m in matches),
            "expected_tokens": len(expected_tokens), "observed_tokens": len(observed_tokens),
            "missing_page_tokens": sum((expected_counts-observed_counts).values()),
            "unexpected_page_tokens": sum((observed_counts-expected_counts).values()),
            "exact_page_token_order": expected_tokens == observed_tokens,
            "pages": page_results, "matches": matches}


def score_headers(actual):
    return {"expected": len(EXPECTED_HEADER), "true_positive": len(EXPECTED_HEADER & actual),
            "false_positive": len(actual - EXPECTED_HEADER),
            "false_negative": len(EXPECTED_HEADER - actual)}


def score_tables(tables):
    """Only score header roles on a uniquely and exactly corresponding table."""
    expected_cells = {(r, c): value for r, row in enumerate(CELLS)
                      for c, value in enumerate(row)}
    cells = {}
    headers = set()
    duplicates = 0
    exact_spans = True
    table_page_correct = False
    table_dimensions_correct = False
    if len(tables) == 1:
        table = tables[0]
        table_dimensions_correct = (table.data.num_rows == len(CELLS) and
                                    table.data.num_cols == len(CELLS[0]))
        table_page_correct = bool(table.prov) and {p.page_no for p in table.prov} == {2}
        for cell in table.data.table_cells:
            key = (cell.start_row_offset_idx, cell.start_col_offset_idx)
            duplicates += int(key in cells)
            cells[key] = cell.text.strip()
            exact_spans &= (cell.end_row_offset_idx == key[0]+1 and
                            cell.end_col_offset_idx == key[1]+1)
            if cell.column_header:
                headers.add(key)
    table_ok = (len(tables) == 1 and table_page_correct and not duplicates
                and table_dimensions_correct and exact_spans and cells == expected_cells)
    header = score_headers(headers) if table_ok else {
        "expected": len(EXPECTED_HEADER), "true_positive": None,
        "false_positive": None, "false_negative": None,
    }
    header.update({"status": "scored" if table_ok else "unavailable",
                   "reason": None if table_ok else "exact_table_correspondence_not_established",
                   "observed_flagged_cells": sum(cell.column_header for table in tables
                                                 for cell in table.data.table_cells)})
    row_header_flags = sum(cell.row_header for table in tables
                           for cell in table.data.table_cells)
    return {"table_structure_exact": table_ok, "column_headers": header,
            "table_count": len(tables), "table_page_correct": table_page_correct,
            "observed_cells": [{"row": r, "col": c, "text": v}
                               for (r, c), v in sorted(cells.items())],
            "row_header_flags": row_header_flags,
            "table_dimensions_correct": table_dimensions_correct}


def measure_layout(converter, record) -> dict:
    raw = fixture()
    source_oracle(raw)
    expected = [(page, row[0], row[1]) for page, rows in enumerate(PAGES, 1) for row in rows]
    with TemporaryDirectory() as directory:
        path = Path(directory) / "semantic-layout.pdf"
        path.write_bytes(raw)
        result = converter.convert(path, max_num_pages=3, max_file_size=len(raw))
        doc = result.document
        observed = []
        # Use actual document-tree reading order, including picture children.
        for item, _ in doc.iterate_items(traverse_pictures=True):
            if hasattr(item, "text") and item.text.strip():
                pages = {loc.page_no for loc in item.prov}
                observed.append({"page": next(iter(pages)) if len(pages) == 1 else None,
                                 "text": item.text.strip(), "role": item.label.value,
                                 "ref": item.self_ref})
        text = score_text(expected, observed)
        aligned = score_aligned_content(expected, observed)
        table_scores = score_tables(doc.tables)
        header = table_scores["column_headers"]
        complete = result.status == ConversionStatus.SUCCESS and set(doc.pages) == {1, 2, 3}
        exact = (complete and text["correct"] == text["expected"] and not text["missing"]
                 and not text["unexpected"] and text["exact_order"] and table_scores["table_structure_exact"]
                 and header["status"] == "scored"
                 and not header["false_positive"] and not header["false_negative"]
                 and not table_scores["row_header_flags"] and aligned["exact_page_token_order"])
        receipt = {"scope": "authored_three_page_semantic_layout_measurement",
                   "fixture_sha256": hashlib.sha256(raw).hexdigest(),
                   "conversion_complete": complete, "text_roles": text,
                   "aligned_content": aligned,
                   **table_scores,
                   "fixture_semantics_exact": exact,
                   "layout_classification_qualified": False,
                   "status": "measured" if complete else "conversion_failed"}
        record("semantic_layout_measurement", receipt=receipt, observed=observed)
        require(complete, "semantic benchmark conversion incomplete")
        require(path.read_bytes() == raw, "semantic layout source mutated")
        # A measured failure in semantic quality is evidence, not a pass.
        # The existing content/structure gates remain mandatory. This new
        # benchmark is observational until a comparative candidate is chosen.
        return receipt
