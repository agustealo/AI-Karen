"""Synthetic negative controls; actual model inference is qualified separately."""
import copy
import io
import time
from contextlib import redirect_stdout
from types import SimpleNamespace
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from itertools import permutations
from unittest.mock import patch, Mock

import proof_advanced_cpu as proof
from layout_profiles import LAYOUT_PROFILES, select_models
from heron_label_compatibility import SOURCE_LABELS


class LayoutProfileTest(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(proof.MANIFEST.read_text())

    def test_profile_identity_and_shared_table(self):
        profiles = [select_models(self.manifest, profile) for profile in LAYOUT_PROFILES]
        self.assertEqual(len({layout["repo_id"] for layout, _ in profiles}), len(LAYOUT_PROFILES))
        for profile, (layout, table) in zip(LAYOUT_PROFILES, profiles):
            self.assertEqual(layout["repo_id"], LAYOUT_PROFILES[profile][0])
            self.assertEqual(table, profiles[0][1])

    def test_unknown_profile(self):
        with self.assertRaisesRegex(RuntimeError, "unknown layout profile"):
            select_models(self.manifest, "unapproved")

    def test_wrong_repository_or_role(self):
        for key, value in (("repo_id", "unapproved/model"), ("role", "table_structure")):
            manifest = copy.deepcopy(self.manifest)
            manifest["layout_alternatives"]["heron-101"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "layout profile mismatch"):
                select_models(manifest, "heron-101")

    def test_wrong_table_repository(self):
        self.manifest["models"][1]["repo_id"] = "unapproved/table"
        with self.assertRaisesRegex(RuntimeError, "table profile mismatch"):
            select_models(self.manifest, "heron")

    def test_asset_admission(self):
        # Tiny synthetic bytes exercise the real verifier without loading weights.
        for model in [*self.manifest["models"], *self.manifest["layout_alternatives"].values()]:
            model["file_sha256"] = {
                name: hashlib.sha256((model["repo_id"] + "/" + name).encode()).hexdigest()
                for name in model["file_sha256"]
            }
        for profile, other in permutations(LAYOUT_PROFILES, 2):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                assets = root / "assets"
                manifest = root / "manifest.json"
                manifest.write_text(json.dumps(self.manifest))
                files = []
                for model in select_models(self.manifest, profile):
                    for name in model["file_sha256"]:
                        path = assets / model["repo_id"].replace("/", "--") / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes((model["repo_id"] + "/" + name).encode())
                        files.append(path)
                with patch.object(proof, "ASSETS", assets), patch.object(proof, "MANIFEST", manifest):
                    self.assertEqual(proof.verify_assets(profile)["layout"]["repo_id"],
                                     select_models(self.manifest, profile)[0]["repo_id"])
                    with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                        proof.verify_assets(other)
                    path = files[0]
                    original = path.read_bytes()
                    path.unlink()
                    with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                        proof.verify_assets(profile)
                    path.write_bytes(b"tampered")
                    with self.assertRaisesRegex(RuntimeError, "hash mismatch"):
                        proof.verify_assets(profile)
                    path.write_bytes(original)
                    extra = assets / "unexpected"
                    extra.write_bytes(b"extra")
                    with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                        proof.verify_assets(profile)
                    extra.unlink()
                    outside = root / "outside"
                    outside.write_bytes(original)
                    path.unlink()
                    path.symlink_to(outside)
                    with self.assertRaisesRegex(RuntimeError, "symlink asset rejected"):
                        proof.verify_assets(profile)

    def test_manifest_scope_schema_and_duplicate_roles(self):
        for key, value in (("schema_version", 2), ("scope", "production")):
            manifest = copy.deepcopy(self.manifest)
            manifest[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "unexpected candidate manifest"):
                select_models(manifest, "heron")
        manifest = copy.deepcopy(self.manifest)
        manifest["models"][1]["role"] = "layout"
        with self.assertRaisesRegex(RuntimeError, "unexpected model roles"):
            select_models(manifest, "heron")

    def test_bidirectional_repository_substitution(self):
        for profile, other in permutations(LAYOUT_PROFILES, 2):
            replacement = copy.deepcopy(select_models(self.manifest, other)[0])
            manifest = copy.deepcopy(self.manifest)
            if profile == "heron":
                manifest["models"][0] = replacement
            else:
                manifest["layout_alternatives"][profile] = replacement
            with self.subTest(profile=profile, other=other), self.assertRaisesRegex(RuntimeError, "layout profile mismatch"):
                select_models(manifest, profile)

    def test_symlinked_root_directory_and_dangling_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real = root / "real"
            real.mkdir()
            alias = root / "alias"
            alias.symlink_to(real, target_is_directory=True)
            with patch.object(proof, "ASSETS", alias):
                with self.assertRaisesRegex(RuntimeError, "symlink asset rejected"):
                    proof.verify_assets("heron")
            assets = root / "assets"
            assets.mkdir()
            repo = assets / "docling-project--docling-layout-heron"
            repo.symlink_to(real, target_is_directory=True)
            with patch.object(proof, "ASSETS", assets):
                with self.assertRaisesRegex(RuntimeError, "symlink asset rejected"):
                    proof.verify_assets("heron")
                repo.unlink()
                (assets / "dangling").symlink_to(root / "nonexistent")
                with self.assertRaisesRegex(RuntimeError, "symlink asset rejected"):
                    proof.verify_assets("heron")

    def test_vocabulary_exact_and_inverse(self):
        labels = {str(i): label.lower().replace("-", "_").replace(" ", "_")
                  for i, label in enumerate(SOURCE_LABELS)}
        config = {"id2label": labels, "label2id": {label: int(i) for i, label in labels.items()}}
        proof.validate_vocabulary(config)
        altered = copy.deepcopy(config)
        altered["id2label"]["0"] = "title"
        with self.assertRaisesRegex(RuntimeError, "unexpected layout class vocabulary"):
            proof.validate_vocabulary(altered)
        altered = copy.deepcopy(config)
        altered["label2id"]["title"] = 0
        with self.assertRaisesRegex(RuntimeError, "unexpected inverse layout class vocabulary"):
            proof.validate_vocabulary(altered)


class StructuralOutcomeTest(unittest.TestCase):
    """Mock conversion only; exercise the real orchestration and terminal gate."""

    def run_rejected(self, mutate=False):
        manifest = json.loads(proof.MANIFEST.read_text())
        models = {model["role"]: model for model in select_models(manifest, "egret-medium")}
        doc = SimpleNamespace(pages={1: object()}, tables=[],
                              export_to_markdown=lambda: "")
        result = SimpleNamespace(status=proof.ConversionStatus.SUCCESS, document=doc)
        converter = Mock()
        converter.convert.return_value = result
        text = " ".join(proof.EXPECTED_TEXT)
        source = text + " Copper 17 Steel 29"
        output = io.StringIO()

        def convert(path, **kwargs):
            if mutate:
                path.write_bytes(b"mutated")
            return result

        converter.convert.side_effect = convert
        with patch.object(proof, "DocumentConverter", return_value=converter), \
             patch.object(proof, "source_text", return_value=source), \
             patch.object(proof, "record_conversion", return_value=text), \
             patch.object(proof, "prove_chunks") as chunks, \
             patch.object(proof, "prove_multipage", return_value={"status": "passed"}) as multipage, \
             patch.object(proof, "measure_layout", return_value={"status": "measured"}) as semantic, \
             patch.object(proof, "diagnostic"), redirect_stdout(output):
            reason = "source mutated" if mutate else "expected exactly one reconstructed table"
            with self.assertRaisesRegex(RuntimeError, reason):
                proof.execute(models, Path("/assets"), {}, time.monotonic(), "egret-medium")
            chunks.assert_not_called()
            if mutate:
                multipage.assert_not_called()
                semantic.assert_not_called()
                self.assertEqual(output.getvalue(), "")
            else:
                multipage.assert_called_once()
                semantic.assert_called_once()
                receipt = json.loads(output.getvalue())
                self.assertEqual(receipt["status"], "failed")
                self.assertEqual(receipt["mandatory_structure_failure"], reason)
                self.assertEqual(receipt["semantic_layout_measurement"]["status"], "measured")
                self.assertIsNone(receipt["chunk_conservation"])
                self.assertEqual(receipt["tables"], 0)
                self.assertEqual(receipt["table_cells"], 0)
                self.assertEqual(receipt["layout_profile"], "egret-medium")

    def test_rejected_structure_retains_measurement_and_raises(self):
        self.run_rejected()

    def test_mutated_source_is_fatal_before_measurement(self):
        self.run_rejected(mutate=True)


if __name__ == "__main__":
    unittest.main()
