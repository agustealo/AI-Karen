"""Prespecified semantic-layout measurement, not a production qualification."""
from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass
from typing import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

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


@dataclass(frozen=True)
class TableSpec:
    page: int
    cells: tuple[tuple[str, ...], ...]
    column_headers: frozenset[tuple[int, int]]

    def __post_init__(self):
        require(self.page > 0 and bool(self.cells) and bool(self.cells[0]), "invalid table specification")
        require(all(len(row) == len(self.cells[0]) for row in self.cells), "ragged table specification")
        require(all(0 <= r < len(self.cells) and 0 <= c < len(self.cells[0])
                    for r, c in self.column_headers), "invalid expected header coordinate")


@dataclass(frozen=True)
class FixtureSpec:
    fixture_id: str
    render: Callable[[], bytes]
    sha256: str
    source_pages: tuple[tuple[str, ...], ...]
    passages: tuple[tuple[int, str, str], ...]
    table: TableSpec
    scope: str
    # Geometry-aware fixtures may have a physical extraction order distinct
    # from their authored logical reading order.
    source_order_exact: bool = True
    # Explicit authored heading levels, keyed by page and exact text.
    heading_levels: tuple[tuple[int, str, int], ...] = ()

    def __post_init__(self):
        require(bool(self.fixture_id) and bool(self.source_pages), "invalid fixture identity")
        require(1 <= self.table.page <= len(self.source_pages), "invalid table page")
        require(all(1 <= page <= len(self.source_pages) and bool(text.strip()) and bool(role)
                    for page, text, role in self.passages), "invalid expected passage")
        keys = [(p, t) for p, t, _ in self.heading_levels]
        require(len(keys) == len(set(keys)), "duplicate expected heading")
        require(all(type(level) is int and level > 0 and
                    self.passages.count((p, t, "section_header")) == 1
                    for p, t, level in self.heading_levels), "invalid expected heading")
        if self.heading_levels:
            require(set(keys) == {(p, t) for p, t, role in self.passages
                                  if role == "section_header"}, "incomplete expected headings")


BASELINE_TABLE = TableSpec(2, CELLS, frozenset(EXPECTED_HEADER))
BASELINE = FixtureSpec(
    fixture_id="laboratory-inventory-v1",
    render=fixture,
    sha256="d35913fac65023360952f8dd95f1e4eccd024bf2cb4ed54980bbdf3972d8cad0",
    source_pages=tuple(tuple(row[0] for row in rows) +
                       (tuple(value for row in CELLS for value in row) if page == 2 else ())
                       for page, rows in enumerate(PAGES, 1)),
    passages=tuple((page, row[0], row[1]) for page, rows in enumerate(PAGES, 1) for row in rows),
    table=BASELINE_TABLE,
    scope="authored_three_page_semantic_layout_measurement",
)


def source_oracle(raw: bytes, spec: FixtureSpec = BASELINE) -> None:
    import pypdfium2

    require(hashlib.sha256(raw).hexdigest() == spec.sha256, "semantic fixture digest mismatch")
    document = pypdfium2.PdfDocument(raw)
    try:
        require(len(document) == len(spec.source_pages), "layout fixture page count")
        for i, expected in enumerate(spec.source_pages):
            page = document[i]
            try:
                text_page = page.get_textpage()
                try:
                    actual = text_page.get_text_bounded().split()
                    expected_tokens = " ".join(expected).split()
                    require((actual == expected_tokens if spec.source_order_exact else
                             Counter(actual) == Counter(expected_tokens)),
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


def score_reading_order(expected, observed):
    """Role-independent, page-qualified token order; never sort model output.

    Exact conservation and exact sequence are separate. Pairwise order is
    measured only for uniquely occurring expected tokens on a conserved
    page; repeated tokens remain covered by exact sequence equality.
    """
    expected_tokens = [(page, token) for page, text, _ in expected for token in text.split()]
    actual_tokens = [(row["page"], token) for row in observed for token in row["text"].split()]
    counts = Counter(expected_tokens)
    actual_counts = Counter(actual_tokens)
    conserved = counts == actual_counts
    pages = []
    for page in dict.fromkeys(p for p, _ in expected_tokens):
        want = [t for p, t in expected_tokens if p == page]
        got = [t for p, t in actual_tokens if p == page]
        page_conserved = Counter(want) == Counter(got)
        unique = [t for t in want if counts[(page, t)] == 1]
        pairs = len(unique) * (len(unique) - 1) // 2
        correct = None
        if page_conserved:
            positions = {t: i for i, t in enumerate(got)}
            correct = sum(positions[a] < positions[b] for i, a in enumerate(unique)
                          for b in unique[i+1:])
        pages.append({"page": page, "tokens_conserved": page_conserved,
                      "exact_order": want == got, "unique_token_pairs": pairs,
                      "correct_unique_token_pairs": correct})
    return {"tokens_conserved": conserved, "exact_order": expected_tokens == actual_tokens,
            "missing_tokens": sum((counts - actual_counts).values()),
            "unexpected_tokens": sum((actual_counts - counts).values()),
            "pages": pages}


def score_heading_hierarchy(expected, observed, levels):
    """Compare explicit heading levels and logical section ancestry.

    This measures the SDK heading-level sequence, not the document-tree
    parent pointers. No typography-based repair or inferred missing levels.
    """
    if not levels:
        return {"status": "unannotated"}
    wanted = {(p, t): level for p, t, level in levels}
    def paths(rows):
        stack = []
        result = {}
        for row in rows:
            key = (row["page"], row["text"])
            role = row["role"]
            if role == "title":
                stack = []
            if role == "section_header":
                level = row.get("level")
                if type(level) is not int or level < 1:
                    stack = [(None, key)]
                else:
                    while stack and stack[-1][0] is not None and stack[-1][0] >= level:
                        stack.pop()
                    stack.append((level, key))
            result.setdefault(key, []).append((role, row.get("level"), tuple(stack)))
        return result
    expected_rows = [{"page": p, "text": t, "role": role, "level": wanted.get((p, t))}
                     for p, t, role in expected]
    target = paths(expected_rows)
    actual = paths(observed)
    matches = []
    for p, t, role in expected:
        key = (p, t)
        candidates = actual.get(key, [])
        valid = len(candidates) == 1 and len(target[key]) == 1
        predicted = candidates[0] if valid else None
        expected_path = target[key][0][2]
        ancestry_exact = (valid and predicted[0] == role and predicted[2] == expected_path)
        matches.append({"page": p, "text": t, "role": role,
                        "expected_level": wanted.get(key),
                        "actual_level": predicted[1] if predicted else None,
                        "level_exact": (valid and predicted[0] == "section_header" and
                                        type(predicted[1]) is int and predicted[1] > 0 and
                                        predicted[1] == wanted[key]) if key in wanted else None,
                        "expected_ancestry": expected_path,
                        "actual_ancestry": predicted[2] if predicted else None,
                        "ancestry_exact": ancestry_exact})
    return {"status": "measured", "expected_headings": len(levels),
            "correct_heading_levels": sum(m["level_exact"] is True for m in matches),
            "expected_passages": len(expected),
            "correct_ancestry": sum(m["ancestry_exact"] for m in matches),
            "matches": matches}


def role_confusion(text_scores):
    """Strict passage matching; missing and ambiguous are explicit outcomes."""
    counts = Counter((m["expected"], "missing" if m["matches"] == 0 else
                      "ambiguous" if m["matches"] != 1 else m["actual"])
                     for m in text_scores["matches"])
    return [{"expected": expected, "observed": observed, "count": count}
            for (expected, observed), count in sorted(counts.items())]


def score_headers(actual, expected=BASELINE_TABLE.column_headers):
    return {"expected": len(expected), "true_positive": len(expected & actual),
            "false_positive": len(actual - expected),
            "false_negative": len(expected - actual)}


def score_tables(tables, spec: TableSpec = BASELINE_TABLE):
    """Only score header roles on a uniquely and exactly corresponding table."""
    expected_cells = {(r, c): value for r, row in enumerate(spec.cells)
                      for c, value in enumerate(row)}
    cells = {}
    headers = set()
    duplicates = 0
    exact_spans = True
    table_page_correct = False
    table_dimensions_correct = False
    if len(tables) == 1:
        table = tables[0]
        table_dimensions_correct = (table.data.num_rows == len(spec.cells) and
                                    table.data.num_cols == len(spec.cells[0]))
        table_page_correct = bool(table.prov) and {p.page_no for p in table.prov} == {spec.page}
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
    header = score_headers(headers, spec.column_headers) if table_ok else {
        "expected": len(spec.column_headers), "true_positive": None,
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


def _layout_number(value, *, positive=False):
    require(type(value) in (int, float) and math.isfinite(value)
            and abs(value) <= 1_000_000 and (not positive or value > 0),
            "invalid layout observation number")
    return value


def _layout_box(box):
    origin = box.coord_origin.value
    require(origin in {"TOPLEFT", "BOTTOMLEFT"}, "unknown coordinate origin")
    return {"l": _layout_number(box.l), "t": _layout_number(box.t),
            "r": _layout_number(box.r), "b": _layout_number(box.b),
            "coord_origin": origin}


def observe_retained_layout(result, expected_pages):
    """Project retained SDK clusters, not raw detector output or a new scorer.

    In 2.152.0 the postprocessing stage replaces page.predictions.layout;
    table/assembly stages may further consume or modify those clusters.
    Geometry is reported in its original coordinate system, never used to
    infer a gold label or claim a cluster-to-document-item correspondence.
    """
    from docling_core.types.doc import DocItemLabel

    evidence = {"scope": "synthetic_calibration_retained_layout",
                "raw_detector": {"status": "unavailable", "reason": "not_retained"},
                "actual_model_input": {"status": "unavailable", "reason": "not_retained"},
                "retained_layout": {"status": "unavailable", "pages": []},
                "final_items": {"status": "unavailable", "items": []},
                "causal_attribution_proven": False,
                "layout_classification_qualified": False}
    # Observe only the existing conversion result. No new model call, render,
    # image retention, converter reconfiguration or SDK hook.
    try:
        pages = result.pages
        require(type(expected_pages) is int and 0 < expected_pages <= 8,
                "invalid layout fixture page count")
        require(len(pages) == expected_pages, "retained page coverage incomplete")
        numbers = [p.page_no for p in pages]
        require(all(type(n) is int for n in numbers)
                and set(numbers) == set(range(1, expected_pages + 1)),
                "retained page identity invalid")
        projected = []
        for page in pages:
            size = page.size
            width = _layout_number(size.width, positive=True)
            height = _layout_number(size.height, positive=True)
            prediction = page.predictions.layout
            if prediction is None:
                projected.append({"page": page.page_no, "width": width, "height": height,
                                  "status": "unavailable", "clusters": []})
                continue
            clusters, seen = [], set()
            shared_occurrences = 0
            # A flat path preserves nesting without recursive serialization,
            # and the fixed bound prevents huge/cyclic diagnostic payloads.
            pending = [(cluster, (i,), frozenset()) for i, cluster in enumerate(prediction.clusters)]
            require(len(pending) <= 256, "layout cluster limit")
            while pending:
                cluster, path, ancestors = pending.pop(0)
                require(len(clusters) < 256 and len(path) <= 8, "layout cluster limit")
                identity = id(cluster)
                # The pinned SDK can share a regular cluster between overlapping
                # picture and table wrappers. Only ancestor revisits are cycles.
                require(identity not in ancestors, "layout cluster cycle")
                shared_occurrences += int(identity in seen)
                seen.add(identity)
                confidence = _layout_number(cluster.confidence)
                require(0 <= confidence <= 1, "layout confidence invalid")
                require(type(cluster.id) is int and 0 <= cluster.id <= 1_000_000,
                        "layout cluster ID invalid")
                label = cluster.label.value
                require(label in {item.value for item in DocItemLabel}, "layout label invalid")
                clusters.append({"path": list(path), "cluster_id": cluster.id,
                                 "label": label, "confidence": confidence,
                                 "bbox": _layout_box(cluster.bbox),
                                 "cell_count": len(cluster.cells)})
                require(len(clusters) + len(pending) + len(cluster.children) <= 256,
                        "layout cluster limit")
                lineage = ancestors | {identity}
                pending[0:0] = [(child, (*path, i), lineage)
                                for i, child in enumerate(cluster.children)]
            projected.append({"page": page.page_no, "width": width, "height": height,
                              "status": "observed", "clusters": clusters,
                              "shared_cluster_occurrences": shared_occurrences})
        evidence["retained_layout"] = {
            "status": "observed" if all(p["status"] == "observed" for p in projected)
                      else "partial_or_unavailable",
            "pages": projected,
        }
    except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
        evidence["retained_layout"]["reason"] = "invalid_or_unavailable_sdk_observation"

    try:
        items = []
        for item, _ in result.document.iterate_items(traverse_pictures=True):
            require(len(items) < 256 and len(item.prov) <= 16, "final item observation limit")
            label = item.label.value
            ref = item.self_ref
            require(label in {member.value for member in DocItemLabel}
                    and type(ref) is str and ref.startswith("#/") and len(ref) <= 128,
                    "final item identity invalid")
            locators = []
            for loc in item.prov:
                require(type(loc.page_no) is int and 1 <= loc.page_no <= expected_pages,
                        "final item page invalid")
                locators.append({"page": loc.page_no, "bbox": _layout_box(loc.bbox)})
            items.append({"ref": ref, "label": label, "locators": locators})
        require(len({item["ref"] for item in items}) == len(items), "duplicate final item reference")
        evidence["final_items"] = {"status": "observed", "items": items}
    except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
        evidence["final_items"]["reason"] = "invalid_or_unavailable_sdk_observation"
    return evidence


def source_annotation_digest(source_sha256, observed):
    """Bind annotation proposals to original bytes and the exact ordered extraction."""
    import json
    require(type(source_sha256) is str and len(source_sha256) == 64
            and all(c in "0123456789abcdef" for c in source_sha256), "invalid source digest")
    require(len(observed) <= 256, "annotation source limit")
    refs = set()
    for row in observed:
        require(type(row["ref"]) is str and row["ref"].startswith("#/")
                and len(row["ref"]) <= 128 and row["ref"] not in refs,
                "invalid or duplicate annotation source reference")
        require(type(row["page"]) is int and row["page"] > 0
                and type(row["text"]) is str and 0 < len(row["text"]) <= 16384,
                "invalid annotation source passage")
        refs.add(row["ref"])
    payload = json.dumps([source_sha256, observed], sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def validate_semantic_annotations(source_sha256, observed, proposal):
    """Qualification-only overlay: never mutate SDK items or accept new content.

    A validated proposal is structurally admissible, not semantically true.
    Unmentioned items retain their original predictions; explicit abstention
    is represented by omission. No candidate receives ground truth here.
    """
    from copy import deepcopy
    digest = source_annotation_digest(source_sha256, observed)
    require(type(proposal) is dict and set(proposal) == {"source_digest", "annotations"},
            "invalid annotation envelope")
    require(proposal["source_digest"] == digest, "stale annotation source")
    annotations = proposal["annotations"]
    require(type(annotations) is list and len(annotations) <= len(observed),
            "invalid annotation inventory")
    by_ref = {row["ref"]: row for row in observed}
    accepted = {}
    for annotation in annotations:
        require(type(annotation) is dict and set(annotation) == {"ref", "role", "level"},
                "invalid annotation fields")
        ref, role, level = annotation["ref"], annotation["role"], annotation["level"]
        require(type(ref) is str and ref in by_ref and ref not in accepted,
                "unknown or duplicate annotation reference")
        require(by_ref[ref]["role"] in {"title", "section_header", "text"},
                "annotation source role ineligible")
        require(type(role) is str and role in {"title", "section_header", "text"},
                "annotation role ineligible")
        require((type(level) is int and 1 <= level <= 6) if role == "section_header"
                else level is None, "invalid annotation heading level")
        accepted[ref] = (role, level)
    overlay = deepcopy(observed)
    for row in overlay:
        if row["ref"] in accepted:
            row["role"], row["level"] = accepted[row["ref"]]
    # Do not claim a valid hierarchy where an ancestor is absent. Only
    # Proposals touching headings or changing title boundaries require a
    # complete valid sequence. Empty proposals retain upstream predictions.
    if any(by_ref[ref]["role"] == "section_header" or role == "section_header"
           or (by_ref[ref]["role"] == "title") != (role == "title")
           for ref, (role, _) in accepted.items()):
        previous = 0
        for row in overlay:
            if row["role"] == "title":
                previous = 0
            elif row["role"] == "section_header":
                level = row.get("level")
                require(type(level) is int and 1 <= level <= min(6, previous + 1),
                        "unsupported annotation hierarchy")
                previous = level
    return overlay



def measure_layout(converter, record, spec: FixtureSpec = BASELINE, *, observe_stages=False,
                   capture_extraction: Callable[[bytes, list[dict]], None] | None = None) -> dict:
    """Measure the existing oracle; optionally capture detached verified extraction.

    This in-process hook is not model authorization. The corpus owner decides
    which source identities may be used for annotation qualification.
    """
    from docling.datamodel.base_models import ConversionStatus

    raw = spec.render()
    source_oracle(raw, spec)
    expected = spec.passages
    with TemporaryDirectory() as directory:
        path = Path(directory) / "semantic-layout.pdf"
        path.write_bytes(raw)
        result = converter.convert(path, max_num_pages=len(spec.source_pages), max_file_size=len(raw))
        doc = result.document
        observed = []
        # Use actual document-tree reading order, including picture children.
        for item, _ in doc.iterate_items(traverse_pictures=True):
            if hasattr(item, "text") and item.text.strip():
                pages = {loc.page_no for loc in item.prov}
                observed.append({"page": next(iter(pages)) if len(pages) == 1 else None,
                                 "text": item.text.strip(), "role": item.label.value,
                                 "ref": item.self_ref, "level": getattr(item, "level", None)})
        text = score_text(expected, observed)
        aligned = score_aligned_content(expected, observed)
        reading_order = score_reading_order(expected, observed)
        hierarchy = score_heading_hierarchy(expected, observed, spec.heading_levels)
        table_scores = score_tables(doc.tables, spec.table)
        header = table_scores["column_headers"]
        complete = result.status == ConversionStatus.SUCCESS and set(doc.pages) == set(range(1, len(spec.source_pages) + 1))
        exact = (complete and text["correct"] == text["expected"] and not text["missing"]
                 and not text["unexpected"] and text["exact_order"] and table_scores["table_structure_exact"]
                 and header["status"] == "scored"
                 and not header["false_positive"] and not header["false_negative"]
                 and not table_scores["row_header_flags"] and aligned["exact_page_token_order"]
                 and (hierarchy["status"] == "unannotated" or
                      (hierarchy["correct_heading_levels"] == hierarchy["expected_headings"] and
                       hierarchy["correct_ancestry"] == hierarchy["expected_passages"])))
        receipt = {"scope": spec.scope, "fixture_id": spec.fixture_id,
                   "fixture_sha256": hashlib.sha256(raw).hexdigest(),
                   "conversion_complete": complete, "text_roles": text,
                   "aligned_content": aligned, "reading_order": reading_order,
                   "heading_hierarchy": hierarchy, "role_confusion": role_confusion(text),
                   **table_scores,
                   "fixture_semantics_exact": exact,
                   "layout_classification_qualified": False,
                   "status": "measured" if complete else "conversion_failed"}
        if capture_extraction is not None and complete:
            # Require the SDK input identity as well as the on-disk source.
            # Capture before diagnostic callbacks can mutate the row objects.
            require(path.read_bytes() == raw, "semantic layout source mutated")
            sdk_input = getattr(result, "input", None)
            require(getattr(sdk_input, "document_hash", None) == receipt["fixture_sha256"]
                    and type(getattr(sdk_input, "page_count", None)) is int
                    and sdk_input.page_count == len(spec.source_pages),
                    "semantic layout extraction source identity mismatch")
            capture_extraction(raw, [dict(row) for row in observed])
        record("semantic_layout_measurement", receipt=receipt, observed=observed)
        if observe_stages:
            record("calibration_layout_stage_observation", fixture_id=spec.fixture_id,
                   fixture_sha256=receipt["fixture_sha256"],
                   evidence=observe_retained_layout(result, len(spec.source_pages)))
        require(complete, "semantic benchmark conversion incomplete")
        require(path.read_bytes() == raw, "semantic layout source mutated")
        # A measured failure in semantic quality is evidence, not a pass.
        # The existing content/structure gates remain mandatory. This new
        # benchmark is observational until a comparative candidate is chosen.
        return receipt
