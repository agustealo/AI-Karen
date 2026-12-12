"""Offline checks for exact-version source manifest validation."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from verify_source import verify

VERSION = "2.41.5-0+deb13u1"
NAMES = (
    f"util-linux_{VERSION}.dsc",
    f"util-linux_{VERSION}.debian.tar.xz",
    "util-linux_2.41.5.orig.tar.xz",
)


class SourceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        lines = []
        for name in NAMES:
            data = name.encode()
            (self.directory / name).write_bytes(data)
            lines.append(f" {hashlib.sha256(data).hexdigest()} {len(data)} {name}")
        self.record = (
            f"Package: util-linux\nVersion: {VERSION}\nChecksums-Sha256:\n"
            + "\n".join(lines) + "\n"
        )

    def test_exact_source(self):
        self.assertEqual(len(verify(self.directory, self.record, VERSION)["files"]), 3)

    def test_duplicate_identical_record(self):
        verify(self.directory, self.record + "\n" + self.record, VERSION)

    def test_wrong_version(self):
        with self.assertRaises(ValueError):
            verify(self.directory, self.record, "2.41-5")

    def test_conflicting_record(self):
        with self.assertRaises(ValueError):
            verify(self.directory, self.record + "\n" + self.record.replace("Checksums-Sha256:\n ", "Checksums-Sha256:\n f", 1), VERSION)

    def test_modified_bytes(self):
        path = self.directory / NAMES[0]
        path.write_bytes(b"x" * path.stat().st_size)
        with self.assertRaises(ValueError):
            verify(self.directory, self.record, VERSION)

    def test_missing_file(self):
        (self.directory / NAMES[0]).unlink()
        with self.assertRaises(ValueError):
            verify(self.directory, self.record, VERSION)

    def test_extra_file(self):
        (self.directory / "unexpected").touch()
        with self.assertRaises(ValueError):
            verify(self.directory, self.record, VERSION)

    def test_unsafe_name(self):
        with self.assertRaises(ValueError):
            verify(self.directory, self.record.replace(NAMES[0], "../" + NAMES[0]), VERSION)

    def test_symlink(self):
        path = self.directory / NAMES[0]
        path.unlink()
        path.symlink_to(self.directory / NAMES[1])
        with self.assertRaises(ValueError):
            verify(self.directory, self.record, VERSION)


if __name__ == "__main__":
    unittest.main()
