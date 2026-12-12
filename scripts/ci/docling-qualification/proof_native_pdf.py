"""Real, offline native digital PDF fixture proof; not OCR/layout qualification."""
from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
import time
from importlib.metadata import distributions, version
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from docling.document_converter import DocumentConverter


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def stream(data: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Length " + str(len(data)).encode() + b" " + extra + b" >>\nstream\n" + data + b"\nendstream"


def pdf(objects: list[bytes]) -> bytes:
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def text_fixture() -> bytes:
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream(b"BT /F1 18 Tf 72 700 Td (KKNOW PDF ALPHA 17) Tj ET"),
        stream(b"BT /F1 18 Tf 72 650 Td (KKNOW PDF OMEGA 29) Tj ET"),
    ])


def image_fixture() -> bytes:
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /XObject << /Im0 5 0 R >> >> /Contents 4 0 R >>",
        stream(b"q 144 0 0 144 72 600 cm /Im0 Do Q"),
        stream(bytes([0, 255, 255, 0]), b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8"),
    ])


def reject_limit(converter: DocumentConverter, path: Path, label: str, **limits: int) -> None:
    from docling.exceptions import ConversionError

    try:
        converter.convert(path, **limits)
    except ConversionError as exc:
        require(label in str(exc), f"unexpected rejection for {label}")
    else:
        raise RuntimeError(f"{label} not enforced")


def main() -> None:
    # The PDF byte renderer is also used by the host-only archive verifier.
    # Import the SDK only for actual conversion, never for fixture identity.
    from docling.datamodel.base_models import ConversionStatus, InputFormat
    from docling.datamodel.pipeline_options import NativePdfPipelineOptions
    from docling.document_converter import DocumentConverter, NativePdfFormatOption

    start = time.monotonic()
    require(version("docling-slim") == "2.152.0", "unexpected candidate release")
    names = {re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower() for d in distributions()}
    require(not names.intersection({"pymupdf", "pymupdfb", "fitz", "mupdf"}), "MuPDF package in isolated candidate")
    require(find_spec("fitz") is None and find_spec("pymupdf") is None, "MuPDF module in candidate")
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
    raw = text_fixture()
    image_raw = image_fixture()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "text.pdf"
        path.write_bytes(raw)
        result = converter.convert(path, max_num_pages=2, max_file_size=len(raw))
        require(result.status == ConversionStatus.SUCCESS, "native conversion did not fully succeed")
        doc = result.document
        require(set(doc.pages) == {1, 2}, "page identities missing")
        expected = {1: "KKNOW PDF ALPHA 17", 2: "KKNOW PDF OMEGA 29"}
        observed: dict[int, list[str]] = {1: [], 2: []}
        for item in doc.texts:
            require(len(item.prov) == 1, "text locator missing or ambiguous")
            loc = item.prov[0]
            require(loc.page_no in expected, "unknown page locator")
            box = loc.bbox
            require(all(math.isfinite(x) for x in (box.l, box.t, box.r, box.b)), "nonfinite bbox")
            require(0 <= min(box.l, box.r) < max(box.l, box.r) <= 612, "invalid x bounds")
            require(0 <= min(box.t, box.b) < max(box.t, box.b) <= 792, "invalid y bounds")
            require(tuple(loc.charspan) == (0, len(item.text)), "invalid character span")
            observed[loc.page_no].append(item.text)
        for page, value in expected.items():
            require(" ".join(observed[page]) == value, "incorrect page text")
        require(not doc.tables, "native mode must not infer tables")
        reject_limit(converter, path, "max_num_pages", max_num_pages=1)
        reject_limit(converter, path, "max_file_size", max_file_size=len(raw)-1)
        image_path = Path(directory) / "image.pdf"
        image_path.write_bytes(image_raw)
        image_result = converter.convert(image_path, max_num_pages=1, max_file_size=len(image_raw))
        require(image_result.status == ConversionStatus.SUCCESS, "image-only native parse failed")
        require(set(image_result.document.pages) == {1}, "image-only page missing")
        require(not any(item.text.strip() for item in image_result.document.texts),
                "native mode unexpectedly emitted image-only text")
        require(bool(image_result.document.pictures), "embedded picture missing")
        print(json.dumps({
            "scope": "trusted_native_pdf_only",
            "status": "passed",
            "docling_slim": version("docling-slim"),
            "docling_parse": version("docling-parse"),
            "pypdfium2": version("pypdfium2"),
            "text_fixture_sha256": hashlib.sha256(raw).hexdigest(),
            "image_fixture_sha256": hashlib.sha256(image_raw).hexdigest(),
            "pages": len(doc.pages),
            "located_text_items": len(doc.texts),
            "page_and_byte_limits_rejected": True,
            "image_only_has_no_native_text": True,
            "mupdf_python_packages_absent": True,
            "elapsed_seconds": round(time.monotonic() - start, 3),
        }, sort_keys=True))


if __name__ == "__main__":
    main()
