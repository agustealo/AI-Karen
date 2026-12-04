"""Inventory tracked text references; not a proof of dynamic-call or transitive absence."""
from __future__ import annotations

import json
import subprocess

PATTERNS = {
    "mupdf": r"(^|[^[:alnum:]_])(pymupdf|pymupdfb|fitz|mupdf)([^[:alnum:]_]|$)",
    "other_pdf": r"(^|[^[:alnum:]_])(pypdf2|pypdf|pypdfium2|docling-parse|chunkr[_-]ai)([^[:alnum:]_]|$)",
    "document_tool": r"DocumentsTool|documents_tool",
}


def main() -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    results = {}
    for name, pattern in PATTERNS.items():
        proc = subprocess.run(
            ["git", "grep", "-I", "-i", "-n", "-E", "-z", "-e", pattern, "--", "."],
            capture_output=True, check=False,
        )
        if proc.returncode not in (0, 1):
            raise RuntimeError(f"git grep failed for {name}: {proc.returncode}")
        # git grep -z emits path NUL line number NUL match newline. Emit locations only.
        records = []
        for line in proc.stdout.splitlines():
            fields = line.split(b"\0", 2)
            if len(fields) != 3 or not fields[1].isdigit():
                raise RuntimeError("unexpected git grep record")
            records.append({"path": fields[0].decode("utf-8", "surrogateescape"),
                            "line": int(fields[1])})
        results[name] = records
    if not any(x["path"] == "scripts/ci/docling-qualification/proof_native_pdf.py"
               for x in results["mupdf"]):
        raise RuntimeError("known MuPDF qualification reference missing")
    # Production and other executable/config references must be independently reviewed.
    # Preserve historical documentation and the exact known non-executing lab dataset.
    allowed = {
        "labs/memory/neuro_recall/data/deepresearcher.jsonl",
        "scripts/ci/docling-qualification/audit_pdf_references.py",
        "scripts/ci/docling-qualification/proof_native_pdf.py",
        ".github/workflows/production-first-boot-smoke.yml",
        "scripts/ci/docling-qualification/verify_mupdf_absence.py",
    }
    unexpected = [x for x in results["mupdf"]
                  if not x["path"].startswith("docs/") and x["path"] not in allowed]
    if unexpected:
        raise RuntimeError(f"unreviewed MuPDF reference locations: {unexpected}")
    if not any(x["path"].endswith("/tools/documents/documents_tool.py")
               for x in results["other_pdf"]):
        raise RuntimeError("known PyPDF2 reference missing; audit needs reconciliation")
    print(json.dumps({"revision": revision, "scope": "tracked_text_reference_inventory",
                      "matches": results}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
