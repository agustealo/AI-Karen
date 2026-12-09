"""Adversarial corpus controls; real inference remains in CPU qualification."""
import hashlib
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from semantic_corpus import CORPUS, validate_corpus, measure_corpus
from proof_semantic_layout import BASELINE, score_reading_order, source_oracle


class CorpusTest(unittest.TestCase):
    def test_actual_python_bytes_and_independent_source(self):
        validate_corpus()
        self.assertEqual(len(CORPUS), 6)
        self.assertEqual(sum(e.partition == "calibration" for e in CORPUS), 3)
        self.assertEqual(sum(e.partition == "evaluation" for e in CORPUS), 3)
        for item in CORPUS:
            with self.subTest(fixture=item.spec.fixture_id):
                self.assertEqual(hashlib.sha256(item.spec.render()).hexdigest(), item.spec.sha256)
                self.assertEqual(item.spec.render(), item.spec.render())

    def test_duplicate_identity_across_partitions(self):
        duplicate = replace(CORPUS[0], partition="evaluation")
        with self.assertRaisesRegex(RuntimeError, "duplicate corpus fixture identity"):
            validate_corpus((*CORPUS, duplicate))

    def test_duplicate_bytes_with_different_identity(self):
        duplicate = replace(CORPUS[0], partition="evaluation",
                            spec=replace(CORPUS[0].spec, fixture_id="new-id"))
        with self.assertRaisesRegex(RuntimeError, "duplicate corpus fixture bytes"):
            validate_corpus((*CORPUS, duplicate))

    def test_duplicate_source_with_different_bytes(self):
        original = CORPUS[0].spec
        raw = original.render() + b" "
        duplicate = replace(CORPUS[0], partition="evaluation",
                            spec=replace(original, fixture_id="new-id", render=lambda: raw,
                                         sha256=hashlib.sha256(raw).hexdigest()))
        with self.assertRaisesRegex(RuntimeError, "duplicate corpus source inventory"):
            validate_corpus((*CORPUS, duplicate))

    def test_invalid_partition_and_missing_partition(self):
        with self.assertRaisesRegex(RuntimeError, "unknown corpus partition"):
            validate_corpus((replace(CORPUS[0], partition="training"),))
        with self.assertRaisesRegex(RuntimeError, "missing corpus partition"):
            validate_corpus(CORPUS[:2])

    def test_baseline_exclusion(self):
        with self.assertRaisesRegex(RuntimeError, "duplicate corpus fixture identity"):
            validate_corpus((*CORPUS, replace(CORPUS[0], spec=BASELINE)))

    def test_tampered_fixture_prevents_all_inference(self):
        bad = replace(CORPUS[-1], spec=replace(CORPUS[-1].spec, sha256="0" * 64))
        converter = Mock()
        with patch("semantic_corpus.measure_layout") as measure:
            with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                measure_corpus(converter, Mock(), (*CORPUS[:-1], bad))
            measure.assert_not_called()
        converter.convert.assert_not_called()

    def test_partition_receipts_preserve_failed_semantics_and_denominators(self):
        def receipt(converter, record, spec):
            return {"fixture_id": spec.fixture_id, "fixture_sha256": spec.sha256,
                    "status": "measured", "fixture_semantics_exact": False,
                    "aligned_content": {"correct_passages": 2, "expected_passages": 4},
                    "text_roles": {"correct": 1, "expected": 4}, "table_structure_exact": False}
        with patch("semantic_corpus.measure_layout", side_effect=receipt) as measure:
            result = measure_corpus(Mock(), Mock())
            self.assertEqual(measure.call_count, 6)
        self.assertFalse(result["layout_classification_qualified"])
        for partition, group in result["partitions"].items():
            self.assertEqual(group["fixture_count"], 3)
            self.assertEqual(group["aligned_correct"], 6)
            self.assertEqual(group["aligned_expected"], 12)
            self.assertEqual(group["strict_correct"], 3)
            self.assertEqual(group["strict_expected"], 12)
            self.assertEqual(group["exact_fixtures"], 0)
            self.assertEqual(group["exact_tables"], 0)
            self.assertEqual([r["fixture_id"] for r in group["fixtures"]],
                             [e.spec.fixture_id for e in CORPUS if e.partition == partition])

    def test_mismatched_receipt_rejected(self):
        with patch("semantic_corpus.measure_layout", return_value={
            "fixture_id": "wrong", "fixture_sha256": "0" * 64, "status": "measured"
        }):
            with self.assertRaisesRegex(RuntimeError, "receipt identity or status mismatch"):
                measure_corpus(Mock(), Mock())


    def test_multicolumn_order_negative_controls(self):
        for item in CORPUS[-2:]:
            expected = item.spec.passages
            rows = [{"page": p, "text": t, "role": "wrong"} for p, t, _ in expected]
            with self.subTest(fixture=item.spec.fixture_id):
                self.assertTrue(score_reading_order(expected, rows)["exact_order"])
                reversed_columns = rows[:1] + rows[4:] + rows[1:4]
                interleaved = rows[:1] + [rows[i] for i in (1, 4, 2, 5, 3, 6)]
                for wrong in (reversed_columns, interleaved):
                    result = score_reading_order(expected, wrong)
                    self.assertTrue(result["tokens_conserved"])
                    self.assertFalse(result["exact_order"])
                    self.assertLess(result["pages"][0]["correct_unique_token_pairs"],
                                    result["pages"][0]["unique_token_pairs"])
                for wrong in (rows[:-1], rows + rows[-1:],
                              rows[:-1] + [dict(rows[-1], page=2)]):
                    result = score_reading_order(expected, wrong)
                    self.assertFalse(result["tokens_conserved"])
                    self.assertFalse(result["exact_order"])
                    self.assertIsNone(result["pages"][0]["correct_unique_token_pairs"])

    def test_multicolumn_source_geometry(self):
        import pypdfium2
        for item in CORPUS[-2:]:
            raw = item.spec.render()
            source_oracle(raw, item.spec)
            doc = pypdfium2.PdfDocument(raw)
            try:
                page = doc[0]
                try:
                    text = page.get_textpage()
                    try:
                        left = text.get_text_bounded(left=50, bottom=620, right=300, top=710)
                        right = text.get_text_bounded(left=320, bottom=620, right=590, top=710)
                        self.assertEqual(left.split(), " ".join(t for _, t, _ in item.spec.passages[1:4]).split())
                        self.assertEqual(right.split(), " ".join(t for _, t, _ in item.spec.passages[4:]).split())
                    finally:
                        text.close()
                finally:
                    page.close()
            finally:
                doc.close()


if __name__ == "__main__":
    unittest.main()
