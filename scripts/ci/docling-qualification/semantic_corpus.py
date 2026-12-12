"""Authored synthetic corpus, separate from the historical baseline.

No model-generated labels, tuning, or production qualification.
"""
from dataclasses import dataclass
import hashlib
import json
from collections import Counter
from collections.abc import Callable

from proof_native_pdf import pdf, stream, require
from proof_semantic_layout import (BASELINE, FixtureSpec, TableSpec, source_oracle, measure_layout,
                                   source_annotation_digest, validate_semantic_annotations)


def render_document(rows, cells, columns=None):
    commands = [f"BT /{'F1' if role == 'text' else 'F2'} {size} Tf 60 {y} Td ({text}) Tj ET"
                for text, role, size, y in rows] if columns is None else [
        f"BT /{'F1' if role == 'text' else 'F2'} {size} Tf {x} {y} Td ({text}) Tj ET"
        for text, role, size, y, x in columns
    ]
    cols, width, top = len(cells[0]), 144, 560
    bottom, right = top - 32 * len(cells), 60 + cols * width
    for i in range(len(cells) + 1):
        y = top - 32 * i
        commands.append(f"60 {y} m {right} {y} l S")
    for i in range(cols + 1):
        x = 60 + width * i
        commands.append(f"{x} {bottom} m {x} {top} l S")
    for i, row in enumerate(cells):
        for j, value in enumerate(row):
            commands.append(f"BT /{'F2' if i == 0 else 'F1'} 12 Tf {72 + width*j} {top-21-32*i} Td ({value}) Tj ET")
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        stream("\n".join(commands).encode()),
    ])


@dataclass(frozen=True)
class CorpusEntry:
    partition: str
    spec: FixtureSpec


def entry(identity, partition, digest, rows, cells, columns=None, heading_levels=()):
    return CorpusEntry(partition, FixtureSpec(
        fixture_id=identity,
        render=lambda: render_document(rows, cells, columns),
        sha256=digest,
        source_pages=(tuple(row[0] for row in rows) + tuple(v for row in cells for v in row),),
        passages=tuple((1, text, role) for text, role, _, _ in rows),
        table=TableSpec(1, cells, frozenset((0, c) for c in range(len(cells[0])))),
        scope="authored_independent_semantic_measurement",
        source_order_exact=columns is None,
        heading_levels=heading_levels,
    ))


CORPUS = (
    entry("equipment-maintenance-v1", "calibration",
          "ab03abf231d8e6d39dc3d8ce1bcea69f49988b70a6d86e2139ba130b3a5c6b5f",
          (("Equipment maintenance log", "title", 24, 740,), ("Inspection routine", "section_header", 17, 690,), ("Lubricate bearings before startup.", "text", 12, 650,), ("Record vibration after servicing.", "text", 12, 620,),),
          (("Assembly", "Interval",), ("Motor", "Weekly",), ("Coupling", "Monthly",),)),
    entry("warehouse-dispatch-v1", "calibration",
          "df0878990f701fd8e20477698e368f582c0a2f7f377be827d5dbcec38ccb42fd",
          (("Warehouse dispatch summary", "title", 24, 740,), ("Shipment allocation", "section_header", 17, 690,), ("Verify seals before loading.", "text", 12, 650,), ("Retain signed delivery manifests.", "text", 12, 620,),),
          (("Route", "Crates", "Mass",), ("North", "12", "84",), ("South", "21", "126",),)),
    entry("technical-inspection-v1", "evaluation",
          "55d14bf6c62e8be67e6f556a46ec2de7e2f995a79a224a73d981091cf37e13c3",
          (("Bridge inspection record", "title", 24, 740,), ("Surface assessment", "section_header", 17, 690,), ("Inspect expansion joints for wear.", "text", 12, 650,), ("Photograph defects for engineering review.", "text", 12, 620,),),
          (("Location", "Condition",), ("Pier A", "Stable",), ("Deck B", "Cracked",), ("Bearing C", "Worn",),)),
    entry("procurement-schedule-v1", "evaluation",
          "b55bb87c9977a84d35f53391c0bf286f7a0a50e01d0bd76ec39205bbb601d3d2",
          (("Procurement schedule", "title", 24, 740,), ("Approved requisitions", "section_header", 17, 690,), ("Confirm supplier quotations independently.", "text", 12, 650,), ("Release orders after budget approval.", "text", 12, 620,),),
          (("Item", "Units", "Rate",), ("Gasket", "36", "8",), ("Valve", "14", "52",), ("Filter", "25", "19",),)),
    entry("coastal-monitoring-v1", "calibration",
          "011e1f1830435434182fb2f37d68c17c17450ed06ec1d2deb6b8ee4cb27f1c12",
          (("Coastal monitoring bulletin", "title", 24, 740,), ("Tidal observations", "section_header", 16, 690,), ("Measure currents daily.", "text", 12, 665,), ("Archive buoy readings.", "text", 12, 640,), ("Habitat observations", "section_header", 16, 690,), ("Inspect nesting areas.", "text", 12, 665,), ("Log shoreline changes.", "text", 12, 640,),),
          (("Station", "Depth",), ("Harbor", "18",), ("Lagoon", "7",),),
          columns=(("Coastal monitoring bulletin", "title", 24, 740, 60,), ("Tidal observations", "section_header", 16, 690, 60,), ("Measure currents daily.", "text", 12, 665, 60,), ("Archive buoy readings.", "text", 12, 640, 60,), ("Habitat observations", "section_header", 16, 690, 330,), ("Inspect nesting areas.", "text", 12, 665, 330,), ("Log shoreline changes.", "text", 12, 640, 330,),)),
    entry("archive-conservation-v1", "evaluation",
          "c6dc66745f1680b7b6275e0e6c76d661b8cba24d9e4f686b7c1421041587a9fa",
          (("Archive conservation brief", "title", 24, 740,), ("Storage conditions", "section_header", 16, 690,), ("Monitor cabinet humidity.", "text", 12, 665,), ("Separate damaged folders.", "text", 12, 640,), ("Restoration sequence", "section_header", 16, 690,), ("Stabilize fragile bindings.", "text", 12, 665,), ("Document treatment outcomes.", "text", 12, 640,),),
          (("Collection", "Boxes",), ("Maps", "23",), ("Letters", "41",),),
          columns=(("Archive conservation brief", "title", 24, 740, 60,), ("Storage conditions", "section_header", 16, 690, 60,), ("Monitor cabinet humidity.", "text", 12, 665, 60,), ("Separate damaged folders.", "text", 12, 640, 60,), ("Restoration sequence", "section_header", 16, 690, 330,), ("Stabilize fragile bindings.", "text", 12, 665, 330,), ("Document treatment outcomes.", "text", 12, 640, 330,),)),
    entry("water-treatment-hierarchy-v1", "calibration",
          "78e656cef36393add1205393fcfa135e7affc2299d93f63bba0c99a5eef7e747",
          (("Water treatment handbook", "title", 24, 750,), ("1 Filtration", "section_header", 18, 715,), ("1.1 Intake screening", "section_header", 14, 690,), ("Remove coarse debris.", "text", 12, 670,), ("1.2 Media inspection", "section_header", 14, 645,), ("Check filter resistance.", "text", 12, 625,), ("2 Disinfection", "section_header", 18, 600,), ("Verify residual levels.", "text", 12, 580,),),
          (("Stage", "Target",), ("Intake", "8",), ("Outlet", "3",),),
          heading_levels=((1, "1 Filtration", 1,), (1, "1.1 Intake screening", 2,), (1, "1.2 Media inspection", 2,), (1, "2 Disinfection", 1,),)),
    entry("seed-storage-hierarchy-v1", "evaluation",
          "1d3da4f8ae7d4016998c6a9cd245a7c1d5251ebaff46ae51385c1cfb3f554691",
          (("Seed storage handbook", "title", 24, 750,), ("1 Receiving", "section_header", 18, 715,), ("1.1 Batch screening", "section_header", 14, 690,), ("Inspect incoming samples.", "text", 12, 670,), ("1.2 Moisture testing", "section_header", 14, 645,), ("Record measured humidity.", "text", 12, 625,), ("2 Preservation", "section_header", 18, 600,), ("Seal verified containers.", "text", 12, 580,),),
          (("Batch", "Count",), ("Millet", "16",), ("Barley", "28",),),
          heading_levels=((1, "1 Receiving", 1,), (1, "1.1 Batch screening", 2,), (1, "1.2 Moisture testing", 2,), (1, "2 Preservation", 1,),)),
)


def validate_corpus(entries=CORPUS):
    """Reject overlap by identity, exact bytes, or normalized source inventory."""
    ids = {BASELINE.fixture_id}
    digests = {BASELINE.sha256}
    sources = {tuple(tuple(" ".join(page).split()) for page in BASELINE.source_pages)}
    partitions = set()
    for item in entries:
        require(item.partition in {"calibration", "evaluation"}, "unknown corpus partition")
        spec = item.spec
        require(spec.fixture_id not in ids, "duplicate corpus fixture identity")
        raw = spec.render()
        digest = hashlib.sha256(raw).hexdigest()
        require(digest not in digests, "duplicate corpus fixture bytes")
        signature = tuple(tuple(" ".join(page).split()) for page in spec.source_pages)
        require(signature not in sources, "duplicate corpus source inventory")
        source_oracle(raw, spec)
        ids.add(spec.fixture_id)
        digests.add(digest)
        sources.add(signature)
        partitions.add(item.partition)
    require(partitions == {"calibration", "evaluation"}, "missing corpus partition")


# Qualification-only limits. Never use this boundary as model admission.
_ANNOTATION_SOURCE_BYTES = 1024 * 1024
_ANNOTATION_INPUT_BYTES = 64 * 1024
_ANNOTATION_OUTPUT_BYTES = 256 * 1024
_ANNOTATION_ROW_FIELDS = frozenset({"ref", "page", "text", "role", "level"})


def prepare_calibration_annotation_input(raw: bytes, observed: list[dict]) -> str:
    """Serialize only extracted rows from a pinned calibration source.

    The trusted caller owns extraction and governed inference. This is not
    an authorization grant, and an accepted digest is not proof of extraction.
    Never include authored roles, expected passages or evaluation examples.
    """
    require(type(raw) is bytes and 0 < len(raw) <= _ANNOTATION_SOURCE_BYTES,
            "invalid calibration annotation source")
    source_sha = hashlib.sha256(raw).hexdigest()
    matches = [entry.spec for entry in CORPUS
               if entry.partition == "calibration" and entry.spec.sha256 == source_sha]
    require(len(matches) == 1, "annotation source is not pinned calibration")
    require(type(observed) is list and len(observed) <= 256,
            "invalid annotation row inventory")
    for row in observed:
        require(type(row) is dict and set(row) == _ANNOTATION_ROW_FIELDS,
                "invalid annotation row fields")
        require(type(row["page"]) is int and 1 <= row["page"] <= len(matches[0].source_pages),
                "invalid annotation row page")
        require(type(row["role"]) is str and 0 < len(row["role"]) <= 64
                and (row["level"] is None or
                     (type(row["level"]) is int and 1 <= row["level"] <= 6)),
                "invalid annotation row role or level")
    digest = source_annotation_digest(source_sha, observed)
    payload = json.dumps({"source_digest": digest, "rows": observed},
                         ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    require(len(payload) <= _ANNOTATION_INPUT_BYTES, "annotation input exceeds limit")
    return payload


def validate_calibration_annotation_response(raw: bytes, observed: list[dict],
                                             response_text: str) -> list[dict]:
    """Decode one bounded JSON proposal and reuse the non-mutating oracle.

    Completion provenance, budget, policy and provider identity must already
    have been verified by the governed runtime; this only validates content.
    """
    prepare_calibration_annotation_input(raw, observed)
    require(type(response_text) is str and len(response_text) <= _ANNOTATION_OUTPUT_BYTES,
            "invalid annotation response size")
    try:
        encoded = response_text.encode("utf-8")
    except UnicodeError:
        raise RuntimeError("invalid annotation response encoding") from None
    require(len(encoded) <= _ANNOTATION_OUTPUT_BYTES, "invalid annotation response size")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate object key")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("nonfinite JSON constant")

    try:
        proposal = json.loads(response_text, object_pairs_hook=unique_object,
                              parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise RuntimeError("invalid annotation response JSON") from None
    return validate_semantic_annotations(hashlib.sha256(raw).hexdigest(), observed, proposal)


def summarize_structure(receipts):
    orders = [r["reading_order"] for r in receipts]
    pages = [p for order in orders for p in order["pages"]]
    scored = [p for p in pages if p["correct_unique_token_pairs"] is not None]
    hierarchies = [r["heading_hierarchy"] for r in receipts
                   if r["heading_hierarchy"]["status"] == "measured"]
    confusion = Counter()
    for r in receipts:
        for cell in r["role_confusion"]:
            confusion[(cell["expected"], cell["observed"])] += cell["count"]
    return {
        "reading_order": {
            "expected_documents": len(orders),
            "exact_documents": sum(o["exact_order"] for o in orders),
            "conserved_documents": sum(o["tokens_conserved"] for o in orders),
            "missing_tokens": sum(o["missing_tokens"] for o in orders),
            "unexpected_tokens": sum(o["unexpected_tokens"] for o in orders),
            "expected_pages": len(pages),
            "scored_pair_pages": len(scored),
            "expected_unique_token_pairs": sum(p["unique_token_pairs"] for p in pages),
            "scored_unique_token_pairs": sum(p["unique_token_pairs"] for p in scored),
            "correct_unique_token_pairs": sum(p["correct_unique_token_pairs"] for p in scored),
        },
        "heading_hierarchy": {
            "annotated_documents": len(hierarchies),
            "unannotated_documents": len(receipts) - len(hierarchies),
            "expected_headings": sum(h["expected_headings"] for h in hierarchies),
            "correct_heading_levels": sum(h["correct_heading_levels"] for h in hierarchies),
            "expected_passages": sum(h["expected_passages"] for h in hierarchies),
            "correct_ancestry": sum(h["correct_ancestry"] for h in hierarchies),
        },
        "role_confusion": [{"expected": e, "observed": o, "count": n}
                           for (e, o), n in sorted(confusion.items())],
    }


@dataclass(frozen=True, slots=True)
class CalibrationAnnotationInput:
    """Immutable in-process handoff; no model completion or policy authority."""

    fixture_id: str
    source_sha256: str
    payload: str


def build_calibration_handoff(inputs: tuple[CalibrationAnnotationInput, ...]) -> dict:
    """Export only canonical calibration payloads, not execution authority.

    Revalidate each captured payload against the pinned corpus and existing
    serializer. This checks content identity, not the trustworthiness of an
    arbitrary producer; the consuming host must verify workflow provenance.
    """
    expected = tuple(item.spec for item in CORPUS if item.partition == "calibration")
    require(type(inputs) is tuple and len(inputs) == len(expected),
            "invalid calibration handoff inventory")
    records = []
    for entry, spec in zip(inputs, expected):
        require(type(entry) is CalibrationAnnotationInput
                and entry.fixture_id == spec.fixture_id
                and entry.source_sha256 == spec.sha256,
                "invalid calibration handoff identity")
        payload = entry.payload
        require(type(payload) is str and 0 < len(payload) <= _ANNOTATION_INPUT_BYTES,
                "invalid calibration handoff payload size")
        try:
            decoded = json.loads(payload)
        except (ValueError, RecursionError):
            raise RuntimeError("invalid calibration handoff JSON") from None
        require(type(decoded) is dict and set(decoded) == {"source_digest", "rows"},
                "invalid calibration handoff fields")
        # Exact canonical serialization rejects duplicate JSON keys, extra
        # whitespace, stale digests and noncanonical or invalid rows.
        require(prepare_calibration_annotation_input(spec.render(), decoded["rows"]) == payload,
                "invalid calibration handoff source binding")
        records.append({
            "fixture_id": entry.fixture_id,
            "source_sha256": entry.source_sha256,
            "payload_sha256": hashlib.sha256(payload.encode("ascii")).hexdigest(),
            "payload": payload,
        })
    return {"schema_version": 1, "scope": "synthetic_calibration_extraction_only",
            "inputs": records}


def measure_corpus(
    converter, record, entries=CORPUS, *,
    capture_calibration_inputs: Callable[[tuple[CalibrationAnnotationInput, ...]], None] | None = None,
):
    """Run every admitted fixture, preserving raw denominators and partition identity.

    Optional annotation inputs are captured only from the canonical calibration
    partition and handed off after all measurements succeed. No inference or
    persistence is performed here.
    """
    entries = tuple(entries)
    if capture_calibration_inputs is not None:
        require(entries == CORPUS, "annotation capture requires canonical corpus")
    validate_corpus(entries)
    captured = []
    partitions = {}
    for partition in ("calibration", "evaluation"):
        receipts = []
        for item in entries:
            if item.partition != partition:
                continue
            if capture_calibration_inputs is not None and partition == "calibration":
                def capture(raw, rows, spec=item.spec):
                    require(hashlib.sha256(raw).hexdigest() == spec.sha256,
                            "calibration extraction source identity mismatch")
                    captured.append(CalibrationAnnotationInput(
                        spec.fixture_id, spec.sha256,
                        prepare_calibration_annotation_input(raw, rows),
                    ))
                receipt = measure_layout(converter, record, item.spec,
                                         observe_stages=True, capture_extraction=capture)
            else:
                receipt = measure_layout(converter, record, item.spec,
                                         observe_stages=partition == "calibration")
            require(receipt["fixture_id"] == item.spec.fixture_id and
                    receipt["fixture_sha256"] == item.spec.sha256 and
                    receipt["status"] == "measured", "corpus receipt identity or status mismatch")
            receipts.append(receipt)
            record("corpus_fixture_measurement", partition=partition, receipt=receipt)
        partitions[partition] = {
            "fixtures": receipts,
            "fixture_count": len(receipts),
            "exact_fixtures": sum(r["fixture_semantics_exact"] for r in receipts),
            "aligned_correct": sum(r["aligned_content"]["correct_passages"] for r in receipts),
            "aligned_expected": sum(r["aligned_content"]["expected_passages"] for r in receipts),
            "strict_correct": sum(r["text_roles"]["correct"] for r in receipts),
            "strict_expected": sum(r["text_roles"]["expected"] for r in receipts),
            "exact_tables": sum(r["table_structure_exact"] for r in receipts),
            **summarize_structure(receipts),
        }
    if capture_calibration_inputs is not None:
        expected = tuple((item.spec.fixture_id, item.spec.sha256)
                         for item in CORPUS if item.partition == "calibration")
        require(tuple((item.fixture_id, item.source_sha256) for item in captured) == expected,
                "incomplete or duplicate calibration extraction capture")
        capture_calibration_inputs(tuple(captured))
    return {"scope": "authored_synthetic_partition_measurement", "status": "measured",
            "layout_classification_qualified": False, "partitions": partitions}
