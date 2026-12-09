"""Authored synthetic corpus, separate from the historical baseline.

No model-generated labels, tuning, or production qualification.
"""
from dataclasses import dataclass
import hashlib

from proof_native_pdf import pdf, stream, require
from proof_semantic_layout import BASELINE, FixtureSpec, TableSpec, source_oracle, measure_layout


def render_document(rows, cells):
    commands = [f"BT /{'F1' if role == 'text' else 'F2'} {size} Tf 60 {y} Td ({text}) Tj ET"
                for text, role, size, y in rows]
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


def entry(identity, partition, digest, rows, cells):
    return CorpusEntry(partition, FixtureSpec(
        fixture_id=identity,
        render=lambda: render_document(rows, cells),
        sha256=digest,
        source_pages=(tuple(row[0] for row in rows) + tuple(v for row in cells for v in row),),
        passages=tuple((1, text, role) for text, role, _, _ in rows),
        table=TableSpec(1, cells, frozenset((0, c) for c in range(len(cells[0])))),
        scope="authored_independent_semantic_measurement",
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


def measure_corpus(converter, record, entries=CORPUS):
    """Run every admitted fixture, preserving raw denominators and partition identity."""
    entries = tuple(entries)
    validate_corpus(entries)
    partitions = {}
    for partition in ("calibration", "evaluation"):
        receipts = []
        for item in entries:
            if item.partition != partition:
                continue
            receipt = measure_layout(converter, record, item.spec)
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
        }
    return {"scope": "authored_synthetic_partition_measurement", "status": "measured",
            "layout_classification_qualified": False, "partitions": partitions}
