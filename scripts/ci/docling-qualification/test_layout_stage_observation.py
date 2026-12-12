"""Real SDK object contract tests; delegate behavior isolated from inference."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from docling.datamodel.base_models import Cluster, LayoutPrediction, Page
from docling.datamodel.pipeline_options import LayoutPostprocessorOptions
from docling.models.stages.layout.layout_postprocessing_model import LayoutPostprocessingModel
from docling_core.types.doc import BoundingBox, CoordOrigin, DocItemLabel, Size

from layout_stage_observation import ObservedLayoutPostprocessor, calibration_inventory, snapshot
from semantic_corpus import CORPUS


class LayoutBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.record = Mock()
        self.stage = ObservedLayoutPostprocessor(options=LayoutPostprocessorOptions(),
                                                record=self.record)
        self.digest = next(iter(calibration_inventory()))
        self.result = SimpleNamespace(input=SimpleNamespace(document_hash=self.digest, page_count=1))
        self.box = BoundingBox(l=10, t=20, r=100, b=40, coord_origin=CoordOrigin.TOPLEFT)
        self.cluster = Cluster(id=1, label=DocItemLabel.SECTION_HEADER, bbox=self.box, confidence=0.8)
        self.page = Page(page_no=1, size=Size(width=612, height=792))
        self.page.predictions.layout = LayoutPrediction(clusters=[self.cluster])

    def test_calibration_only_detached_pre_and_post(self):
        self.assertEqual(set(calibration_inventory()),
                         {e.spec.sha256 for e in CORPUS if e.partition == "calibration"})
        prediction = self.page.predictions.layout

        def delegate(result, pages):
            self.assertIs(result, self.result)
            self.assertIs(pages[0], self.page)
            self.cluster.label = DocItemLabel.TEXT
            return [prediction]

        with patch.object(LayoutPostprocessingModel, "postprocess_layout", side_effect=delegate) as call:
            output = self.stage.postprocess_layout(self.result, [self.page])
        call.assert_called_once()
        self.assertIs(output[0], prediction)
        self.assertEqual(self.record.call_count, 2)
        before, after = self.record.call_args_list
        self.assertEqual(before.args[0], "calibration_pre_postprocess_layout")
        self.assertEqual(after.args[0], "calibration_postprocess_layout")
        self.assertEqual(before.kwargs["observation"]["clusters"][0]["label"], "section_header")
        self.assertEqual(after.kwargs["observation"]["clusters"][0]["label"], "text")
        self.assertEqual(before.kwargs["fixture_sha256"], self.digest)
        self.assertFalse(before.kwargs["engine_raw_output_proven"])
        self.assertFalse(after.kwargs["layout_classification_qualified"])

    def test_noncalibration_never_observed(self):
        hashes = [e.spec.sha256 for e in CORPUS if e.partition == "evaluation"] + ["0" * 64]
        with patch.object(LayoutPostprocessingModel, "postprocess_layout", return_value=[]) as call:
            for digest in hashes:
                self.result.input.document_hash = digest
                self.assertEqual(self.stage.postprocess_layout(self.result, [self.page]), [])
        self.assertEqual(call.call_count, len(hashes))
        self.record.assert_not_called()

    def test_delegate_failure_and_invalid_page_identity(self):
        with patch.object(LayoutPostprocessingModel, "postprocess_layout",
                          side_effect=RuntimeError("delegate failed")) as call:
            with self.assertRaisesRegex(RuntimeError, "delegate failed"):
                self.stage.postprocess_layout(self.result, [self.page])
        call.assert_called_once()
        self.assertEqual(self.record.call_count, 1)
        self.record.reset_mock()
        self.result.input.page_count = 2
        with patch.object(LayoutPostprocessingModel, "postprocess_layout", return_value=[]) as call:
            self.assertEqual(self.stage.postprocess_layout(self.result, [self.page]), [])
        call.assert_called_once()
        self.assertEqual(self.record.call_args.args[0], "calibration_layout_boundary_unavailable")

    def test_top_level_projection_missing_prediction_and_limits(self):
        picture = Cluster(id=2, label=DocItemLabel.PICTURE, bbox=self.box, children=[self.cluster])
        table = Cluster(id=3, label=DocItemLabel.TABLE, bbox=self.box, children=[self.cluster])
        prediction = LayoutPrediction(clusters=[picture, table])
        receipt = snapshot(self.page, prediction)
        self.assertEqual(receipt["status"], "observed")
        self.assertEqual(receipt["projection"], "top_level_only")
        self.assertEqual([row["cluster_id"] for row in receipt["clusters"]], [2, 3])
        self.assertEqual([row["direct_child_count"] for row in receipt["clusters"]], [1, 1])
        self.assertEqual(snapshot(self.page, None)["status"], "unavailable")
        picture.children = [self.cluster] * 257
        self.assertEqual(snapshot(self.page, prediction)["status"], "unavailable")
        picture.children = []
        prediction.clusters = [picture] * 257
        self.assertEqual(snapshot(self.page, prediction)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
