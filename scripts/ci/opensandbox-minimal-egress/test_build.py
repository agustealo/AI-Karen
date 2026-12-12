"""Verify source transformation against the actual pinned upstream file."""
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


if __name__ == "__main__":
    unittest.main()
