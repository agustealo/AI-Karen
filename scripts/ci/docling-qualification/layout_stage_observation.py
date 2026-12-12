"""Bounded calibration-only observation of the pinned SDK layout boundary.

Not a detector, postprocessor, scorer or production pipeline. The upstream
postprocessor remains the sole implementation of layout decisions.
"""
from __future__ import annotations

from collections.abc import Sequence, Callable
from types import MappingProxyType

from docling.datamodel.base_models import Page, LayoutPrediction
from docling.datamodel.document import ConversionResult
from docling.models.stages.layout.layout_postprocessing_model import LayoutPostprocessingModel
from docling_core.types.doc import DocItemLabel

from proof_native_pdf import require
from proof_semantic_layout import _layout_number, _layout_box
from semantic_corpus import CORPUS


def calibration_inventory():
    """Reuse immutable fixture identities, never accept arbitrary document paths."""
    return MappingProxyType({
        item.spec.sha256: (item.spec.fixture_id, len(item.spec.source_pages))
        for item in CORPUS if item.partition == "calibration"
    })


def snapshot(page, prediction):
    """Project top-level clusters at the stage boundary, not the retained graph.

    Upstream 2.152.0 creates flat mapped detector clusters at layout entry.
    Postprocessing can attach children; report their count, not recursive
    geometry. The existing retained-layout observer owns that graph.
    """
    try:
        require(type(page.page_no) is int and 1 <= page.page_no <= 8,
                "invalid observation page")
        require(prediction is not None and len(prediction.clusters) <= 256,
                "missing or excessive prediction")
        size = page.size
        width = _layout_number(size.width, positive=True)
        height = _layout_number(size.height, positive=True)
        rows = []
        labels = {label.value for label in DocItemLabel}
        for ordinal, cluster in enumerate(prediction.clusters):
            require(type(cluster.id) is int and 0 <= cluster.id <= 1_000_000,
                    "invalid observation cluster ID")
            label = cluster.label.value
            confidence = _layout_number(cluster.confidence)
            require(label in labels and 0 <= confidence <= 1,
                    "invalid observation label or confidence")
            require(len(cluster.children) <= 256 and len(cluster.cells) <= 4096,
                    "observation child or cell limit")
            rows.append({"ordinal": ordinal, "cluster_id": cluster.id, "label": label,
                         "confidence": confidence, "bbox": _layout_box(cluster.bbox),
                         "cell_count": len(cluster.cells), "direct_child_count": len(cluster.children)})
        return {"status": "observed", "page": page.page_no, "width": width,
                "height": height, "projection": "top_level_only", "clusters": rows}
    except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
        return {"status": "unavailable", "reason": "invalid_or_unavailable_sdk_observation",
                "clusters": []}


class ObservedLayoutPostprocessor(LayoutPostprocessingModel):
    """Delegate exactly once; record snapshots before and after the existing stage."""

    def __init__(self, *, options, record: Callable):
        super().__init__(options=options)
        self._record = record
        self._calibration = calibration_inventory()

    def postprocess_layout(self, conv_res: ConversionResult,
                           pages: Sequence[Page]) -> Sequence[LayoutPrediction]:
        digest = conv_res.input.document_hash
        fixture = self._calibration.get(digest)
        if fixture is None:
            return super().postprocess_layout(conv_res, pages)
        fixture_id, expected_pages = fixture
        # Pinned SDK's document_hash is SHA-256 of source bytes. Restrict to
        # authored calibration inventory and valid source page identities.
        numbers = [page.page_no for page in pages]
        valid = (type(conv_res.input.page_count) is int
                 and conv_res.input.page_count == expected_pages
                 and 0 < len(numbers) <= expected_pages
                 and all(type(n) is int and 1 <= n <= expected_pages for n in numbers)
                 and len(set(numbers)) == len(numbers))
        context = {"fixture_id": fixture_id, "fixture_sha256": digest,
                   "expected_pages": expected_pages,
                   "scope": "synthetic_calibration_layout_boundary",
                   "engine_raw_output_proven": False,
                   "actual_model_input_proven": False,
                   "causal_attribution_proven": False,
                   "layout_classification_qualified": False}
        if not valid:
            self._record("calibration_layout_boundary_unavailable", **context,
                         reason="invalid_page_identity")
            return super().postprocess_layout(conv_res, pages)
        for page in pages:
            self._record("calibration_pre_postprocess_layout", **context,
                         page=page.page_no, observation=snapshot(page, page.predictions.layout))
        # The SDK may mutate raw cluster instances in place. The preceding
        # projection contains only detached primitives, not live SDK objects.
        predictions = super().postprocess_layout(conv_res, pages)
        if len(predictions) != len(pages):
            self._record("calibration_layout_boundary_unavailable", **context,
                         reason="prediction_page_count_mismatch")
            return predictions
        for page, prediction in zip(pages, predictions):
            self._record("calibration_postprocess_layout", **context,
                         page=page.page_no, observation=snapshot(page, prediction))
        return predictions
