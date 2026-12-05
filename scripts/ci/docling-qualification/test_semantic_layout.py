"""Adversarial controls for the semantic measurement oracle."""
import unittest
from types import SimpleNamespace

from proof_semantic_layout import score_aligned_content, score_text, score_headers, score_tables, CELLS


def observed(page, text, role="text"):
    return {"page": page, "text": text, "role": role}


class SemanticScoringTest(unittest.TestCase):
    def setUp(self):
        self.expected = [(1, "Sample heading", "section_header"),
                         (1, "First sentence.", "text"),
                         (1, "Second sentence.", "text"),
                         (2, "Final passage.", "text")]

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


if __name__ == "__main__":
    unittest.main()
