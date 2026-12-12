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


if __name__ == "__main__":
    unittest.main()
