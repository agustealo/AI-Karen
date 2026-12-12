"""Host-side evidence checks, without model or policy grants."""
import copy
import hashlib
import io
import json
import struct
import unittest
import zipfile
import zlib

from layout_profiles import select_models
from semantic_corpus import (CORPUS, CalibrationAnnotationInput, build_calibration_handoff,
                             prepare_calibration_annotation_input)
from verify_calibration_handoff import MANIFEST, STEPS, verify_calibration_handoff_archive


def zip_packet(packet, *, name="calibration-handoff.json", extra=False, raw=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr(name, raw if raw is not None else json.dumps(packet))
        if extra:
            zipped.writestr("extra.json", "{}")
    return buffer.getvalue()


def handoff_fixture():
    """Canonical controlled metadata and packet shared by both host suites."""
    e = expected = dict(repository="owner/repo", repository_id=11, pr_number=12,
        head_sha="a"*40, base_sha="b"*40, checkout_sha="c"*40, run_id=13,
        run_attempt=1, job_id=14, artifact_id=15, layout_profile="heron")
    repo = dict(id=11, full_name="owner/repo")
    metadata = {
        "run": dict(id=13, run_attempt=1, head_sha=e["head_sha"],
                    path=".github/workflows/docling-fixture-proof.yml", event="pull_request",
                    status="completed", conclusion="success", repository=repo, head_repository=repo,
                    pull_requests=[dict(number=12, head=dict(sha=e["head_sha"], repo=repo),
                                        base=dict(sha=e["base_sha"], ref="main", repo=repo))]),
        "job": dict(id=14, run_id=13, run_attempt=1, head_sha=e["head_sha"],
                    name="advanced-pdf-cpu (heron, docling-advanced-cpu-fixture-evidence)",
                    status="completed", conclusion="success",
                    steps=[dict(name=n, status="completed", conclusion="success", number=i+1,
                                started_at="2026-12-12T10:00:00Z",
                                completed_at="2026-12-12T10:00:02Z")
                           for i, n in enumerate(STEPS)]),
        "artifact": dict(id=15, name="docling-calibration-handoff-heron", expired=False,
                         created_at="2026-12-12T10:00:01Z",
                         workflow_run=dict(id=13, head_sha=e["head_sha"],
                                           repository_id=11, head_repository_id=11)),
        "reviewed_commit": dict(sha=e["head_sha"], tree=dict(sha="d"*40)),
        "checkout_commit": dict(sha=e["checkout_sha"], tree=dict(sha="d"*40),
                                parents=[dict(sha=e["base_sha"]), dict(sha=e["head_sha"])]),
    }
    rows = [dict(ref="#/texts/0", page=1, text="Observed", role="text", level=None)]
    inputs = tuple(CalibrationAnnotationInput(
        x.spec.fixture_id, x.spec.sha256, prepare_calibration_annotation_input(x.spec.render(), rows))
        for x in CORPUS if x.partition == "calibration")
    packet = {k: e[k] for k in ("repository", "run_id", "run_attempt", "checkout_sha", "layout_profile")}
    packet["model_revisions"] = {m["role"]: m["source_ref"] for m in
                                      select_models(json.loads(MANIFEST.read_text()), "heron")}
    packet["handoff"] = build_calibration_handoff(inputs)
    return expected, metadata, inputs, packet


class CalibrationHandoffVerificationTest(unittest.TestCase):
    def setUp(self):
        self.expected, self.metadata, self.inputs, self.packet = handoff_fixture()

    def verify(self, blob=None, metadata=None, bind=True):
        if blob is None:
            blob = zip_packet(self.packet)
        metadata = copy.deepcopy(self.metadata if metadata is None else metadata)
        if bind:
            metadata["artifact"].update(size_in_bytes=len(blob),
                                        digest="sha256:"+hashlib.sha256(blob).hexdigest())
        return verify_calibration_handoff_archive(blob, expected=self.expected, metadata=metadata)

    def test_exact_archive_returns_immutable_inputs(self):
        self.assertEqual(self.verify(), self.inputs)

    def test_rejects_unqualified_provenance(self):
        for owner, key, value in (
            ("run", "conclusion", "failure"), ("run", "run_attempt", 2),
            ("run", "path", ".github/workflows/other.yml"), ("run", "pull_requests", []),
            ("run", "head_repository", {"id": 99, "full_name": "fork/repo"}),
            ("job", "id", 99), ("job", "run_attempt", 2), ("job", "head_sha", "e"*40),
            ("job", "steps", []), ("artifact", "id", 99), ("artifact", "expired", True),
            ("artifact", "created_at", "2026-12-12T09:00:00Z"),
            ("artifact", "workflow_run", {"id": 99}),
            ("checkout_commit", "tree", {"sha": "e"*40}),
            ("checkout_commit", "parents", [{"sha": "a"*40}, {"sha": "b"*40}]),
        ):
            metadata = copy.deepcopy(self.metadata)
            metadata[owner][key] = value
            with self.subTest(owner=owner, key=key), self.assertRaises(RuntimeError):
                self.verify(metadata=metadata)

    def test_rejects_archive_digest_inventory_and_expansion(self):
        blob = zip_packet(self.packet)
        metadata = copy.deepcopy(self.metadata)
        metadata["artifact"].update(size_in_bytes=len(blob), digest="sha256:"+"0"*64)
        with self.assertRaises(RuntimeError):
            self.verify(blob, metadata, bind=False)
        for bad in (zip_packet(self.packet, name="../calibration-handoff.json"),
                    zip_packet(self.packet, extra=True),
                    zip_packet(self.packet, raw=b"x"*(1024*1024+1)), b"not a zip",
                    b"x"*(1024*1024+1)):
            with self.subTest(size=len(bad)), self.assertRaises(RuntimeError):
                self.verify(bad)

    def test_corrupt_deflate_is_normalized_even_with_new_digest(self):
        blob = bytearray(zip_packet(self.packet))
        # Keep valid ZIP framing but corrupt the compressed stream's first
        # block type to the reserved DEFLATE value. CRC/outer digest alone
        # cannot prevent a malformed compression stream reaching the reader.
        filename_length, extra_length = struct.unpack_from("<HH", blob, 26)
        payload_offset = 30 + filename_length + extra_length
        blob[payload_offset] = (blob[payload_offset] & 0xf8) | 0x07
        with zipfile.ZipFile(io.BytesIO(blob)) as zipped:
            with self.assertRaises(zlib.error):
                zipped.read("calibration-handoff.json")
        # verify() deliberately recomputes outer size/digest, so the rejection
        # exercises the actual decompression error rather than an early hash gate.
        with self.assertRaisesRegex(RuntimeError, "invalid calibration evidence"):
            self.verify(bytes(blob))

    def test_rejects_packet_substitution_even_with_new_digest(self):
        for key, value in (("run_attempt", 2), ("run_id", True), ("checkout_sha", "e"*40),
                           ("layout_profile", "heron-101"), ("model_revisions", {}), ("extra", "x")):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.verify(zip_packet(dict(self.packet, **{key: value})))
        for key in ("payload_sha256", "source_sha256", "payload"):
            packet = copy.deepcopy(self.packet)
            packet["handoff"]["inputs"][0][key] = "substituted"
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.verify(zip_packet(packet))
        raw = json.dumps(self.packet).replace('"run_attempt": 1', '"run_attempt": 1, "run_attempt": 1')
        with self.assertRaises(RuntimeError):
            self.verify(zip_packet(self.packet, raw=raw))


if __name__ == "__main__":
    unittest.main()
