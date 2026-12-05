"""Qualification-only deterministic derivation for Heron label vocabulary.

Never edit original verified model assets or the SDK. Keep numeric class IDs
and every non-label setting intact. Scope: one reviewed Heron configuration.
Upstream defect: https://github.com/docling-project/docling/issues/3053
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SOURCE_SHA256 = "3528d9cd7f8fdc0989670d770cb995a2f4f678775820b819ea13a63f0ff3c246"
SOURCE_LABELS = (
    "Caption", "Footnote", "Formula", "List-item", "Page-footer", "Page-header",
    "Picture", "Section-header", "Table", "Text", "Title", "Document Index",
    "Code", "Checkbox-Selected", "Checkbox-Unselected", "Form", "Key-Value Region",
)


def normalize_config(config: dict) -> dict:
    """Accept only the reviewed 17-class bijection; preserve all other fields."""
    expected = {str(i): label for i, label in enumerate(SOURCE_LABELS)}
    if config.get("id2label") != expected:
        raise ValueError("unexpected Heron class vocabulary")
    if config.get("label2id") != {label: int(i) for i, label in expected.items()}:
        raise ValueError("unexpected Heron inverse class vocabulary")
    labels = {i: label.lower().replace("-", "_").replace(" ", "_")
              for i, label in expected.items()}
    if len(set(labels.values())) != len(expected):
        raise ValueError("ambiguous normalized class vocabulary")
    return {**config, "id2label": labels,
            "label2id": {label: int(i) for i, label in labels.items()}}


def derive_assets(source: Path, destination: Path, layout_folder: str) -> dict:
    """Create a private runtime view, symlinking verified read-only source bytes.

    The caller verifies the exact complete source inventory first. The sole
    derived file is config.json. Never copy large weights into writable storage.
    """
    source_config = source / layout_folder / "config.json"
    original = source_config.read_bytes()
    if hashlib.sha256(original).hexdigest() != SOURCE_SHA256:
        raise ValueError("unexpected original Heron config digest")
    config = json.loads(original)
    derived = normalize_config(config)
    raw = (json.dumps(derived, sort_keys=True, indent=2) + "\n").encode("utf-8")
    destination.mkdir()
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if path == source_config:
            target.write_bytes(raw)
            target.chmod(0o444)
        else:
            target.symlink_to(path)
    # The read-only source and model weights remain unchanged.
    if source_config.read_bytes() != original:
        raise RuntimeError("original Heron configuration changed")
    return {"source_config_sha256": SOURCE_SHA256,
            "derived_config_sha256": hashlib.sha256(raw).hexdigest(),
            "class_count": len(derived["id2label"]),
            "changed_class_spellings": sum(config["id2label"][i] != label
                                           for i, label in derived["id2label"].items()),
            "derived_fields": ["id2label", "label2id"]}
