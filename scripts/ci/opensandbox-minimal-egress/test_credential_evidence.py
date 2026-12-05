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


if __name__ == "__main__":
    unittest.main()
