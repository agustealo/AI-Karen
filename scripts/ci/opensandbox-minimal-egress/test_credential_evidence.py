import tempfile
import unittest
from pathlib import Path
from credential_evidence import publish


class CredentialEvidenceTests(unittest.TestCase):
    def test_clean_and_leaked_nested_evidence(self):
        token = "a" * 64
        for leaked in (False, True):
            with self.subTest(leaked=leaked), tempfile.TemporaryDirectory() as tmp:
                src, dst = Path(tmp) / "src", Path(tmp) / "dst"
                (src / "nested").mkdir(parents=True)
                dst.mkdir()
                data = token.encode() if leaked else b"clean"
                (src / "nested" / "log").write_bytes(data)
                self.assertEqual(publish(src, dst, token), int(leaked))
                self.assertEqual((dst / "nested" / "log").read_bytes(),
                                 b"[REDACTED]" if leaked else data)

    def test_secret_filename_rejected_before_publication(self):
        token = "b" * 64
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            src.mkdir()
            dst.mkdir()
            (src / "a").write_text("clean")
            (src / token).write_text("secret filename")
            with self.assertRaises(ValueError):
                publish(src, dst, token)
            self.assertEqual(list(dst.iterdir()), [])
 
    def test_current_and_retired_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            src.mkdir()
            dst.mkdir()
            (src / "log").write_text("a" * 64 + ":" + "b" * 64)
            self.assertEqual(publish(src, dst, "a" * 64, "b" * 64), 1)
            self.assertEqual((dst / "log").read_text(), "[REDACTED]:[REDACTED]")

    def test_reserved_path_and_symlink_rejected(self):
        for mode in ("reserved", "symlink", "destination"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                src, dst = Path(tmp) / "src", Path(tmp) / "dst"
                src.mkdir()
                dst.mkdir()
                (src / "a").write_text("clean")
                if mode == "reserved":
                    (src / "credential-evidence-status.txt").write_text("fake")
                elif mode == "symlink":
                    (src / "z").symlink_to(src / "a")
                else:
                    (dst / "credential-evidence-status.txt").write_text("existing")
                with self.assertRaises(ValueError):
                    publish(src, dst, "a" * 64)
                self.assertFalse((dst / "a").exists())


if __name__ == "__main__":
    unittest.main()
