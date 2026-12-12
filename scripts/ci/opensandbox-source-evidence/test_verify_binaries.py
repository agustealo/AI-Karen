"""Exercise binary evidence checks using a real disposable Debian package."""
import hashlib
import tempfile
import subprocess
import unittest
from pathlib import Path

from verify_binaries import verify

VERSION = "2.41.5-0+deb13u1+karen1"
ARCH = "amd64"


def checksum_line(path):
    return f" {hashlib.sha256(path.read_bytes()).hexdigest()} {path.stat().st_size} {path.name}\n"


class BinaryEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.out = root / "out"
        self.out.mkdir()
        self.plan = {"candidate_version": VERSION,
                     "required_binary_packages": ["bsdutils"],
                     "binary_version_overrides": {"bsdutils": "1:" + VERSION}}
        tree = root / "package"
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "DEBIAN/control").write_text(
            "Package: bsdutils\n"
            f"Version: 1:{VERSION}\nArchitecture: {ARCH}\n"
            f"Source: util-linux ({VERSION})\n"
            "Maintainer: Fixture <fixture@example.invalid>\n"
            "Description: fixture package\n"
        )
        self.binary = self.out / "bsdutils.deb"
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(tree), str(self.binary)],
                       check=True, capture_output=True)
        self.info = self.out / "util-linux.buildinfo"
        self.changes = self.out / "util-linux.changes"
        header = f"Source: util-linux\nVersion: {VERSION}\nArchitecture: {ARCH}\n"
        self.info.write_text(header + f"Build-Architecture: {ARCH}\nChecksums-Sha256:\n"
                             + checksum_line(self.binary))
        self.header = header
        self.refresh_changes()

    def refresh_changes(self):
        self.changes.write_text(self.header + "Checksums-Sha256:\n"
                                + checksum_line(self.binary) + checksum_line(self.info))

    def test_actual_deb(self):
        report = verify(self.out, self.plan, ARCH)
        self.assertEqual(report["packages"][0]["version"], "1:" + VERSION)
        self.assertFalse(report["installed"])

    def test_tamper(self):
        with self.binary.open("ab") as handle:
            handle.write(b"bad")
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, ARCH)

    def test_buildinfo_mismatch(self):
        self.info.write_text(self.info.read_text().replace(checksum_line(self.binary), " " + "0"*64 + f" {self.binary.stat().st_size} {self.binary.name}\n"))
        self.refresh_changes()
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, ARCH)

    def test_incomplete_family(self):
        self.plan["required_binary_packages"].append("libmount1")
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, ARCH)

    def test_incorrect_binary_version(self):
        self.plan["binary_version_overrides"] = {}
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, ARCH)

    def test_incorrect_architecture(self):
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, "arm64")

    def test_extra_file(self):
        (self.out / "unlisted.deb").write_bytes(b"x")
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, ARCH)

    def test_duplicate_checksum(self):
        with self.changes.open("a") as handle:
            handle.write(checksum_line(self.binary))
        with self.assertRaises(ValueError):
            verify(self.out, self.plan, ARCH)


if __name__ == "__main__":
    unittest.main()
