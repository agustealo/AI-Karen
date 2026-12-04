"""Offline verifier regressions; no downloads or provider execution."""
import importlib.util
import json
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/verify_opensandbox_artifacts.py"
spec = importlib.util.spec_from_file_location("verify_opensandbox_artifacts", SCRIPT)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


def child(arch):
    obj = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
           "config": {}, "layers": []}
    data = json.dumps(obj).encode()
    desc = {"digest": "sha256:" + v.sha256(data), "size": len(data),
            "mediaType": obj["mediaType"], "platform": {"os": "linux", "architecture": arch}}
    return desc, data


class ArtifactVerificationTests(unittest.TestCase):
    def test_digest_mismatch(self):
        v.verify_bytes(b"data", v.sha256(b"data"))
        with self.assertRaisesRegex(v.VerificationError, "sha256_mismatch"):
            v.verify_bytes(b"wrong", v.sha256(b"data"))

    def test_native_indexes(self):
        amd, data = child("amd64")
        arm, _ = child("arm64")
        index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                 "manifests": [amd, arm, {"platform": {"os": "unknown", "architecture": "unknown"}}]}
        self.assertEqual(set(v.native_descriptors(index)), {"amd64", "arm64"})
        v.verify_child(data, amd)
        with self.assertRaises(v.VerificationError):
            v.verify_child(data + b"x", amd)
        for manifests in ([amd], [amd, arm, arm], [amd, dict(arm, size=True)]):
            with self.subTest(manifests=manifests), self.assertRaises(v.VerificationError):
                v.native_descriptors(dict(index, manifests=manifests))

    def test_reject_duplicate_json(self):
        with self.assertRaises(v.VerificationError):
            v.json_object(b'{"x":1,"x":2}')

    def test_download_origin(self):
        v.checked_url("https://files.pythonhosted.org/packages/a.whl", {"files.pythonhosted.org"})
        for url in ("http://files.pythonhosted.org/a", "https://evil.example/a",
                    "https://user@files.pythonhosted.org/a", "https://files.pythonhosted.org:444/a"):
            with self.subTest(url=url), self.assertRaises(v.VerificationError):
                v.checked_url(url, {"files.pythonhosted.org"})

    def test_wheel_identity(self):
        expected = {"name": "a.whl", "sha256": "a" * 64}
        entry = {"filename": "a.whl", "packagetype": "bdist_wheel", "size": 10,
                 "digests": {"sha256": "a" * 64}, "url": "https://files.pythonhosted.org/a.whl"}
        self.assertEqual(v.wheel_entry({"urls": [entry]}, expected), entry)
        for wrong in (dict(entry, yanked=True), dict(entry, size=v.MAX_WHEEL+1),
                      dict(entry, digests={"sha256": "b"*64}),
                      dict(entry, url="https://evil.example/a.whl"),
                      dict(entry, url="https://files.pythonhosted.org/b.whl")):
            with self.subTest(wrong=wrong), self.assertRaises(v.VerificationError):
                v.wheel_entry({"urls": [wrong]}, expected)
        with self.assertRaises(v.VerificationError):
            v.wheel_entry({"urls": [entry, entry]}, expected)


if __name__ == "__main__":
    unittest.main()
