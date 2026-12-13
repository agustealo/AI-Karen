"""Exercise the transaction guard without invoking APT or changing packages."""
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAMES = ("bsdutils", "libblkid1", "liblastlog2-2", "libmount1",
         "libsmartcols1", "libuuid1", "login", "util-linux")


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.versions = Path(tmp.name) / "versions.tsv"
        self.versions.write_text("".join(f"{n}\t1\t2\t1\t2\n" for n in NAMES))
        self.plan = "".join(f"Inst {n} [1] (2 local-deb [amd64])\n" for n in NAMES)
        self.plan += "".join(f"Conf {n} (2 local-deb [amd64])\n" for n in NAMES)

    def check(self, text, accepted=False):
        result = subprocess.run(
            ["sh", str(HERE / "admit_runtime.sh"), "--validate-plan",
             str(self.versions), "amd64"], input=text, text=True, check=False)
        self.assertEqual(result.returncode == 0, accepted)

    def test_exact(self):
        self.check(self.plan, True)

    def test_native_suffix(self):
        self.check(self.plan.replace("libmount1 ", "libmount1:amd64 "), True)

    def test_foreign_suffix(self):
        self.check(self.plan.replace("libmount1 ", "libmount1:arm64 "))

    def test_missing_configuration(self):
        self.check(self.plan.replace("Conf login (2 local-deb [amd64])\n", ""))

    def test_missing_upgrade(self):
        self.check(self.plan.replace("Inst login [1] (2 local-deb [amd64])\n", ""))

    def test_unreviewed_install(self):
        self.check(self.plan + "Inst mount (2 local-deb [amd64])\n")

    def test_removal(self):
        self.check(self.plan + "Remv libmount1 [1]\n")

    def test_purge(self):
        self.check(self.plan + "Purg mount [1]\n")

    def test_wrong_old_version(self):
        self.check(self.plan.replace("Inst login [1]", "Inst login [0]"))

    def test_wrong_new_version(self):
        self.check(self.plan.replace("Inst login [1] (2 ", "Inst login [1] (1 "))

    def test_duplicate(self):
        self.check(self.plan + "Conf login (2 local-deb [amd64])\n")

    def test_extra_configuration(self):
        self.check(self.plan + "Conf dash (2 local-deb [amd64])\n")


class PackagePathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.directory = self.root / "packages with space"
        self.directory.mkdir()
        for name in NAMES:
            version = "1%3a2.41.5-0+deb13u1+karen1" if name == "bsdutils" else "2"
            (self.directory / f"{name}_{version}_amd64.deb").touch()

    def paths(self, directory):
        return subprocess.run(
            ["sh", str(HERE / "admit_runtime.sh"), "--package-paths", str(directory)],
            cwd=self.root, text=True, capture_output=True, check=False)

    def test_relative_directory_yields_absolute_arguments(self):
        result = self.paths(self.directory.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), sorted(map(str, self.directory.glob("*.deb"))))

    def test_absolute_directory_yields_identical_arguments(self):
        self.assertEqual(self.paths(self.directory).stdout, self.paths(self.directory.name).stdout)
        self.assertEqual(self.paths(self.directory).returncode, 0)

    def test_missing_package(self):
        next(self.directory.glob("*.deb")).unlink()
        self.assertNotEqual(self.paths(self.directory).returncode, 0)

    def test_extra_package(self):
        (self.directory / "mount.deb").touch()
        self.assertNotEqual(self.paths(self.directory).returncode, 0)

    def test_symlink_rejected(self):
        path = next(self.directory.glob("*.deb"))
        path.unlink()
        target = self.root / "outside.deb"
        target.touch()
        path.symlink_to(target)
        self.assertNotEqual(self.paths(self.directory).returncode, 0)

    def test_directory_rejected(self):
        path = next(self.directory.glob("*.deb"))
        path.unlink()
        path.mkdir()
        self.assertNotEqual(self.paths(self.directory).returncode, 0)


if __name__ == "__main__":
    unittest.main()
