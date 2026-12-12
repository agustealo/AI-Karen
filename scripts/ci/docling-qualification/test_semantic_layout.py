"""Adversarial controls for the semantic measurement oracle."""
import unittest
from copy import deepcopy
from proof_semantic_layout import source_annotation_digest, validate_semantic_annotations
from dataclasses import replace
from unittest.mock import Mock
from types import SimpleNamespace
from docling.datamodel.base_models import ConversionStatus

from proof_semantic_layout import (BASELINE, CELLS, TableSpec, fixture, source_oracle,
                                   measure_layout, score_aligned_content, score_text,
                                   score_headers, score_tables, observe_retained_layout)


def observed(page, text, role="text"):
    return {"page": page, "text": text, "role": role}


class SemanticScoringTest(unittest.TestCase):
    def setUp(self):
        self.expected = [(1, "Sample heading", "section_header"),
                         (1, "First sentence.", "text"),
                         (1, "Second sentence.", "text"),
                         (2, "Final passage.", "text")]

    def test_source_bound_annotation_overlay(self):
        sha = "a" * 64
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Section A", "role": "text", "level": None},
                {"ref": "#/texts/1", "page": 1, "text": "Subsection B", "role": "text", "level": None},
                {"ref": "#/texts/2", "page": 1, "text": "Body text.", "role": "text", "level": None}]
        original = deepcopy(rows)
        proposal = {"source_digest": source_annotation_digest(sha, rows),
                    "annotations": [{"ref": "#/texts/0", "role": "section_header", "level": 1},
                                    {"ref": "#/texts/1", "role": "section_header", "level": 2}]}
        overlay = validate_semantic_annotations(sha, rows, proposal)
        self.assertEqual(rows, original)
        self.assertEqual([row["level"] for row in overlay], [1, 2, None])
        self.assertEqual([row["role"] for row in overlay], ["section_header", "section_header", "text"])
        self.assertEqual([{k: v for k, v in row.items() if k not in {"role", "level"}} for row in overlay],
                         [{k: v for k, v in row.items() if k not in {"role", "level"}} for row in original])
        self.assertEqual(validate_semantic_annotations(sha, rows, dict(proposal, annotations=[])), rows)
        overlay[0]["text"] = "mutated overlay"
        self.assertEqual(rows, original)
        for changed_sha, changed_rows in (("b" * 64, rows), (sha, list(reversed(rows))),
                                          (sha, [dict(rows[0], text="Changed"), *rows[1:]]),
                                          (sha, [dict(rows[0], page=2), *rows[1:]])):
            with self.subTest(changed_sha=changed_sha, changed_rows=changed_rows):
                with self.assertRaisesRegex(RuntimeError, "stale annotation source"):
                    validate_semantic_annotations(changed_sha, changed_rows, proposal)

    def test_title_boundary_changes_validate_heading_ancestry(self):
        sha = "a" * 64
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Treatment", "role": "section_header", "level": 1},
                {"ref": "#/texts/1", "page": 1, "text": "Introduction", "role": "text", "level": None},
                {"ref": "#/texts/2", "page": 1, "text": "Screening", "role": "section_header", "level": 2}]
        digest = source_annotation_digest(sha, rows)
        title = {"ref": "#/texts/1", "role": "title", "level": None}
        noop = {"ref": "#/texts/0", "role": "section_header", "level": 1}
        for annotations in ([title], [title, noop]):
            with self.subTest(annotations=annotations), self.assertRaisesRegex(RuntimeError, "unsupported annotation hierarchy"):
                validate_semantic_annotations(sha, rows, {"source_digest": digest, "annotations": annotations})
        root = {"ref": "#/texts/2", "role": "section_header", "level": 1}
        valid = validate_semantic_annotations(sha, rows, {"source_digest": digest, "annotations": [title, root]})
        self.assertEqual([row["role"] for row in valid], ["section_header", "title", "section_header"])
        self.assertEqual(valid[-1]["level"], 1)
        # Removing a title boundary must also validate the resulting sequence.
        bad = [dict(rows[1], role="title"), dict(rows[2], level=3)]
        bad_digest = source_annotation_digest(sha, bad)
        self.assertEqual(validate_semantic_annotations(sha, bad, {"source_digest": bad_digest, "annotations": []}), bad)
        with self.assertRaisesRegex(RuntimeError, "unsupported annotation hierarchy"):
            validate_semantic_annotations(sha, bad, {"source_digest": bad_digest,
                "annotations": [{"ref": "#/texts/1", "role": "text", "level": None}]})

    def test_source_bound_annotations_reject_invalid_proposals(self):
        sha = "a" * 64
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Section A", "role": "text", "level": None},
                {"ref": "#/texts/1", "page": 1, "text": "Table", "role": "table", "level": None}]
        digest = source_annotation_digest(sha, rows)
        good = {"ref": "#/texts/0", "role": "section_header", "level": 1}
        cases = [
            ([dict(good, text="invented")], "invalid annotation fields"),
            ([dict(good, page=2)], "invalid annotation fields"),
            ([dict(good, ref="#/texts/9")], "unknown or duplicate"),
            ([good, good], "unknown or duplicate"),
            ([dict(good, ref="#/texts/1")], "source role ineligible"),
            ([dict(good, role="table", level=None)], "annotation role ineligible"),
            ([dict(good, role="text")], "invalid annotation heading level"),
            ([dict(good, level=2)], "unsupported annotation hierarchy"),
        ]
        cases.extend(([dict(good, level=value)], "invalid annotation heading level")
                     for value in (True, 1.0, 0, -1, 7, None, "1"))
        for annotations, reason in cases:
            with self.subTest(annotations=annotations), self.assertRaisesRegex(RuntimeError, reason):
                validate_semantic_annotations(sha, rows, {"source_digest": digest, "annotations": annotations})
        with self.assertRaisesRegex(RuntimeError, "invalid or duplicate"):
            source_annotation_digest(sha, [rows[0], rows[0]])

    def test_retained_layout_observation_preserves_scope_and_geometry(self):
        from docling_core.types.doc import DocItemLabel, BoundingBox, CoordOrigin
        from docling.datamodel.base_models import Cluster, LayoutPrediction, Page
        from docling_core.types.doc import Size

        box = BoundingBox(l=10, t=20, r=100, b=40, coord_origin=CoordOrigin.TOPLEFT)
        child = Cluster(id=2, label=DocItemLabel.TEXT, bbox=box, confidence=0.7)
        parent = Cluster(id=1, label=DocItemLabel.SECTION_HEADER, bbox=box,
                         confidence=0.8, children=[child])
        page = Page(page_no=1, size=Size(width=612, height=792))
        page.predictions.layout = LayoutPrediction(clusters=[parent])
        item = SimpleNamespace(self_ref="#/texts/0", label=DocItemLabel.TEXT,
                               prov=[SimpleNamespace(page_no=1, bbox=box)])
        result = SimpleNamespace(pages=[page], document=SimpleNamespace(
            iterate_items=lambda **kwargs: iter([(item, 0)])))
        before = page.model_dump(mode="json")
        evidence = observe_retained_layout(result, 1)
        self.assertEqual(evidence["retained_layout"]["status"], "observed")
        self.assertEqual(evidence["raw_detector"]["status"], "unavailable")
        self.assertEqual(evidence["actual_model_input"]["status"], "unavailable")
        self.assertFalse(evidence["causal_attribution_proven"])
        self.assertFalse(evidence["layout_classification_qualified"])
        clusters = evidence["retained_layout"]["pages"][0]["clusters"]
        self.assertEqual([row["path"] for row in clusters], [[0], [0, 0]])
        self.assertEqual([row["label"] for row in clusters], ["section_header", "text"])
        self.assertEqual(clusters[0]["bbox"]["coord_origin"], "TOPLEFT")
        self.assertEqual(evidence["final_items"]["items"][0]["label"], "text")
        self.assertEqual(page.model_dump(mode="json"), before)

    def test_retained_layout_shared_children_are_not_cycles(self):
        from docling_core.types.doc import DocItemLabel, BoundingBox, CoordOrigin, Size
        from docling.datamodel.base_models import Cluster, LayoutPrediction, Page

        box = BoundingBox(l=10, t=20, r=100, b=40, coord_origin=CoordOrigin.TOPLEFT)
        child = Cluster(id=2, label=DocItemLabel.TEXT, bbox=box, confidence=0.7)
        picture = Cluster(id=1, label=DocItemLabel.PICTURE, bbox=box, children=[child])
        table = Cluster(id=3, label=DocItemLabel.TABLE, bbox=box, children=[child])
        page = Page(page_no=1, size=Size(width=612, height=792))
        page.predictions.layout = LayoutPrediction(clusters=[picture, table])
        self.assertIs(picture.children[0], table.children[0])
        result = SimpleNamespace(pages=[page], document=SimpleNamespace(
            iterate_items=lambda **kwargs: iter([])))
        evidence = observe_retained_layout(result, 1)
        self.assertEqual(evidence["retained_layout"]["status"], "observed")
        projected = evidence["retained_layout"]["pages"][0]
        self.assertEqual(projected["shared_cluster_occurrences"], 1)
        self.assertEqual([row["path"] for row in projected["clusters"]],
                         [[0], [0, 0], [1], [1, 0]])
        self.assertEqual([row["cluster_id"] for row in projected["clusters"]], [1, 2, 3, 2])
        self.assertFalse(evidence["causal_attribution_proven"])
        picture.children = [child] * 256
        self.assertEqual(observe_retained_layout(result, 1)["retained_layout"]["status"],
                         "unavailable")

    def test_retained_layout_missing_or_invalid_observations_are_not_credit(self):
        empty_document = SimpleNamespace(iterate_items=lambda **kwargs: iter([]))
        result = SimpleNamespace(pages=[], document=empty_document)
        evidence = observe_retained_layout(result, 1)
        self.assertEqual(evidence["retained_layout"]["status"], "unavailable")
        self.assertEqual(evidence["retained_layout"]["pages"], [])
        size = SimpleNamespace(width=612, height=792)
        page = SimpleNamespace(page_no=1, size=size, predictions=SimpleNamespace(layout=None))
        result.pages = [page]
        evidence = observe_retained_layout(result, 1)
        self.assertEqual(evidence["retained_layout"]["status"], "partial_or_unavailable")
        self.assertEqual(evidence["retained_layout"]["pages"][0]["status"], "unavailable")
        for invalid in (True, float("nan"), -1):
            page.size = SimpleNamespace(width=invalid, height=792)
            self.assertEqual(observe_retained_layout(result, 1)["retained_layout"]["status"],
                             "unavailable")
        page.size = size
        cyclic = SimpleNamespace(id=1, label=SimpleNamespace(value="text"), confidence=0.8,
                                 bbox=SimpleNamespace(l=0, t=0, r=1, b=1,
                                                      coord_origin=SimpleNamespace(value="TOPLEFT")),
                                 cells=[], children=[])
        cyclic.children.append(cyclic)
        page.predictions.layout = SimpleNamespace(clusters=[cyclic])
        self.assertEqual(observe_retained_layout(result, 1)["retained_layout"]["status"],
                         "unavailable")
        self.assertFalse(observe_retained_layout(result, 1)["layout_classification_qualified"])

    def test_same_role_merge_preserves_content_but_not_item_boundaries(self):
        rows = [observed(1, "Sample heading", "section_header"),
                observed(1, "First sentence. Second sentence."),
                observed(2, "Final passage.")]
        strict = score_text(self.expected, rows)
        aligned = score_aligned_content(self.expected, rows)
        self.assertEqual(strict["correct"], 2)
        self.assertFalse(strict["exact_order"])
        self.assertEqual(aligned["correct_passages"], 4)
        self.assertTrue(aligned["exact_page_token_order"])

    def test_split_passage_preserves_roles(self):
        rows = [observed(1, "Sample", "section_header"),
                observed(1, "heading", "section_header"),
                observed(1, "First sentence."),
                observed(1, "Second sentence."),
                observed(2, "Final passage.")]
        self.assertEqual(score_aligned_content(self.expected, rows)["correct_passages"], 4)

    def test_cross_role_merge_does_not_correct_prediction(self):
        rows = [observed(1, "Sample heading First sentence."),
                observed(1, "Second sentence."), observed(2, "Final passage.")]
        result = score_aligned_content(self.expected, rows)
        self.assertTrue(result["exact_page_token_order"])
        self.assertEqual(result["correct_passages"], 3)
        self.assertFalse(result["matches"][0]["correct"])

    def test_loss_duplicate_wrong_page_and_reorder_are_not_conserved(self):
        base = [observed(p, text, role) for p, text, role in self.expected]
        for rows in (base[1:], base + [base[1]], base[:-1] + [observed(1, "Final passage.")],
                     [base[0], base[2], base[1], base[3]], [base[3], *base[:3]]):
            with self.subTest(rows=rows):
                result = score_aligned_content(self.expected, rows)
                self.assertFalse(result["exact_page_token_order"])
        result = score_aligned_content(self.expected, base[1:])
        self.assertEqual(result["correct_passages"], 1)
        self.assertEqual(result["missing_page_tokens"], 2)

    def test_strict_order_keeps_nonadjacent_repeated_items(self):
        expected = [(1, "A", "text"), (1, "B", "text"), (1, "A", "text")]
        self.assertTrue(score_text(expected, [observed(1, "A"), observed(1, "B"),
                                             observed(1, "A")])["exact_order"])
        self.assertFalse(score_text(expected, [observed(1, "A"), observed(1, "A"),
                                              observed(1, "B")])["exact_order"])

    def test_header_confusion_counts(self):
        self.assertEqual(score_headers({(0, 0), (1, 0)}),
                         {"expected": 2, "true_positive": 1,
                          "false_positive": 1, "false_negative": 1})

    def table(self, page=2, wrong_cell=False):
        cells = [SimpleNamespace(start_row_offset_idx=r, start_col_offset_idx=c,
                                 end_row_offset_idx=r+1, end_col_offset_idx=c+1,
                                 text="wrong" if wrong_cell and (r, c) == (0, 0) else value,
                                 column_header=(r, c) in {(0, 0), (1, 0)}, row_header=False)
                 for r, row in enumerate(CELLS) for c, value in enumerate(row)]
        return SimpleNamespace(prov=[SimpleNamespace(page_no=page)],
                               data=SimpleNamespace(num_rows=3, num_cols=2, table_cells=cells))

    def test_header_scoring_requires_exact_correspondence(self):
        cases = [([], 0), ([self.table(), self.table()], 4),
                 ([self.table(page=1)], 2), ([self.table(wrong_cell=True)], 2)]
        for tables, flags in cases:
            with self.subTest(tables=tables):
                scores = score_tables(tables)
                self.assertFalse(scores["table_structure_exact"])
                header = scores["column_headers"]
                self.assertEqual(header["status"], "unavailable")
                self.assertEqual(header["reason"], "exact_table_correspondence_not_established")
                self.assertEqual(header["observed_flagged_cells"], flags)
                for key in ("true_positive", "false_positive", "false_negative"):
                    self.assertIsNone(header[key])

    def test_corresponding_table_reports_actual_header_confusion(self):
        scores = score_tables([self.table()])
        self.assertTrue(scores["table_structure_exact"])
        header = scores["column_headers"]
        self.assertEqual(header["status"], "scored")
        self.assertIsNone(header["reason"])
        self.assertEqual(header["observed_flagged_cells"], 2)
        self.assertEqual((header["true_positive"], header["false_positive"],
                          header["false_negative"]), (1, 1, 1))


    def test_historical_fixture_identity_and_source(self):
        raw = fixture()
        source_oracle(raw)
        self.assertEqual(len(BASELINE.passages), 10)
        self.assertEqual(len(BASELINE.source_pages), 3)
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            source_oracle(raw + b" ")
        with self.assertRaisesRegex(RuntimeError, "source oracle mismatch"):
            source_oracle(raw, replace(BASELINE, source_pages=(("wrong",), *BASELINE.source_pages[1:])))

    def test_alternate_table_coordinates_dimensions_and_headers(self):
        spec = TableSpec(1, (("A", "B", "C"), ("D", "E", "F")), frozenset({(0, 2)}))
        cells = [SimpleNamespace(start_row_offset_idx=r, start_col_offset_idx=c,
                                 end_row_offset_idx=r+1, end_col_offset_idx=c+1,
                                 text=value, column_header=(r, c) == (0, 2), row_header=False)
                 for r, row in enumerate(spec.cells) for c, value in enumerate(row)]
        table = SimpleNamespace(prov=[SimpleNamespace(page_no=1)],
                                data=SimpleNamespace(num_rows=2, num_cols=3, table_cells=cells))
        scores = score_tables([table], spec)
        self.assertTrue(scores["table_structure_exact"])
        self.assertEqual(scores["column_headers"]["true_positive"], 1)
        self.assertFalse(score_tables([table])["table_structure_exact"])
        table.prov[0].page_no = 2
        self.assertFalse(score_tables([table], spec)["table_structure_exact"])

    def test_invalid_fixture_specifications_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "ragged"):
            TableSpec(1, (("A",), ("B", "C")), frozenset())
        with self.assertRaisesRegex(RuntimeError, "header coordinate"):
            TableSpec(1, (("A",),), frozenset({(0, 1)}))
        with self.assertRaisesRegex(RuntimeError, "table page"):
            replace(BASELINE, table=replace(BASELINE.table, page=4))
        with self.assertRaisesRegex(RuntimeError, "expected passage"):
            replace(BASELINE, passages=((4, "Wrong page", "text"),))

    def test_verified_extraction_capture_is_detached_and_source_bound(self):
        raw = BASELINE.render()
        rows = [{"page": 1, "text": "Observed only", "role": "text",
                 "ref": "#/texts/0", "level": None}]
        item = SimpleNamespace(text=rows[0]["text"], self_ref=rows[0]["ref"],
                               label=SimpleNamespace(value="text"), level=None,
                               prov=[SimpleNamespace(page_no=1)])
        for failure, reason in (
            (None, None),
            ("incomplete", "conversion incomplete"),
            ("digest", "extraction source identity mismatch"),
            ("pages", "extraction source identity mismatch"),
            ("mutated", "source mutated"),
        ):
            with self.subTest(failure=failure):
                doc = SimpleNamespace(
                    pages={n: object() for n in range(1, len(BASELINE.source_pages) + 1)},
                    tables=[], iterate_items=lambda **kwargs: [(item, 0)],
                )
                result = SimpleNamespace(
                    document=doc,
                    status=object() if failure == "incomplete" else ConversionStatus.SUCCESS,
                    input=SimpleNamespace(
                        document_hash="0" * 64 if failure == "digest" else BASELINE.sha256,
                        page_count=0 if failure == "pages" else len(BASELINE.source_pages),
                    ),
                )

                def convert(path, **kwargs):
                    if failure == "mutated":
                        path.write_bytes(raw + b" ")
                    return result

                converter, record = Mock(), Mock()
                converter.convert.side_effect = convert
                captures = []

                def capture(source, observed_rows):
                    captures.append((source, deepcopy(observed_rows)))
                    observed_rows[0]["text"] = "changed by capture callback"

                if reason:
                    with self.assertRaisesRegex(RuntimeError, reason):
                        measure_layout(converter, record, capture_extraction=capture)
                    self.assertEqual(captures, [])
                else:
                    receipt = measure_layout(converter, record, capture_extraction=capture)
                    self.assertTrue(receipt["conversion_complete"])
                    self.assertEqual(captures, [(raw, rows)])
                    self.assertEqual(record.call_args.kwargs["observed"], rows)
                    self.assertEqual(item.text, rows[0]["text"])

    def test_digest_failure_prevents_conversion(self):
        converter = Mock()
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            measure_layout(converter, Mock(), replace(BASELINE, sha256="0" * 64))
        converter.convert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
