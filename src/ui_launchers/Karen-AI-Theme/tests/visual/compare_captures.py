#!/usr/bin/env python3
"""KIS-UX-12I: reference/actual/difference report for the approved designs.

Compares implementation captures with renders of the immutable HTML references.
Pixel difference is reported, never hidden: the agreed 1% threshold is applied
by the acceptance ledger, not silently enforced by regenerating baselines.

Usage:
  python tests/visual/compare_captures.py \
    --reference-dir /tmp/kis-reference-captures \
    --actual-dir tests/visual/__screenshots__ \
    --out-dir /tmp/kis-diffs
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageChops

PAIRS = {
    "discovery": ("discovery-reference", "discovery-recent"),
    "investigation": ("investigation-reference", "search-results"),
}
WIDTHS = (390, 768, 1024, 1280, 1536)
TOLERANCE = 16  # per-channel value; anti-aliasing noise, not structural change


def load(path: Path) -> Image.Image:
    return Image.open(path).convert("RGB")


def compare(reference: Image.Image, actual: Image.Image, tolerance: int = TOLERANCE):
    width = min(reference.width, actual.width)
    height = min(reference.height, actual.height)
    ref = reference.crop((0, 0, width, height))
    act = actual.crop((0, 0, width, height))
    difference = ImageChops.difference(ref, act)
    channels = difference.split()
    strongest = channels[0]
    for channel in channels[1:]:
        strongest = ImageChops.lighter(strongest, channel)
    mask = strongest.point(lambda value: 255 if value > tolerance else 0)
    changed = sum(mask.histogram()[255:])
    total = width * height
    return {
        "width": width,
        "height": height,
        "changed_pixels": changed,
        "total_pixels": total,
        "ratio": round(changed / total, 6),
        "diff": Image.merge("RGB", (mask, mask, mask)),
        "cropped_reference": ref,
        "cropped_actual": act,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference-dir", required=True)
    parser.add_argument("--actual-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--threshold", type=float, default=0.01)
    args = parser.parse_args()

    reference_dir = Path(args.reference_dir)
    actual_dir = Path(args.actual_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    report = []
    for state, (reference_prefix, actual_state) in PAIRS.items():
        for width in WIDTHS:
            reference_path = reference_dir / f"{reference_prefix}-{width}.png"
            actual_path = actual_dir / f"{actual_state}-{width}.png"
            if not reference_path.is_file() or not actual_path.is_file():
                report.append({
                    "state": state, "width": width, "status": "MISSING",
                    "reference": str(reference_path), "actual": str(actual_path),
                })
                continue
            reference = load(reference_path)
            actual = load(actual_path)
            result = compare(reference, actual)
            stem = f"{state}-{width}"
            result["diff"].save(out_dir / f"{stem}-diff.png")
            side = Image.new("RGB", (result["width"] * 2 + 8, result["height"]), (15, 23, 42))
            side.paste(result["cropped_reference"], (0, 0))
            side.paste(result["cropped_actual"], (result["width"] + 8, 0))
            side.save(out_dir / f"{stem}-side-by-side.png")
            report.append({
                "state": state,
                "width": width,
                "status": "PASS" if result["ratio"] <= args.threshold else "FAIL",
                "reference": str(reference_path),
                "actual": str(actual_path),
                "diff": str(out_dir / f"{stem}-diff.png"),
                "side_by_side": str(out_dir / f"{stem}-side-by-side.png"),
                "changed_pixels": result["changed_pixels"],
                "total_pixels": result["total_pixels"],
                "ratio": result["ratio"],
                "reference_size": [reference.width, reference.height],
                "actual_size": [actual.width, actual.height],
            })

    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    for row in report:
        print(json.dumps(row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
