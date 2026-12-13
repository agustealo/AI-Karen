"""Verify source transformation against the actual pinned upstream file."""
import subprocess
import sys
import unittest
from pathlib import Path

from build import REDIRECT_BLOB, native_redirect_cleanup, verify_blob

SOURCE = Path(sys.argv.pop(1)) / "components/egress/pkg/iptables/redirect.go"


class NativeCleanupTests(unittest.TestCase):
    def test_pinned_upstream_transformation(self):
        original = verify_blob(SOURCE, REDIRECT_BLOB)
        patched = native_redirect_cleanup(original)
        needle = '\trules := dnsRedirectRules(port, exemptDst, "-D")\n'
        guard = '\tif redirectBackend() == backendNft {\n\t\treturn\n\t}\n'
        self.assertEqual(patched, original.replace(needle, guard + needle))
        self.assertEqual(patched.count(guard + needle), 1)
        self.assertIn('defaultRedirectRunner().removeNftRedirectTables(context.Background())', patched)
        with self.assertRaises(ValueError):
            native_redirect_cleanup(original.replace(needle, ""))
        with self.assertRaises(ValueError):
            native_redirect_cleanup(original + needle)


class MountRemovalPlanTests(unittest.TestCase):
    def test_exact_plan(self):
        script = Path(__file__).with_name("remove_mount.sh")
        subprocess.run(["sh", "-n", str(script)], check=True)
        cases = (
            ("mount only", "Reading state information...\nRemv mount [2.41.5-0+deb13u1]\n", True),
            ("empty", "", False),
            ("other package", "Remv util-linux [2.41.5]\n", False),
            ("extra removal", "Remv mount [2.41.5]\nRemv libmount1 [2.41.5]\n", False),
            ("duplicate removal", "Remv mount\nRemv mount\n", False),
            ("install", "Remv mount\nInst extra (1)\n", False),
            ("configure", "Remv mount\nConf extra (1)\n", False),
            ("purge", "Remv mount\nPurg extra [1]\n", False),
        )
        for label, plan, valid in cases:
            with self.subTest(label=label):
                result = subprocess.run(
                    ["sh", str(script), "--validate-plan"],
                    input=plan, text=True, capture_output=True, timeout=5,
                )
                self.assertEqual(result.returncode == 0, valid, result.stderr)


if __name__ == "__main__":
    unittest.main()
