"""spaCy cache compatibility contract.

A bind-mounted ``models/spacy`` cache can outlive the image that produced it, so
the analyzer must detect the mismatch and report it precisely instead of either
loading an incompatible pipeline or deleting user-owned model data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

spacy = pytest.importorskip("spacy")

from ai_karen_engine.core.intelligence.linguistic.spacy_analyzer import SpacyAnalyzer  # noqa: E402
from ai_karen_engine.core.intelligence.linguistic.spacy_config import SpacyConfig  # noqa: E402


def _write_cache(root: Path, requirement: str, version: str = "3.7.1") -> Path:
    model_dir = root / "en_core_web_sm"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "meta.json").write_text(
        json.dumps(
            {
                "name": "core_web_sm",
                "version": version,
                "spacy_version": requirement,
                "lang": "en",
            }
        ),
        encoding="utf-8",
    )
    return model_dir


def test_incompatible_cache_is_reported_with_exact_versions(tmp_path: Path, caplog) -> None:
    model_dir = _write_cache(tmp_path, ">=3.7.2,<3.8.0")
    before = sorted(path.name for path in model_dir.iterdir())

    analyzer = SpacyAnalyzer(
        SpacyConfig(local_model_root=str(tmp_path), model_name="en_core_web_sm")
    )

    report = analyzer.cache_compatibility
    assert report is not None, "an incompatible cache must produce diagnostics"
    assert report["cache_path"] == str(model_dir)
    assert report["required_by_cache"] == ">=3.7.2,<3.8.0"
    assert report["cached_pipeline_version"] == "3.7.1"
    assert report["installed_spacy"] == spacy.__version__
    assert report["action"] == "reinstall_local_cache_from_packaged_pipeline"

    messages = " ".join(record.getMessage() for record in caplog.records)
    assert "incompatible with installed runtime" in messages
    assert spacy.__version__ in messages

    # User-owned model data is never deleted by detection.
    assert sorted(path.name for path in model_dir.iterdir()) == before


def test_compatible_cache_is_not_flagged(tmp_path: Path) -> None:
    _write_cache(tmp_path, f">={spacy.__version__},<{spacy.__version__}.99")

    analyzer = SpacyAnalyzer(
        SpacyConfig(local_model_root=str(tmp_path), model_name="en_core_web_sm")
    )

    assert analyzer.cache_compatibility is None
