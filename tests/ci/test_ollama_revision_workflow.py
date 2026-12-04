"""Exercise the actual live workflow shell using synthetic native responses.

No daemon, inference, network or semantic qualification is established here.
The production-image acceptance step remains independently mandatory.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ollama-settings-live-e2e.yml"
SMOKE = ROOT / "scripts/ci/production-first-boot-smoke.sh"
MODEL = "fixture:latest"
CONTAINER = "a" * 64
IMAGE = "sha256:" + "b" * 64
DIGEST = "c" * 64


def inventory(digest=DIGEST):
    return {"models": [{"name": MODEL, "model": MODEL, "digest": digest}]}


def workflow_shell():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Prove production Settings discovery, save and unforced inference\n",
        1,
    )[1]
    return textwrap.dedent(step.split("        run: |\n", 1)[1].split(
        "\n      - name:", 1,
    )[0])


class OllamaRevisionWorkflowTests(unittest.TestCase):
    def test_smoke_transport_diagnostics_emit_only_allowlisted_fields(self):
        # Exercise the exact extraction pipeline used on ordinary chat failure.
        lines = [
            line.strip() for line in SMOKE.read_text(encoding="utf-8").splitlines()
            if "grep -oE 'provider_json_transport_interrupted" in line
        ]
        self.assertEqual(len(lines), 1)
        prefix = 'docker logs "${API_CONTAINER}" 2>&1 | '
        self.assertTrue(lines[0].startswith(prefix))
        pipeline = lines[0][len(prefix):]
        events = [
            "provider_json_transport_interrupted outcome=cancelled "
            f"phase=awaiting_response_headers elapsed_ms={i}.00 wire_elapsed_ms={i}.00"
            for i in range(1, 5)
        ]
        payload = "\n".join([
            "private unrelated message",
            *("private-prefix " + event + " private-suffix" for event in events),
            "provider_json_transport_interrupted outcome=cancelled "
            "phase=private-marker elapsed_ms=1.00 wire_elapsed_ms=1.00",
        ])
        result = subprocess.run(
            ["bash", "-c", pipeline], input=payload, text=True,
            capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.splitlines(), events[-3:])
        self.assertNotIn("private", result.stderr)

    def run_capture(self, before, after, *, smoke_status=0,
                    after_identity=None, before_identity=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").symlink_to(ROOT / "src", target_is_directory=True)
            (root / "bin").mkdir()
            (root / "scripts/ci").mkdir(parents=True)
            for phase, payload in (("before", before), ("after", after)):
                (root / (phase + ".json")).write_text(json.dumps(payload), encoding="utf-8")
            scripts = {
                "bin/docker": """#!/bin/bash
if [[ -f build/ollama-revision-before.json ]]; then
  printf '%s\\n' "$AFTER_IDENTITY"
else
  printf '%s\\n' "$BEFORE_IDENTITY"
fi
""",
                "bin/curl": """#!/bin/bash
if [[ -f build/ollama-revision-before.json ]]; then
  cat after.json
else
  cat before.json
fi
""",
                "scripts/ci/production-first-boot-smoke.sh": """#!/bin/bash
touch smoke-executed
exit "$SMOKE_STATUS"
""",
            }
            for relative, content in scripts.items():
                target = root / relative
                target.write_text(content, encoding="utf-8")
                target.chmod(0o755)
            env = dict(os.environ, PATH=str(root / "bin") + os.pathsep + os.environ["PATH"],
                       OLLAMA_CI_MODEL=MODEL, GITHUB_SHA="d" * 40,
                       BEFORE_IDENTITY=before_identity or f"{CONTAINER} {IMAGE}",
                       AFTER_IDENTITY=after_identity or f"{CONTAINER} {IMAGE}",
                       SMOKE_STATUS=str(smoke_status))
            result = subprocess.run(["bash", "-c", workflow_shell()], cwd=root,
                                    env=env, text=True, capture_output=True, timeout=15)
            reports = {}
            for phase in ("before", "after"):
                report = root / f"build/ollama-revision-{phase}.json"
                if report.exists():
                    reports[phase] = json.loads(report.read_text(encoding="utf-8"))
            return result, reports, (root / "smoke-executed").exists()

    def test_matching_observations_preserve_success_and_sanitize(self):
        payload = inventory("sha256:" + DIGEST.upper())
        payload["models"][0]["private_metadata"] = "private-sentinel"
        result, reports, executed = self.run_capture(payload, inventory())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(executed)
        expected = {
            "scope": "ci_native_inventory_observation_not_execution_attestation",
            "checkout_sha": "d" * 40, "model": MODEL,
            "manifest_sha256": DIGEST, "container_id": CONTAINER,
            "container_image_id": IMAGE,
        }
        self.assertEqual(reports, {"before": expected, "after": expected})
        self.assertNotIn("private-sentinel", result.stdout + result.stderr)

    def test_smoke_failure_is_preserved_with_both_reports(self):
        result, reports, executed = self.run_capture(inventory(), inventory(), smoke_status=23)
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertTrue(executed)
        self.assertEqual(set(reports), {"before", "after"})

    def test_detects_manifest_image_and_container_changes(self):
        for after, identity in (
            (inventory("e" * 64), None),
            (inventory(), f"{CONTAINER} sha256:{'e' * 64}"),
            (inventory(), f"{'e' * 64} {IMAGE}"),
        ):
            with self.subTest(after=after, identity=identity):
                result, reports, executed = self.run_capture(
                    inventory(), after, after_identity=identity,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(executed)
                self.assertEqual(set(reports), {"before", "after"})
                self.assertNotEqual(reports["before"], reports["after"])

    def test_rejects_invalid_initial_inventory_without_running_smoke(self):
        record = inventory()["models"][0]
        for payload in (
            {"error": "failed", **inventory()},
            {"models": []},
            {"models": [record, record]},
            {"models": [record, {**record, "digest": "e" * 64}]},
            {"models": [{**record, "model": "foreign"}]},
            {"models": [{"model": MODEL, "digest": DIGEST}]},
            inventory(None),
            inventory("not-a-digest"),
            {"models": [record, False]},
        ):
            with self.subTest(payload=payload):
                result, reports, executed = self.run_capture(payload, inventory())
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(executed)
                self.assertEqual(reports, {})

    def test_rejects_invalid_final_inventory_after_smoke(self):
        result, reports, executed = self.run_capture(inventory(), inventory(None))
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(executed)
        self.assertEqual(set(reports), {"before"})

    def test_rejects_invalid_container_identity(self):
        result, reports, executed = self.run_capture(
            inventory(), inventory(), before_identity=f"invalid {IMAGE}",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(executed)
        self.assertEqual(reports, {})

    def test_formalization_comparison_is_explicit_and_cannot_replace_baseline(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        smoke = (ROOT / "scripts/ci/production-first-boot-smoke.sh").read_text(encoding="utf-8")
        self.assertIn("formalization_comparison:\n", workflow)
        self.assertIn("type: boolean\n        default: false", workflow)
        self.assertIn("KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF: \"true\"", workflow)
        self.assertIn("inputs.formalization_comparison == true", workflow)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.formalization_comparison == true", workflow)
        self.assertIn("github.event_name == 'pull_request' && github.event.action == 'synchronize'", workflow)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", workflow)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:formalization-comparison')", workflow)
        self.assertNotIn("\n  pull_request_target:", workflow)
        self.assertNotIn("\n      - labeled", workflow)
        self.assertIn("&& 'true' || 'false'", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("Formalization diagnostic requires mandatory Ollama acceptance", smoke)
        self.assertIn("baseline_status=$?", smoke)
        self.assertIn('return "$baseline_status"', smoke)
        self.assertIn("comparison_main; raise SystemExit(comparison_main())", smoke)
        self.assertIn('principal_json="$(validated_live_principal)" || return 1', smoke)
        self.assertEqual(smoke.count("/api/auth/validate-session\")"), 1)

    def test_optional_diagnostic_preserves_baseline_exit_and_only_follows_semantic_failure(self):
        smoke = (ROOT / "scripts/ci/production-first-boot-smoke.sh").read_text(encoding="utf-8")
        helper = smoke.split("  run_mandatory_pair_with_optional_diagnostic() {", 1)[1].split(
            '\n  if [[ "${KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF:-false}" == "true" ]]; then', 1,
        )[0]
        script = """set -euo pipefail
run_baseline_pair() {
  echo baseline
  printf '%s\\n' "$BASELINE_ERROR" >&2
  return "$BASELINE_STATUS"
}
run_formalization_diagnostic() {
  echo diagnostic
  return "$DIAGNOSTIC_STATUS"
}
run_mandatory_pair_with_optional_diagnostic() {""" + helper + """
run_mandatory_pair_with_optional_diagnostic
"""
        terminal = json.dumps({"status": "failed", "error_type": "LiveStrategyProofError",
                               "error_code": "semantic_calibration_failed", "execution_stage": "unclassified"})
        row = {"case_id": "fixture", "suite_version": "fixture_v1", "inventory_sha256": "a" * 64,
               "model_calls": 1, "revision_scope": "matching_installed_and_post_execution_loaded_manifest",
               "provider_contract_status": "valid", "expected": "supported",
               "actual": "insufficient_evidence", "provider_actual": "insufficient_evidence",
               "provider_reported_label": "insufficient_evidence"}
        counts = {"exact_coverage": True, "observed": 1, "missing_cases": 0,
                  "duplicate_observations": 0, "unknown_observations": 0, "correct": 0}
        summary = {"case_count": 1, "version": "fixture_v1", "inventory_sha256": "a" * 64,
                   "effective": counts, "provider": counts}

        def evidence(row_data=row, summary_data=summary):
            return "\n".join((json.dumps({"semantic_calibration": row_data}),
                              json.dumps({"semantic_calibration_summary": summary_data}), terminal))

        semantic = evidence()
        for opt_in, status, message, diagnostic_status, expected in (
            ("false", 23, semantic, 0, False),
            ("true", 23, semantic, 0, True),
            ("true", 23, semantic, 1, True),
            ("true", 23, "ExecutionDeadlineExceeded", 0, False),
            ("true", 23, "private-unknown-error", 0, False),
            ("true", 23, terminal, 0, False),
            ("true", 23, evidence(dict(row, revision_scope="unverified")), 0, False),
            ("true", 23, evidence(dict(row, provider_contract_status="rejected")), 0, False),
            ("true", 23, evidence(dict(row, model_calls=0)), 0, False),
            ("true", 23, evidence(dict(row, provider_actual="unavailable")), 0, False),
            ("true", 23, evidence(summary_data=dict(summary, case_count=2)), 0, False),
            ("true", 23, evidence(summary_data=dict(summary, provider=dict(counts, correct=1))), 0, False),
            ("true", 0, "", 0, False),
        ):
            with self.subTest(opt_in=opt_in, status=status, message=message, diagnostic_status=diagnostic_status):
                env = dict(os.environ, FORMALIZATION_COMPARISON=opt_in,
                           BASELINE_STATUS=str(status), BASELINE_ERROR=message,
                           DIAGNOSTIC_STATUS=str(diagnostic_status), PYTHON_BIN=os.sys.executable)
                result = subprocess.run(["bash", "-c", script], env=env, text=True,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["baseline", "diagnostic"] if expected else ["baseline"])
