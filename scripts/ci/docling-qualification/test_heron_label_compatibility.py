"""Regression tests for exact class-ID preservation and fail-closed derivation."""
import copy
import unittest

from heron_label_compatibility import SOURCE_LABELS, normalize_config


class HeronLabelCompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.source = {"id2label": {str(i): label for i, label in enumerate(SOURCE_LABELS)},
                       "label2id": {label: i for i, label in enumerate(SOURCE_LABELS)},
                       "model_type": "rt_detr_v2", "backbone_config": {"depths": [3, 4, 6, 3]}}

    def test_exact_bijection_and_unchanged_architecture(self):
        before = copy.deepcopy(self.source)
        result = normalize_config(self.source)
        self.assertEqual(self.source, before)
        self.assertEqual(set(result["id2label"]), set(before["id2label"]))
        self.assertEqual(result["id2label"]["3"], "list_item")
        self.assertEqual(result["id2label"]["11"], "document_index")
        self.assertEqual(result["id2label"]["16"], "key_value_region")
        self.assertEqual(result["label2id"], {v: int(k) for k, v in result["id2label"].items()})
        self.assertEqual({k: v for k, v in result.items() if k not in ("id2label", "label2id")},
                         {k: v for k, v in before.items() if k not in ("id2label", "label2id")})

    def test_unknown_class_rejected(self):
        self.source["id2label"]["3"] = "unknown"
        with self.assertRaisesRegex(ValueError, "class vocabulary"):
            normalize_config(self.source)

    def test_wrong_id_rejected(self):
        self.source["id2label"]["3"], self.source["id2label"]["4"] = (
            self.source["id2label"]["4"], self.source["id2label"]["3"])
        with self.assertRaisesRegex(ValueError, "class vocabulary"):
            normalize_config(self.source)

    def test_inconsistent_inverse_rejected(self):
        self.source["label2id"]["List-item"] = 4
        with self.assertRaisesRegex(ValueError, "inverse class vocabulary"):
            normalize_config(self.source)

    def test_missing_class_rejected(self):
        del self.source["id2label"]["16"]
        with self.assertRaisesRegex(ValueError, "class vocabulary"):
            normalize_config(self.source)


if __name__ == "__main__":
    unittest.main()
