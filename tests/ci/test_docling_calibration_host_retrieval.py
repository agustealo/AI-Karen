"""Offline regressions for the host credential and evidence retrieval boundary."""
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/retrieve_docling_calibration_handoff.py"
sys.path.insert(0, str(SCRIPT.parent))
try:
    spec = importlib.util.spec_from_file_location("retrieve_docling_calibration_handoff", SCRIPT)
    v = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v)
finally:
    sys.path.remove(str(SCRIPT.parent))


class Response(io.BytesIO):
    status = 200


class HostRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.expected = dict(repository="owner/repo", repository_id=11, pr_number=12,
            head_sha="a"*40, base_sha="b"*40, checkout_sha="c"*40, run_id=13,
            run_attempt=1, job_id=14, artifact_id=15, layout_profile="heron")
        self.log = b"2026-12-12T10:00:00Z Artifact docling-calibration-handoff-heron.zip successfully finalized. Artifact ID 15\n"

    def test_storage_redirect_is_single_hop_without_credentials(self):
        reader = v.GitHubEvidenceReader("owner/repo", "test-token")
        reader._opener = Mock()
        target = "https://productionresultssa.blob.core.windows.net/path?sig=test"
        redirect = HTTPError("https://api.github.com/repos/owner/repo/actions/artifacts/15/zip",
                             302, "Found", {"Location": target}, io.BytesIO())
        reader._opener.open.side_effect = [redirect, Response(b"zip")]
        self.assertEqual(reader.archive(15), b"zip")
        first, second = [call.args[0] for call in reader._opener.open.call_args_list]
        self.assertEqual(first.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(second.full_url, target)
        self.assertIsNone(second.get_header("Authorization"))
        self.assertIsNone(second.get_header("Cookie"))
        self.assertIsNone(second.get_header("X-github-api-version"))

    def test_rejects_foreign_redirect_and_metadata_redirect(self):
        for target in ("http://productionresultssa.blob.core.windows.net/path",
                       "https://productionresultssa.blob.core.windows.net.evil.example/path",
                       "https://user@productionresultssa.blob.core.windows.net/path",
                       "https://productionresultssa.blob.core.windows.net:444/path",
                       "https://evil.example/path"):
            with self.subTest(target=target), self.assertRaises(RuntimeError):
                v.storage_url(target)
        reader = v.GitHubEvidenceReader("owner/repo", "test-token")
        reader._opener = Mock()
        reader._opener.open.side_effect = HTTPError("https://api.github.com", 302, "Found",
            {"Location": "https://productionresultssa.blob.core.windows.net/path"}, io.BytesIO())
        with self.assertRaises(RuntimeError):
            reader.metadata("/actions/runs/13")
        self.assertEqual(reader._opener.open.call_count, 1)

    def test_second_redirect_is_not_followed_and_size_is_bounded(self):
        reader = v.GitHubEvidenceReader("owner/repo", "test-token")
        reader._opener = Mock()
        target = "https://productionresultssa.blob.core.windows.net/path"
        reader._opener.open.side_effect = [HTTPError("https://api.github.com", 302, "Found",
            {"Location": target}, io.BytesIO()), HTTPError(target, 302, "Found",
            {"Location": "https://evil.example"}, io.BytesIO())]
        with self.assertRaises(HTTPError):
            reader.archive(15)
        self.assertEqual(reader._opener.open.call_count, 2)
        reader._opener.open.side_effect = None
        reader._opener.open.return_value = Response(b"x"*(v.MAX_ARCHIVE+1))
        with self.assertRaises(RuntimeError):
            reader.archive(15)

    def test_upload_receipt_exact_and_unique(self):
        v.verify_upload_log(self.log, "heron", 15)
        for raw in (b"", self.log+self.log, self.log.replace(b"15", b"16"),
                    self.log.replace(b"successfully finalized", b"mentioned"),
                    self.log.replace(b"heron.zip", b"heron-101.zip")):
            with self.subTest(raw=raw[:150]), self.assertRaises(RuntimeError):
                v.verify_upload_log(raw, "heron", 15)

    def test_exact_retrieval_and_rerun_fence(self):
        e = self.expected
        repo = dict(id=11, full_name="owner/repo")
        run = dict(id=13, run_attempt=1, head_sha=e["head_sha"],
                   path=".github/workflows/docling-fixture-proof.yml", event="pull_request",
                   status="completed", conclusion="success", repository=repo, head_repository=repo)
        job = dict(id=14, run_id=13, run_attempt=1, head_sha=e["head_sha"],
                   status="completed", conclusion="success")
        archive = b"zip evidence"
        artifact = dict(id=15, expired=False, name="docling-calibration-handoff-heron",
            size_in_bytes=len(archive), digest="sha256:"+hashlib.sha256(archive).hexdigest(),
            workflow_run=dict(id=13, head_sha=e["head_sha"], repository_id=11, head_repository_id=11))
        reviewed = dict(sha=e["head_sha"], tree=dict(sha="d"*40))
        checkout = dict(sha=e["checkout_sha"], tree=dict(sha="d"*40),
                        parents=[dict(sha=e["base_sha"]), dict(sha=e["head_sha"])])
        reader = Mock()
        def sequence(last):
            reader.metadata.side_effect = [run, dict(total_count=1, jobs=[job]),
                                          artifact, reviewed, checkout, last]
        reader.upload_log.return_value = self.log
        reader.archive.return_value = archive
        sequence(run)
        blob, metadata = v.retrieve(e, reader)
        self.assertEqual(blob, archive)
        self.assertEqual(metadata["artifact"], artifact)
        sequence(dict(run, run_attempt=2))
        with self.assertRaisesRegex(RuntimeError, "changed during retrieval"):
            v.retrieve(e, reader)
        sequence(run)
        reader.archive.return_value = b"substituted"
        with self.assertRaisesRegex(RuntimeError, "archive identity mismatch"):
            v.retrieve(e, reader)

    def test_retrieve_verified_bundle_uses_actual_canonical_verifier(self):
        # Only the control-plane transport is simulated. The ZIP, canonical
        # fixture serializer and full archive verifier all execute for real.
        qualification = str(SCRIPT.with_name("docling-qualification"))
        sys.path.insert(0, qualification)
        try:
            from test_calibration_handoff_verification import handoff_fixture, zip_packet
        finally:
            sys.path.remove(qualification)
        expected, metadata, inputs, packet = handoff_fixture()

        def reader_for(blob, supplied):
            evidence = copy.deepcopy(supplied)
            evidence["artifact"].update(
                size_in_bytes=len(blob), digest="sha256:" + hashlib.sha256(blob).hexdigest())
            reader = Mock()
            reader.metadata.side_effect = [
                evidence["run"], dict(total_count=1, jobs=[evidence["job"]]),
                evidence["artifact"], evidence["reviewed_commit"],
                evidence["checkout_commit"], evidence["run"],
            ]
            reader.upload_log.return_value = self.log
            reader.archive.return_value = blob
            return reader

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "verified"
            blob = zip_packet(packet)
            verified, digest = v.retrieve_verified_bundle(
                expected, reader_for(blob, metadata), destination)
            self.assertEqual(verified, inputs)
            self.assertEqual(digest, hashlib.sha256(blob).hexdigest())
            self.assertEqual((destination / "artifact.zip").read_bytes(), blob)
            self.assertEqual(set(p.name for p in destination.iterdir()),
                             {"expected.json", "metadata.json", "artifact.zip"})
            # Recomputed archive digest does not make altered content or an
            # unqualified producer step admissible.
            tampered = copy.deepcopy(packet)
            tampered["handoff"]["inputs"][0]["payload_sha256"] = "0"*64
            failed_step = copy.deepcopy(metadata)
            failed_step["job"]["steps"][1]["conclusion"] = "failure"
            for ordinal, (bad, evidence) in enumerate((
                (zip_packet(tampered), metadata), (blob, failed_step),
                (zip_packet(packet, extra=True), metadata),
            )):
                rejected = Path(tmp) / f"rejected-{ordinal}"
                with self.subTest(case=ordinal), self.assertRaises(RuntimeError):
                    v.retrieve_verified_bundle(expected, reader_for(bad, evidence), rejected)
                self.assertFalse(rejected.exists())

    def test_cli_does_not_report_success_or_publish_when_verification_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            expectation = Path(tmp) / "expectation.json"
            expectation.write_text(json.dumps(self.expected))
            destination = Path(tmp) / "rejected"
            with patch.object(v, "GitHubEvidenceReader"), patch.object(
                v, "retrieve_verified_bundle", side_effect=RuntimeError("private details")
            ), patch.object(sys, "argv", ["retrieve", "--expected", str(expectation),
                                           "--destination", str(destination)]), patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(v.main(), 1)
                self.assertEqual(json.loads(output.getvalue()),
                    {"status": "retrieval_rejected", "execution_authorized": False})
            self.assertFalse(destination.exists())

    def test_invalid_expectation_and_private_output(self):
        for e in (dict(self.expected, run_id=True), dict(self.expected, repository="../repo"),
                  dict(self.expected, head_sha="latest"), dict(self.expected, layout_profile="../x")):
            with self.assertRaises(RuntimeError):
                v.checked_expectation(e)
        with self.assertRaises(RuntimeError):
            v.object_json(b'{"run_id":1,"run_id":2}')
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "evidence"
            v.write_bundle(destination, self.expected, {"test": True}, b"archive")
            self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
            self.assertEqual((destination / "artifact.zip").stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads((destination / "expected.json").read_text()), self.expected)
            with self.assertRaises(FileExistsError):
                v.write_bundle(destination, self.expected, {}, b"replacement")
            self.assertEqual((destination / "artifact.zip").read_bytes(), b"archive")


if __name__ == "__main__":
    unittest.main()
