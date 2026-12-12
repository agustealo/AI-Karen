"""Adversarial corpus controls; real inference remains in CPU qualification."""
import hashlib
import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from semantic_corpus import (CORPUS, CalibrationAnnotationInput, build_calibration_handoff,
                             validate_corpus, measure_corpus,
                             prepare_calibration_annotation_input,
                             validate_calibration_annotation_response)
from proof_semantic_layout import (BASELINE, score_reading_order, source_oracle,
                                   score_heading_hierarchy, score_text, role_confusion)


class CorpusTest(unittest.TestCase):
    def test_actual_python_bytes_and_independent_source(self):
        validate_corpus()
        self.assertEqual(len(CORPUS), 8)
        self.assertEqual(sum(e.partition == "calibration" for e in CORPUS), 4)
        self.assertEqual(sum(e.partition == "evaluation" for e in CORPUS), 4)
        for item in CORPUS:
            with self.subTest(fixture=item.spec.fixture_id):
                self.assertEqual(hashlib.sha256(item.spec.render()).hexdigest(), item.spec.sha256)
                self.assertEqual(item.spec.render(), item.spec.render())

    def test_calibration_annotation_scope_and_source_binding(self):
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Extracted heading",
                 "role": "text", "level": None}]
        for entry in CORPUS:
            raw = entry.spec.render()
            with self.subTest(fixture=entry.spec.fixture_id):
                if entry.partition == "evaluation":
                    with self.assertRaisesRegex(RuntimeError, "not pinned calibration"):
                        prepare_calibration_annotation_input(raw, rows)
                    with self.assertRaisesRegex(RuntimeError, "not pinned calibration"):
                        validate_calibration_annotation_response(raw, rows, "{}")
                    continue
                payload = json.loads(prepare_calibration_annotation_input(raw, rows))
                self.assertEqual(set(payload), {"source_digest", "rows"})
                self.assertEqual(payload["rows"], rows)
                proposal = {"source_digest": payload["source_digest"],
                            "annotations": [{"ref": "#/texts/0", "role": "section_header",
                                             "level": 1}]}
                response = json.dumps(proposal)
                overlay = validate_calibration_annotation_response(raw, rows, response)
                self.assertEqual(overlay, [dict(rows[0], role="section_header", level=1)])
                self.assertEqual(rows[0]["role"], "text")
                with self.assertRaisesRegex(RuntimeError, "stale annotation source"):
                    validate_calibration_annotation_response(
                        raw, [dict(rows[0], text="Changed extraction")], response)
                with self.assertRaisesRegex(RuntimeError, "not pinned calibration"):
                    prepare_calibration_annotation_input(raw + b" ", rows)
                self.assertEqual(validate_calibration_annotation_response(
                    raw, rows, json.dumps(dict(proposal, annotations=[]))), rows)
        with self.assertRaisesRegex(RuntimeError, "not pinned calibration"):
            prepare_calibration_annotation_input(BASELINE.render(), rows)

    def test_calibration_annotation_rejects_untrusted_envelopes(self):
        raw = next(e.spec.render() for e in CORPUS if e.partition == "calibration")
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Heading",
                 "role": "text", "level": None}]
        digest = json.loads(prepare_calibration_annotation_input(raw, rows))["source_digest"]
        valid = json.dumps({"source_digest": digest, "annotations": []})
        malformed = (
            valid + " trailing", "```json\n" + valid + "\n```",
            valid.replace('"annotations": []', '"annotations": [], "annotations": []'),
            '{"source_digest":"' + digest + '","annotations":[{"ref":"#/texts/0",'
            '"role":"text","role":"title","level":null}]}',
            valid.replace("[]", "[NaN]"), valid.replace("[]", "[Infinity]"),
            "[" * 2048 + "]" * 2048,
        )
        for response in malformed:
            with self.subTest(response=response[:120]), self.assertRaisesRegex(
                    RuntimeError, "invalid annotation response JSON"):
                validate_calibration_annotation_response(raw, rows, response)
        with self.assertRaisesRegex(RuntimeError, "invalid annotation response size"):
            validate_calibration_annotation_response(raw, rows, " " * (256 * 1024 + 1))
        with self.assertRaisesRegex(RuntimeError, "invalid annotation response size"):
            validate_calibration_annotation_response(raw, rows, "é" * (128 * 1024 + 1))
        with self.assertRaisesRegex(RuntimeError, "invalid annotation response encoding"):
            validate_calibration_annotation_response(raw, rows, "\ud800")
        with self.assertRaisesRegex(RuntimeError, "invalid annotation row fields"):
            prepare_calibration_annotation_input(raw, [dict(rows[0], expected_role="title")])
        with self.assertRaisesRegex(RuntimeError, "invalid annotation row page"):
            prepare_calibration_annotation_input(raw, [dict(rows[0], page=0)])
        with self.assertRaisesRegex(RuntimeError, "annotation input exceeds limit"):
            prepare_calibration_annotation_input(raw, [
                dict(rows[0], ref=f"#/texts/{i}", text="x" * 16384) for i in range(5)
            ])

    def test_calibration_handoff_exports_exact_partition_and_payloads(self):
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Observed heading",
                 "role": "text", "level": None}]
        specs = tuple(entry.spec for entry in CORPUS if entry.partition == "calibration")
        inputs = tuple(CalibrationAnnotationInput(
            spec.fixture_id, spec.sha256,
            prepare_calibration_annotation_input(spec.render(), rows),
        ) for spec in specs)
        packet = build_calibration_handoff(inputs)
        self.assertEqual(set(packet), {"schema_version", "scope", "inputs"})
        self.assertEqual(packet["schema_version"], 1)
        self.assertEqual(packet["scope"], "synthetic_calibration_extraction_only")
        self.assertEqual(len(packet["inputs"]), 4)
        for record, entry in zip(packet["inputs"], inputs):
            self.assertEqual(set(record), {"fixture_id", "source_sha256",
                                           "payload_sha256", "payload"})
            self.assertEqual(record["fixture_id"], entry.fixture_id)
            self.assertEqual(record["source_sha256"], entry.source_sha256)
            self.assertEqual(record["payload"], entry.payload)
            self.assertEqual(record["payload_sha256"],
                             hashlib.sha256(entry.payload.encode("ascii")).hexdigest())
            self.assertEqual(json.loads(record["payload"])["rows"], rows)
        packet["inputs"][0]["payload"] = "mutated packet"
        self.assertEqual(build_calibration_handoff(inputs)["inputs"][0]["payload"], inputs[0].payload)

    def test_calibration_handoff_rejects_substitution_and_noncanonical_payload(self):
        rows = [{"ref": "#/texts/0", "page": 1, "text": "Observed heading",
                 "role": "text", "level": None}]
        specs = tuple(entry.spec for entry in CORPUS if entry.partition == "calibration")
        inputs = tuple(CalibrationAnnotationInput(
            spec.fixture_id, spec.sha256,
            prepare_calibration_annotation_input(spec.render(), rows),
        ) for spec in specs)
        first = inputs[0]
        evaluation = next(entry.spec for entry in CORPUS if entry.partition == "evaluation")
        decoded = json.loads(first.payload)
        for invalid in (
            inputs[:-1], (*inputs, first), tuple(reversed(inputs)),
            (inputs[1], *inputs[1:]),
            (replace(first, fixture_id=evaluation.fixture_id, source_sha256=evaluation.sha256),
             *inputs[1:]),
            (replace(first, payload=inputs[1].payload), *inputs[1:]),
            (replace(first, payload=first.payload + " "), *inputs[1:]),
            (replace(first, payload=first.payload.replace('"rows":', '"rows":[],"rows":')),
             *inputs[1:]),
            (replace(first, payload=json.dumps(dict(decoded, expected_roles=[]))), *inputs[1:]),
            (replace(first, payload="x" * (64 * 1024 + 1)), *inputs[1:]),
            (replace(first, payload="[" * 2048 + "]" * 2048), *inputs[1:]),
        ):
            with self.subTest(kind=type(invalid).__name__), self.assertRaises(RuntimeError):
                build_calibration_handoff(invalid)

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
        rows = [{"page": 1, "text": "Observed without authored labels", "role": "text",
                 "ref": "#/texts/0", "level": None}]

        def receipt(converter, record, spec, *, observe_stages=False, capture_extraction=None):
            self.assertEqual(observe_stages, spec.fixture_id in {
                item.spec.fixture_id for item in CORPUS if item.partition == "calibration"
            })
            if capture_extraction is not None:
                self.assertTrue(observe_stages)
                capture_extraction(spec.render(), rows)
            return {"fixture_id": spec.fixture_id, "fixture_sha256": spec.sha256,
                    "status": "measured", "fixture_semantics_exact": False,
                    "aligned_content": {"correct_passages": 2, "expected_passages": 4},
                    "text_roles": {"correct": 1, "expected": 4}, "table_structure_exact": False,
                    "reading_order": {"exact_order": False, "tokens_conserved": False,
                                      "missing_tokens": 1, "unexpected_tokens": 0,
                                      "pages": [{"unique_token_pairs": 6, "correct_unique_token_pairs": None}]},
                    "heading_hierarchy": {"status": "unannotated"},
                    "role_confusion": [{"expected": "text", "observed": "missing", "count": 1}]}
        with patch("semantic_corpus.measure_layout", side_effect=receipt) as measure:
            result = measure_corpus(Mock(), Mock())
            self.assertEqual(measure.call_count, 8)
            self.assertTrue(all("capture_extraction" not in call.kwargs
                                for call in measure.call_args_list))
            capture = Mock()
            with_capture = measure_corpus(Mock(), Mock(), capture_calibration_inputs=capture)
            self.assertEqual(measure.call_count, 16)
            self.assertEqual(sum("capture_extraction" in call.kwargs
                                 for call in measure.call_args_list[8:]), 4)
            self.assertEqual(with_capture, result)
        capture.assert_called_once()
        captured = capture.call_args.args[0]
        expected = [entry.spec for entry in CORPUS if entry.partition == "calibration"]
        self.assertIsInstance(captured, tuple)
        self.assertEqual([(entry.fixture_id, entry.source_sha256) for entry in captured],
                         [(spec.fixture_id, spec.sha256) for spec in expected])
        for entry, spec in zip(captured, expected):
            self.assertEqual(entry.payload, prepare_calibration_annotation_input(spec.render(), rows))
            self.assertEqual(json.loads(entry.payload)["rows"], rows)
        self.assertFalse(result["layout_classification_qualified"])
        for partition, group in result["partitions"].items():
            self.assertEqual(group["fixture_count"], 4)
            self.assertEqual(group["aligned_correct"], 8)
            self.assertEqual(group["aligned_expected"], 16)
            self.assertEqual(group["strict_correct"], 4)
            self.assertEqual(group["strict_expected"], 16)
            self.assertEqual(group["exact_fixtures"], 0)
            self.assertEqual(group["exact_tables"], 0)
            self.assertEqual(group["reading_order"]["expected_unique_token_pairs"], 24)
            self.assertEqual(group["reading_order"]["scored_unique_token_pairs"], 0)
            self.assertEqual(group["reading_order"]["scored_pair_pages"], 0)
            self.assertEqual(group["heading_hierarchy"]["unannotated_documents"], 4)
            self.assertEqual(group["role_confusion"], [{"expected": "text", "observed": "missing", "count": 4}])
            self.assertEqual([r["fixture_id"] for r in group["fixtures"]],
                             [e.spec.fixture_id for e in CORPUS if e.partition == partition])

    def test_annotation_capture_rejects_noncanonical_inventory_before_conversion(self):
        capture = Mock()
        with patch("semantic_corpus.measure_layout") as measure:
            with self.assertRaisesRegex(RuntimeError, "requires canonical corpus"):
                measure_corpus(Mock(), Mock(), tuple(reversed(CORPUS)),
                               capture_calibration_inputs=capture)
            measure.assert_not_called()
        capture.assert_not_called()

    def test_mismatched_receipt_rejected(self):
        with patch("semantic_corpus.measure_layout", return_value={
            "fixture_id": "wrong", "fixture_sha256": "0" * 64, "status": "measured"
        }):
            with self.assertRaisesRegex(RuntimeError, "receipt identity or status mismatch"):
                measure_corpus(Mock(), Mock())
            capture = Mock()
            with self.assertRaisesRegex(RuntimeError, "receipt identity or status mismatch"):
                measure_corpus(Mock(), Mock(), capture_calibration_inputs=capture)
            capture.assert_not_called()


    def test_multicolumn_order_negative_controls(self):
        for item in (e for e in CORPUS if not e.spec.source_order_exact):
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
        for item in (e for e in CORPUS if not e.spec.source_order_exact):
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


    def test_authored_hierarchy_and_negative_controls(self):
        annotated = [e.spec for e in CORPUS if e.spec.heading_levels]
        self.assertEqual(len(annotated), 2)
        for spec in annotated:
            with self.subTest(fixture=spec.fixture_id):
                levels = {(p, t): n for p, t, n in spec.heading_levels}
                rows = [{"page": p, "text": t, "role": role, "level": levels.get((p, t))}
                        for p, t, role in spec.passages]
                good = score_heading_hierarchy(spec.passages, rows, spec.heading_levels)
                self.assertEqual(good["correct_heading_levels"], 4)
                self.assertEqual(good["correct_ancestry"], 8)
                flat = [dict(row, level=1) if row["role"] == "section_header" else row for row in rows]
                bad = score_heading_hierarchy(spec.passages, flat, spec.heading_levels)
                self.assertEqual(bad["correct_heading_levels"], 2)
                self.assertLess(bad["correct_ancestry"], 8)
                misplaced = rows[:2] + rows[4:6] + rows[6:] + rows[2:4]
                bad = score_heading_hierarchy(spec.passages, misplaced, spec.heading_levels)
                self.assertEqual(bad["correct_heading_levels"], 4)
                self.assertLess(bad["correct_ancestry"], 8)
                for changed in (rows[:2] + rows[3:], rows + [rows[2]],
                                rows[:2] + [dict(rows[2], level=None)] + rows[3:]):
                    bad = score_heading_hierarchy(spec.passages, changed, spec.heading_levels)
                    self.assertLess(bad["correct_heading_levels"], 4)
                    self.assertLess(bad["correct_ancestry"], 8)

    def test_invalid_observed_heading_levels_receive_no_credit(self):
        for spec in (e.spec for e in CORPUS if e.spec.heading_levels):
            levels = {(p, t): n for p, t, n in spec.heading_levels}
            rows = [{"page": p, "text": t, "role": role, "level": levels.get((p, t))}
                    for p, t, role in spec.passages]
            for invalid in (True, 1.0, False, 0, -1, "1", None):
                with self.subTest(fixture=spec.fixture_id, invalid=invalid):
                    changed = [dict(row, level=invalid) if row["level"] == 1 else row
                               for row in rows]
                    result = score_heading_hierarchy(spec.passages, changed, spec.heading_levels)
                    self.assertEqual(result["correct_heading_levels"], 2)
                    for match in result["matches"]:
                        if match["expected_level"] == 1:
                            self.assertFalse(match["level_exact"])
                            self.assertFalse(match["ancestry_exact"])

    def test_heading_annotation_validation(self):
        spec = CORPUS[-1].spec
        for levels in (spec.heading_levels[:-1], spec.heading_levels + spec.heading_levels[:1],
                       ((1, "not a heading", 1),), ((1, spec.heading_levels[0][1], True),)):
            with self.subTest(levels=levels), self.assertRaises(RuntimeError):
                replace(spec, heading_levels=levels)

    def test_role_confusion_preserves_missing_and_ambiguous(self):
        expected = [(1, "A", "title"), (1, "B", "section_header"), (1, "C", "text")]
        rows = [{"page": 1, "text": "A", "role": "text"},
                {"page": 1, "text": "B", "role": "section_header"},
                {"page": 1, "text": "B", "role": "section_header"}]
        result = role_confusion(score_text(expected, rows))
        self.assertEqual({(r["expected"], r["observed"]): r["count"] for r in result},
                         {("title", "text"): 1, ("section_header", "ambiguous"): 1,
                          ("text", "missing"): 1})


if __name__ == "__main__":
    unittest.main()
