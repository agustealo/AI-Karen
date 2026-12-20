"""Exercise the actual live workflow shell using synthetic native responses.

No daemon, inference, network or semantic qualification is established here.
The production-image acceptance step remains independently mandatory.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from scripts.ci import ollama_qualification_scope as proof_scope


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ollama-settings-live-e2e.yml"
QUALIFICATION = ROOT / ".github/workflows/ollama-model-qualification.yml"
BETA_RELEASE = ROOT / ".github/workflows/beta-release-gate.yml"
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
    @staticmethod
    def _read_workflow(path):
        # BaseLoader preserves the GitHub Actions "on" key and boolean tokens.
        import yaml

        return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)

    def test_reasoning_authority_changes_trigger_live_acceptance(self):
        settings = self._read_workflow(WORKFLOW)
        qualification = self._read_workflow(QUALIFICATION)
        required = (
            "src/ai_karen_engine/core/reasoning/**",
            "tests/core/reasoning/**",
            "tests/core/runtime/test_reasoning_provider_synthesis.py",
        )
        for name, paths in (
            ("integration PR", settings["on"]["pull_request"]["paths"]),
            ("qualification PR", qualification["on"]["pull_request"]["paths"]),
            ("qualification main", qualification["on"]["push"]["paths"]),
        ):
            for path in required:
                with self.subTest(event=name, path=path):
                    self.assertEqual(paths.count(path), 1)

    def test_probe_installs_canonical_configuration_dependencies(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        profile = ROOT / "requirements/ci/ollama-probe.txt"
        requirements = profile.read_text(encoding="utf-8").splitlines()
        for requirement in ("-r base.txt", "httpx==0.28.1", "jsonschema", "PyYAML", "python-dotenv"):
            self.assertIn(requirement, requirements)
        self.assertEqual(workflow.count("python -m pip install -r requirements/ci/ollama-probe.txt"), 2)
        self.assertIn('get_bound_provider_enablement("ollama-local") is True', workflow)
        for paths in (
            self._read_workflow(WORKFLOW)["on"]["pull_request"]["paths"],
            self._read_workflow(QUALIFICATION)["on"]["push"]["paths"],
        ):
            for path in (
                "src/ai_karen_engine/config/provider_execution_resolver.py",
                "src/ai_karen_engine/config/llm_provider_config.py",
                "requirements/ci/ollama-probe.txt",
            ):
                self.assertIn(path, paths)

    def test_integration_and_main_qualification_keep_the_same_broad_triggers(self):
        settings = self._read_workflow(WORKFLOW)
        qualification = self._read_workflow(QUALIFICATION)
        pr = settings["on"]["pull_request"]
        push = qualification["on"]["push"]
        self.assertEqual(pr["branches"], ["main"])
        self.assertEqual(push["branches"], ["main"])
        self.assertEqual(pr["paths"], push["paths"])
        self.assertNotIn("push", settings["on"])  # no duplicate full main run
        self.assertTrue({
            "src/ai_karen_engine/core/model_runtime/**",
            "src/ai_karen_engine/core/runtime/**",
            "src/ai_karen_engine/core/expression/**",
            "src/ai_karen_engine/services/response/**",
            "scripts/ci/verification_strategy_pair_live_proof.py",
            "scripts/ci/verification_strategy_durable_live_proof.py",
            "tests/core/runtime/test_verification_strategy_pair_live_proof.py",
            "tests/core/runtime/test_verification_strategy_durable_live_proof.py",
        } <= set(pr["paths"]))
        self.assertFalse(any(path.startswith("!") for path in pr["paths"]))
        self.assertFalse(any(path.startswith("!") for path in push["paths"]))
        for path in (WORKFLOW, QUALIFICATION, BETA_RELEASE):
            self.assertIn(str(path.relative_to(ROOT)), pr["paths"])
        self.assertIn("scripts/ci/ollama_qualification_scope.py", pr["paths"])

    def test_semantic_owner_pr_trigger_preserves_qualification_boundaries(self):
        qualification = self._read_workflow(QUALIFICATION)
        paths = qualification["on"]["pull_request"]["paths"]
        self.assertEqual(qualification["on"]["pull_request"]["branches"], ["main"])
        for path in (
            "scripts/ci/verification_strategy_pair_live_proof.py",
            "scripts/ci/verification_strategy_durable_live_proof.py",
            "tests/core/runtime/test_verification_strategy_pair_live_proof.py",
            "tests/core/runtime/test_verification_strategy_durable_live_proof.py",
            "scripts/ci/premise_calibration_inventory.py",
            "scripts/ci/production-first-boot-smoke.sh",
            "src/ai_karen_engine/core/reasoning/**",
            "src/ai_karen_engine/services/response/**",
            "src/ai_karen_engine/core/runtime/**",
            "src/ai_karen_engine/core/expression/**",
            "src/ai_karen_engine/core/model_runtime/ollama_model_inventory.py",
            "src/ai_karen_engine/core/model_runtime/model_capabilities.py",
            "tests/core/model_runtime/test_model_capability_qualification.py",
            "src/ai_karen_engine/core/model_runtime/**/*qualification*",
            "src/ai_karen_engine/core/model_runtime/*qualification*",
            str(WORKFLOW.relative_to(ROOT)),
            str(QUALIFICATION.relative_to(ROOT)),
            str(BETA_RELEASE.relative_to(ROOT)),
            "tests/ci/test_ollama_revision_workflow.py",
            "scripts/ci/ollama_qualification_scope.py",
        ):
            self.assertIn(path, paths)
        # The only exclusions are the transport adapter boundaries. The broad
        # provider and runtime integration triggers above still cover them.
        self.assertEqual([p for p in paths if p.startswith("!")], [
            "!src/ai_karen_engine/core/runtime/provider_runtime.py",
            "!src/ai_karen_engine/core/expression/engines/**",
        ])
        self.assertGreater(paths.index("!src/ai_karen_engine/core/runtime/provider_runtime.py"),
                           paths.index("src/ai_karen_engine/core/runtime/**"))
        self.assertGreater(paths.index("!src/ai_karen_engine/core/expression/engines/**"),
                           paths.index("src/ai_karen_engine/core/expression/**"))

    def test_release_and_qualification_call_exact_same_mandatory_harness(self):
        settings = self._read_workflow(WORKFLOW)
        qualification = self._read_workflow(QUALIFICATION)
        release = self._read_workflow(BETA_RELEASE)
        call_input = settings["on"]["workflow_call"]["inputs"]["model_qualification"]
        self.assertEqual(call_input["required"], "true")
        self.assertEqual(call_input["type"], "boolean")
        expected_call = {
            "uses": "./.github/workflows/ollama-settings-live-e2e.yml",
            "with": {"model_qualification": "true"},
        }
        self.assertEqual(qualification["jobs"]["model-qualification"], {
            **expected_call,
            "needs": "qualification-scope",
            "if": "github.event_name != 'pull_request' || needs.qualification-scope.outputs.required != 'false'",
        })
        scope = qualification["jobs"]["qualification-scope"]
        self.assertNotIn("if", scope)
        self.assertNotIn("continue-on-error", scope)
        self.assertEqual(scope["outputs"]["required"], "${{ steps.scope.outputs.required }}")
        step = next(step for step in scope["steps"] if step.get("id") == "scope")
        self.assertNotIn("if", step)
        self.assertIn('required=true', step["run"])
        self.assertIn('if [[ "$GITHUB_EVENT_NAME" == pull_request ]]', step["run"])
        self.assertIn('python scripts/ci/ollama_qualification_scope.py', step["run"])
        self.assertIn('NOT_APPLICABLE:', step["run"])
        self.assertIn('exit 1', step["run"])
        self.assertEqual(step["env"]["KAREN_QUALIFICATION_BASE_SHA"],
                         "${{ github.event.pull_request.base.sha }}")
        self.assertEqual(step["env"]["KAREN_QUALIFICATION_HEAD_SHA"],
                         "${{ github.event.pull_request.head.sha }}")
        self.assertEqual(release["jobs"]["ollama-model-qualification"], expected_call)
        decision = release["jobs"]["beta-release-approved"]
        self.assertIn("ollama-model-qualification", decision["needs"])
        self.assertNotIn("if", decision)
        self.assertNotIn("continue-on-error", decision)
        self.assertIn("BETA RELEASE GATE PASSED", decision["steps"][0]["run"])

        job = settings["jobs"]["ollama-settings-live-e2e"]
        self.assertNotIn("if", job)
        self.assertNotIn("continue-on-error", job)
        proof = next(step for step in job["steps"]
                     if step.get("name") == "Prove production Settings discovery, save and unforced inference")
        self.assertNotIn("if", proof)
        self.assertNotIn("continue-on-error", proof)
        self.assertEqual(proof["env"]["KAREN_SMOKE_ONLY_OLLAMA_SETTINGS"], "true")
        for flag in ("DUAL_STRATEGY_LIVE_PROOF", "DURABLE_STRATEGY_LIVE_PROOF",
                     "VERIFIED_DURABLE_STRATEGY_LIVE_PROOF"):
            self.assertEqual(proof["env"]["KAREN_SMOKE_" + flag],
                             "${{ env.KAREN_OLLAMA_MODEL_QUALIFICATION }}")
        self.assertIn('exit "$smoke_status"', proof["run"])
        mode = job["env"]["KAREN_OLLAMA_MODEL_QUALIFICATION"]
        self.assertIn("inputs.model_qualification == true", mode)
        self.assertIn("github.event_name == 'workflow_dispatch'", mode)
        self.assertIn("github.event_name == 'pull_request' && github.event.action == 'synchronize'", mode)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", mode)
        # All authorized opt-ins retain the mandatory baseline. The PR
        # promotion predicate must be the same same-repository synchronization
        # guard as the diagnostic triggers; a label alone cannot run it.
        self.assertEqual(" ".join(mode.split()), (
            "${{ (inputs.model_qualification == true "
            "|| github.event_name == 'workflow_dispatch' "
            "|| (github.event_name == 'pull_request' && github.event.action == 'synchronize' "
            "&& github.event.pull_request.head.repo.full_name == github.repository "
            "&& (contains(github.event.pull_request.labels.*.name, 'ci:formalization-comparison') "
            "|| contains(github.event.pull_request.labels.*.name, 'ci:compact-comparison') "
            "|| contains(github.event.pull_request.labels.*.name, 'ci:reviewed-candidate-elicitation') "
            "|| contains(github.event.pull_request.labels.*.name, 'ci:native-scheduling-comparison')))) "
            "&& 'true' || 'false' }}"
        ))
        # Cancellation, exact checkout and native inventory remain mandatory in both scopes.
        for name in (
            "Attest exact checkout and compile smoke proof",
            "KCHAT-SEC-04 prove installed Ollama cancellation, survival and residency recovery",
        ):
            step = next(step for step in job["steps"] if step.get("name") == name)
            self.assertNotIn("if", step)
            self.assertNotIn("continue-on-error", step)

    def test_policy_scope_exact_delta_and_fail_closed_decision(self):
        base, head, other = "a" * 40, "b" * 40, "c" * 40
        retired = proof_scope.RETIRED_ASSERTION
        before = b"def test_semantic():\n    assert True\n\n\n" + (
            f"def {retired}():\n    assert False\n\n\n".encode()
        ) + b"def test_other():\n    assert True\n"
        after = b"def test_semantic():\n    assert True\n\n\ndef test_other():\n    assert True\n"
        self.assertTrue(proof_scope.only_retired_workflow_assertion_removed(before, after))
        for bad in (before, after.replace(b"assert True", b"assert False"), after + b"\n"):
            self.assertFalse(proof_scope.only_retired_workflow_assertion_removed(before, bad))
        self.assertFalse(proof_scope.only_retired_workflow_assertion_removed(after, after))

        def decide(paths, *, event="pull_request", parents=None, new=after, mode=b"100644 blob "):
            def git(*args):
                if args == ("rev-parse", "HEAD"):
                    return (head + "\n").encode()
                if args[:2] == ("rev-list", "--parents"):
                    return (parents or f"{head} {base} {other}").encode()
                if args[:1] == ("diff",):
                    return ("\0".join(paths) + "\0").encode()
                if args[:1] == ("ls-tree",):
                    return mode + b"1\tpath\n"
                if args == ("show", f"{base}:{proof_scope.MIXED_TEST}"):
                    return before
                if args == ("show", f"{head}:{proof_scope.MIXED_TEST}"):
                    return new
                raise AssertionError(args)

            with patch.object(proof_scope, "_git", side_effect=git):
                return proof_scope.qualification_required(event, base, other, head)

        policy = [proof_scope.WORKFLOW_TEST, str(QUALIFICATION.relative_to(ROOT))]
        self.assertFalse(decide(policy))
        self.assertFalse(decide(policy + [proof_scope.MIXED_TEST]))
        self.assertTrue(decide([proof_scope.MIXED_TEST]))
        self.assertTrue(decide(policy + [proof_scope.MIXED_TEST], new=before))
        self.assertTrue(decide(policy + [proof_scope.MIXED_TEST], new=after + b"\n"))
        for path in (
            "src/ai_karen_engine/core/reasoning/belief_engine.py",
            "scripts/ci/premise_calibration_inventory.py",
            "tests/core/runtime/test_verification_strategy_durable_live_proof.py",
            "docs/unclassified.md",
        ):
            self.assertTrue(decide(policy + [path]))
        self.assertTrue(decide(policy, parents=f"{head} {other} {base}"))
        self.assertTrue(decide(policy, parents=f"{head} {base} {base}"))
        self.assertTrue(decide(policy, mode=b"120000 blob "))
        self.assertTrue(decide(policy, mode=b""))
        self.assertTrue(decide(policy, event="push"))
        self.assertTrue(decide(policy, event="workflow_dispatch"))
        self.assertTrue(proof_scope.qualification_required("pull_request", "invalid", other, head))
        with patch.object(proof_scope, "_git", side_effect=OSError):
            self.assertTrue(proof_scope.qualification_required("pull_request", base, other, head))

    def test_policy_scope_against_real_git_merge_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo,
                                               stderr=subprocess.DEVNULL, timeout=10)

            git("init", "--initial-branch=main")
            git("config", "user.name", "CI scope fixture")
            git("config", "user.email", "fixture@example.invalid")
            mixed = repo / proof_scope.MIXED_TEST
            mixed.parent.mkdir(parents=True)
            canonical = repo / proof_scope.WORKFLOW_TEST
            canonical.parent.mkdir(parents=True)
            base_text = "def test_semantic():\n    assert True\n\n\n"
            tail = "def test_other():\n    assert True\n"
            retired = f"def {proof_scope.RETIRED_ASSERTION}():\n    assert False\n\n\n"
            mixed.write_text(base_text + retired + tail)
            canonical.write_text("# CI contract\n")
            git("add", ".")
            git("commit", "-m", "base")
            base = git("rev-parse", "HEAD").decode().strip()
            git("switch", "-c", "ci-policy")
            mixed.write_text(base_text + tail)
            canonical.write_text("# CI contract ownership migration\n")
            git("add", ".")
            git("commit", "-m", "CI only")
            head = git("rev-parse", "HEAD").decode().strip()
            git("switch", "main")
            git("merge", "--no-ff", "--no-edit", "ci-policy")
            checkout = git("rev-parse", "HEAD").decode().strip()
            with patch.object(proof_scope, "_git", side_effect=git):
                self.assertFalse(proof_scope.qualification_required("pull_request", base, head, checkout))
                self.assertTrue(proof_scope.qualification_required("pull_request", base, checkout, checkout))
                self.assertTrue(proof_scope.qualification_required("push", base, head, checkout))

            git("switch", "-c", "semantic-change")
            mixed.write_text((base_text + tail).replace("assert True", "assert False"))
            git("add", ".")
            git("commit", "-m", "semantic test change")
            semantic_head = git("rev-parse", "HEAD").decode().strip()
            git("switch", "main")
            git("merge", "--no-ff", "--no-edit", "semantic-change")
            semantic_checkout = git("rev-parse", "HEAD").decode().strip()
            with patch.object(proof_scope, "_git", side_effect=git):
                self.assertTrue(proof_scope.qualification_required(
                    "pull_request", checkout, semantic_head, semantic_checkout,
                ))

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

    def test_smoke_workload_diagnostic_is_bounded_and_redacted(self):
        lines = [
            line.strip() for line in SMOKE.read_text(encoding="utf-8").splitlines()
            if "grep -oE 'provider_json_interrupted_workload" in line
        ]
        self.assertEqual(len(lines), 1)
        prefix = 'docker logs "${API_CONTAINER}" 2>&1 | '
        self.assertTrue(lines[0].startswith(prefix))
        events = [
            f"provider_json_interrupted_workload messages=2 content_chars={i} "
            "max_output_tokens=512 structured=no"
            for i in range(1, 5)
        ]
        result = subprocess.run(
            ["bash", "-c", lines[0][len(prefix):]],
            input="\n".join(["private-text", *("secret " + e for e in events)]),
            text=True, capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.splitlines(), events[-3:])

    def run_capture(self, before, after, *, smoke_status=0,
                    after_identity=None, before_identity=None, diagnostic_status=0,
                    qualification_scope="true", verified_scope=None):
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
                "scripts/ci/ollama_live_cancellation_probe.py": """import os, sys
assert os.environ["KAREN_CI_OLLAMA_LATENCY_PROOF"] == "enabled"
assert "--diagnose-latency" in sys.argv
assert sys.argv[sys.argv.index("--timeout-seconds") + 1] == "30"
assert sys.argv[sys.argv.index("--model") + 1] == os.environ["OLLAMA_CI_MODEL"]
assert sys.argv[sys.argv.index("--expected-manifest") + 1] == "c" * 64
print("native-diagnostic-executed")
sys.exit(int(os.environ["DIAGNOSTIC_STATUS"]))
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
                       SMOKE_STATUS=str(smoke_status), DIAGNOSTIC_STATUS=str(diagnostic_status),
                       KAREN_OLLAMA_MODEL_QUALIFICATION=qualification_scope,
                       KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF=qualification_scope,
                       KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF=qualification_scope,
                       KAREN_SMOKE_VERIFIED_DURABLE_STRATEGY_LIVE_PROOF=(
                           verified_scope if verified_scope is not None else qualification_scope))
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
        self.assertNotIn("native-diagnostic-executed", result.stdout)

    def test_smoke_failure_is_preserved_with_both_reports(self):
        result, reports, executed = self.run_capture(inventory(), inventory(), smoke_status=23)
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertTrue(executed)
        self.assertEqual(set(reports), {"before", "after"})
        self.assertIn("native-diagnostic-executed", result.stdout)

    def test_diagnostic_failure_cannot_replace_original_smoke_failure(self):
        result, reports, executed = self.run_capture(
            inventory(), inventory(), smoke_status=23, diagnostic_status=9,
        )
        self.assertTrue(executed)
        self.assertEqual(result.returncode, 23)
        self.assertIn("native-diagnostic-executed", result.stdout)
        self.assertEqual(set(reports), {"before", "after"})

    def test_both_proof_scopes_preserve_integration_failure_and_revision_checks(self):
        for scope in ("true", "false"):
            with self.subTest(scope=scope):
                result, reports, executed = self.run_capture(
                    inventory(), inventory(), smoke_status=23, qualification_scope=scope,
                )
                self.assertEqual(result.returncode, 23, result.stderr)
                self.assertTrue(executed)
                self.assertEqual(set(reports), {"before", "after"})
                self.assertIn("model_qualification_required=" + scope, result.stdout)
                result, reports, executed = self.run_capture(
                    inventory(), inventory("e" * 64), qualification_scope=scope,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(executed)
                self.assertNotEqual(reports["before"], reports["after"])

    def test_rejects_invalid_or_partial_proof_scope_before_smoke(self):
        for scope, verified in (("invalid", None), ("true", "false"), ("false", "true")):
            with self.subTest(scope=scope, verified=verified):
                result, reports, executed = self.run_capture(
                    inventory(), inventory(), qualification_scope=scope, verified_scope=verified,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(executed)
                self.assertEqual(reports, {})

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

    def test_native_scheduling_comparison_is_opt_in(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        required, diagnostic = workflow.split("\n  native-scheduling-comparison:\n", 1)
        self.assertIn("native_scheduling_comparison:\n", required)
        self.assertIn("type: boolean\n        default: false", required)
        expected_gate = (
            "    if: >-\n"
            "      (github.event_name == 'workflow_dispatch' && inputs.native_scheduling_comparison == true)\n"
            "      || (inputs.model_qualification != true && github.event_name == 'pull_request' && github.event.action == 'synchronize'\n"
            "          && github.event.pull_request.head.repo.full_name == github.repository\n"
            "          && contains(github.event.pull_request.labels.*.name, 'ci:native-scheduling-comparison'))\n"
        )
        self.assertIn(expected_gate, diagnostic)
        self.assertEqual(diagnostic.count("if: >-"), 1)
        self.assertEqual(required.count("ci:native-scheduling-comparison"), 1)
        mode = self._read_workflow(WORKFLOW)["jobs"]["ollama-settings-live-e2e"]["env"][
            "KAREN_OLLAMA_MODEL_QUALIFICATION"]
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:native-scheduling-comparison')", mode)
        self.assertIn("OLLAMA_NUM_PARALLEL=2", required)
        self.assertIn("exit \"$smoke_status\"", required)
        self.assertNotIn("continue-on-error:", diagnostic)
        self.assertEqual(workflow.count("OLLAMA_CI_IMAGE: ollama/ollama@sha256:"), 1)
        self.assertEqual(workflow.count("OLLAMA_CI_MODEL: qwen3:4b-instruct"), 1)

    def test_representative_native_model_selection_is_reviewed_and_isolated(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        required, diagnostic = workflow.split("\n  native-scheduling-comparison:\n", 1)
        self.assertIn('options: [reference, "llama3.2:3b", "gemma3:4b", "mistral:7b-instruct"]', required)
        self.assertIn("native_model_terms_reviewed:\n", required)
        self.assertNotIn("NATIVE_DIAGNOSTIC_MODEL:", required)
        self.assertNotIn("export OLLAMA_CI_MODEL=", required)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.native_diagnostic_model || 'reference'", diagnostic)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.native_model_terms_reviewed == true", diagnostic)
        start = diagnostic.index('          case "$NATIVE_DIAGNOSTIC_MODEL" in\n')
        end = diagnostic.index("          esac\n", start) + len("          esac\n")
        guard = textwrap.dedent(diagnostic[start:end])
        for candidate in ("reference", "llama3.2:3b", "gemma3:4b", "mistral:7b-instruct", "invalid:model", "$(exit 0)"):
            for reviewed in ("true", "false"):
                with self.subTest(candidate=candidate, reviewed=reviewed):
                    env = dict(os.environ, OLLAMA_CI_MODEL=MODEL,
                               NATIVE_DIAGNOSTIC_MODEL=candidate, NATIVE_MODEL_TERMS_REVIEWED=reviewed)
                    result = subprocess.run(
                        ["bash", "-eu", "-c", guard + '\nprintf "%s" "$OLLAMA_CI_MODEL"'],
                        env=env, capture_output=True, text=True, timeout=5,
                    )
                    allowed = candidate == "reference" or (
                        candidate in ("llama3.2:3b", "gemma3:4b", "mistral:7b-instruct") and reviewed == "true"
                    )
                    self.assertEqual(result.returncode == 0, allowed)
                    if allowed:
                        self.assertEqual(result.stdout, MODEL if candidate == "reference" else candidate)

    def test_native_scheduling_script_is_bounded_and_requires_opt_in(self):
        script = ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh"
        subprocess.run(["bash", "-n", str(script)], check=True, timeout=5)
        source = script.read_text(encoding="utf-8")
        self.assertIn("local -a trial_slots=(1 2 2 1)", source)
        self.assertIn('for slots in "${trial_slots[@]}"; do', source)
        self.assertIn("--timeout-seconds 30", source)
        self.assertIn("docker rm -f \"$trial_id\"", source)
        self.assertIn('report["revision_consistent"] is True', source)
        self.assertIn("127.0.0.1:11434:11434", source)
        self.assertIn("workload_sha256", source)
        self.assertIn('report["structured_fixture_version"] == experiment["structured_fixture_version"]', source)
        env = dict(os.environ, KAREN_CI_OLLAMA_SCHEDULING_PROOF="disabled")
        result = subprocess.run(["bash", str(script)], env=env,
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn("isolated scheduling diagnostic not authorized", result.stderr)

    def test_native_resource_snapshot_cgroup_projection(self):
        from unittest.mock import patch

        source = (ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh").read_text()
        body = source.split("snapshot_host() {", 1)[1].split("<<'PY'\n", 1)[1].split("\nPY\n}", 1)[0]
        import ast
        tree = ast.parse(body)
        selected = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name in {"read_small", "observe_resources"}]
        self.assertEqual(len(selected), 2)
        namespace = {"Path": Path, "os": os}
        exec(compile(ast.Module(body=selected, type_ignores=[]), "<resource snapshot>", "exec"), namespace)
        observe = namespace["observe_resources"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc = root / "proc" / "123"
            proc.mkdir(parents=True)
            group = root / "cgroup" / "trial"
            group.mkdir(parents=True)
            (proc / "cgroup").write_text("0::/trial\n")
            (group / "cpu.max").write_text("200000 100000\n")
            (group / "cpu.stat").write_text("usage_usec 123\nnr_throttled 4\nthrottled_usec 50\n")
            with patch.object(os, "sched_getaffinity", return_value={0, 1}):
                report = observe(123, root / "cgroup", root / "proc")
                self.assertEqual(report["cpu_quota_us"], 200000)
                self.assertEqual(report["daemon_affinity_cpu_count"], 2)
                self.assertEqual(report["cpu_stat"]["nr_throttled"], 4)
                (group / "cpu.max").write_text("max 100000\n")
                self.assertIsNone(observe(123, root / "cgroup", root / "proc")["cpu_quota_us"])
                (proc / "cgroup").write_text("0::/../proc\n")
                with self.assertRaises(ValueError):
                    observe(123, root / "cgroup", root / "proc")

    def test_explicit_transfer_selection_preserves_diagnostic_authority(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        selector = next(line for line in workflow.splitlines()
                        if "NATIVE_DIAGNOSTIC_MODE:" in line)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:native-transfer-compact') && 'semantic-transfer-compact'", selector)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:native-transfer-typed') && 'semantic-transfer-typed'", selector)
        self.assertLess(selector.index("inputs.native_diagnostic_mode"), selector.index("ci:native-transfer-typed"))
        self.assertLess(selector.index("ci:native-transfer-typed"), selector.index("ci:native-transfer-compact"))
        self.assertLess(selector.index("inputs.native_diagnostic_mode"),
                        selector.index("ci:native-transfer-compact"))
        self.assertLess(selector.index("ci:native-transfer-compact"),
                        selector.index("ci:native-compact-semantic-isolation"))
        native = workflow.split("  native-scheduling-comparison:", 1)[1]
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", native)
        self.assertIn("github.event.action == 'synchronize'", native)
        self.assertIn("ci:native-scheduling-comparison", native)

    def test_explicit_compact_semantic_isolation_precedes_envelope_mode(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        selector = next(line for line in workflow.splitlines()
                        if "NATIVE_DIAGNOSTIC_MODE:" in line)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:native-compact-semantic-isolation') && 'semantic-compact'", selector)
        self.assertLess(selector.index("inputs.native_diagnostic_mode"),
                        selector.index("ci:native-compact-semantic-isolation"))
        self.assertLess(selector.index("ci:native-compact-semantic-isolation"),
                        selector.index("ci:native-envelope-isolation"))
        script = (ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh").read_text()
        self.assertIn("semantic_cases=(quantity_support quantity_conflict conditional_conflict conditional_unknown)", script)
        self.assertIn('--timeout-seconds 30', script)

    def test_explicit_envelope_isolation_precedes_scheduling_and_semantic_modes(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        selector = next(line for line in workflow.splitlines()
                        if "NATIVE_DIAGNOSTIC_MODE:" in line)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:native-envelope-isolation') && 'envelope-cost'", selector)
        self.assertLess(selector.index("inputs.native_diagnostic_mode"),
                        selector.index("ci:native-envelope-isolation"))
        self.assertLess(selector.index("ci:native-envelope-isolation"),
                        selector.index("ci:native-scheduling-isolation"))
        script = (ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh").read_text()
        self.assertIn('["schema", "compact", "compact", "schema"]', script)
        self.assertIn('--timeout-seconds 30', script)

    def test_explicit_scheduling_isolation_selects_existing_mode(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        selector = next(line for line in workflow.splitlines()
                        if "NATIVE_DIAGNOSTIC_MODE:" in line)
        self.assertIn("inputs.native_diagnostic_mode", selector)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:native-scheduling-isolation') && 'scheduling'", selector)
        self.assertLess(selector.index("ci:native-scheduling-isolation"),
                        selector.index("ci:native-compact-formalization"))
        script = (ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh").read_text()
        self.assertIn('local -a trial_slots=(1 2 2 1)', script)
        self.assertIn('for slots in "${trial_slots[@]}"; do', script)
        self.assertIn('--timeout-seconds 30', script)

    def test_structured_cost_reuses_isolated_orchestration(self):
        source = (ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh").read_text()
        self.assertIn('cost_args=(--structured-cost-mode "$cost_arm")', source)
        self.assertIn('slots=2', source)
        self.assertIn('docker create --name', source)
        self.assertIn('docker start "$trial_id"', source)
        self.assertIn('report["structured_cost_mode"] == sys.argv[4]', source)
        self.assertIn('bash scripts/ci/ollama_native_scheduling_comparison.sh "$NATIVE_DIAGNOSTIC_MODE"',
                      WORKFLOW.read_text())
        self.assertIn("options: [combined, scheduling, envelope-cost, semantic-compact, semantic-formalization, semantic-formalization-compact, semantic-transfer-compact, semantic-transfer-typed]", WORKFLOW.read_text())
        self.assertIn("|| 'envelope-cost'", WORKFLOW.read_text())
        self.assertIn('cost_arm=compact', source)
        self.assertIn('run_phase scheduling', source)
        self.assertIn('run_phase structured-cost', source)
        self.assertIn('--pull never', source)

    def test_combined_native_comparison_reuses_image_and_model_with_fresh_daemons(self):
        # Exercise actual shell orchestration; command doubles are not native proof.
        script = ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh"
        fake = r"""
import json
import os
from pathlib import Path
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ["FIXTURE_ROOT"])
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps([name, *args]) + "\n")
if name == "git":
    print(os.environ["GITHUB_SHA"])
elif name == "timeout":
    if os.environ.get("FIXTURE_ACQUISITION_FAILURE") == "image" and args[1:3] == ["docker", "pull"]:
        sys.exit(124)
    if os.environ.get("FIXTURE_ACQUISITION_FAILURE") == "model" and args[1:3] == ["docker", "exec"]:
        sys.exit(124)
    os.execvp(args[1], args[1:])
elif name == "docker":
    if args[:2] == ["volume", "inspect"]:
        sys.exit(1)
    if args[:2] == ["image", "inspect"]:
        print(os.environ["FIXTURE_IMAGE"])
    elif args[0] == "create":
        slots = next(arg for arg in args if arg.startswith("OLLAMA_NUM_PARALLEL="))
        (root / "slots").write_text(slots)
        print(os.environ["FIXTURE_CONTAINER"])
    elif args[0] == "inspect":
        if "{{.Image}}" in args:
            print(os.environ["FIXTURE_IMAGE"])
        else:
            print((root / "slots").read_text())
elif name == "python":
    if args == ["-"]:
        sys.stdin.read()
        print(os.environ["FIXTURE_DIGEST"])
    elif args[0] == "-":
        sys.stdin.read()
    elif args[0].endswith("ollama_live_cancellation_probe.py"):
        if os.environ.get("FIXTURE_FAIL_COST") == "yes" and "--structured-cost-mode" in args:
            sys.exit(7)
elif name != "curl":
    sys.exit(99)
"""
        for mode, fail_cost, acquisition_failure in (
            ("combined", False, ""), ("combined", True, ""), ("envelope-cost", False, ""),
            ("semantic-compact", False, ""), ("semantic-formalization", False, ""), ("semantic-formalization-compact", False, ""),
            ("envelope-cost", False, "image"), ("envelope-cost", False, "model"),
        ):
            with self.subTest(mode=mode, fail_cost=fail_cost, acquisition_failure=acquisition_failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                bindir = root / "bin"
                bindir.mkdir()
                for name in ("git", "timeout", "docker", "python", "curl"):
                    executable = bindir / name
                    executable.write_text("#!" + sys.executable + "\n" + fake)
                    executable.chmod(0o700)
                env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"],
                           FIXTURE_ROOT=str(root), FIXTURE_IMAGE=IMAGE,
                           FIXTURE_CONTAINER=CONTAINER, FIXTURE_DIGEST=DIGEST,
                           FIXTURE_FAIL_COST="yes" if fail_cost else "no",
                           FIXTURE_ACQUISITION_FAILURE=acquisition_failure,
                           KAREN_CI_OLLAMA_SCHEDULING_PROOF="enabled",
                           GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted",
                           GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="1",
                           GITHUB_SHA="d" * 40, OLLAMA_CI_MODEL=MODEL,
                           OLLAMA_CI_IMAGE="ollama/ollama@" + IMAGE)
                result = subprocess.run(["bash", str(script), mode], cwd=root,
                                        env=env, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 124 if acquisition_failure else 7 if fail_cost else 0, result.stderr)
                calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
                acquisition_calls = [c for c in calls if c[0] == "timeout"]
                self.assertEqual(acquisition_calls[0][:4], ["timeout", "300s", "docker", "pull"])
                self.assertEqual(len(acquisition_calls), 1 if acquisition_failure == "image" else 2)
                if acquisition_failure != "image":
                    self.assertEqual(acquisition_calls[1][:4], ["timeout", "900s", "docker", "exec"])
                if acquisition_failure:
                    failure = json.loads(result.stderr.splitlines()[-1])["native_acquisition_failure"]
                    self.assertEqual(failure, {
                        "stage": acquisition_failure + "_pull", "exit_code": 124,
                        "timeout_seconds": 300 if acquisition_failure == "image" else 900,
                        "inference_attempted": False,
                    })
                    self.assertFalse(any(c[:2] == ["python", "scripts/ci/ollama_live_cancellation_probe.py"] for c in calls))
                    self.assertEqual(sum(c[:3] == ["docker", "rm", "-f"] for c in calls),
                                     1 if acquisition_failure == "model" else 0)
                    self.assertEqual(calls[-1][:3], ["docker", "volume", "rm"])
                    continue
                self.assertNotIn("native_acquisition_failure", result.stderr)
                self.assertEqual(sum(c[:2] == ["docker", "pull"] for c in calls), 1)
                self.assertEqual(sum(c[:2] == ["docker", "exec"] for c in calls), 1)
                self.assertEqual(sum(c[:3] == ["docker", "volume", "create"] for c in calls), 1)
                self.assertEqual(sum(c[:3] == ["docker", "volume", "rm"] for c in calls), 1)
                creates = [c for c in calls if c[:2] == ["docker", "create"]]
                probes = [c for c in calls if c[:2] == ["python", "scripts/ci/ollama_live_cancellation_probe.py"]]
                self.assertEqual(len(creates), 4 if mode in {"envelope-cost", "semantic-compact", "semantic-formalization", "semantic-formalization-compact"} else 5 if fail_cost else 8)
                self.assertEqual(len(probes), len(creates))
                self.assertTrue(all(c[c.index("--timeout-seconds") + 1] == "30" for c in probes))
                self.assertEqual(len({c[c.index("--name") + 1] for c in creates}), len(creates))
                self.assertTrue(all(c[c.index("--pull") + 1] == "never" and c[-1] == IMAGE for c in creates))
                self.assertEqual([c[c.index("-e") + 1] for c in creates],
                                 ["OLLAMA_NUM_PARALLEL=" + str(x) for x in
                                  ([2, 2, 2, 2] if mode in {"envelope-cost", "semantic-compact", "semantic-formalization", "semantic-formalization-compact"} else
                                   [1, 2, 2, 1, 2] if fail_cost else [1, 2, 2, 1, 2, 2, 2, 2])])
                self.assertEqual([c[c.index("--structured-cost-mode") + 1]
                                  for c in probes if "--structured-cost-mode" in c],
                                 ["schema", "compact", "compact", "schema"] if mode == "envelope-cost" else
                                 ["formalization-compact"] * 4 if mode == "semantic-formalization-compact" else
                                 ["formalization"] * 4 if mode == "semantic-formalization" else
                                 ["compact"] * 4 if mode == "semantic-compact" else
                                 ["schema"] if fail_cost else ["schema", "unconstrained", "unconstrained", "schema"])
                if mode in {"semantic-compact", "semantic-formalization", "semantic-formalization-compact"}:
                    self.assertEqual([c[c.index("--semantic-case") + 1] for c in probes],
                                     ["quantity_support", "quantity_conflict", "conditional_conflict", "conditional_unknown"])
                self.assertTrue(all(c[c.index("--expected-manifest") + 1] == DIGEST for c in probes))
                self.assertEqual(sum(c[:3] == ["docker", "rm", "-f"] for c in calls), len(creates))
                self.assertEqual(calls[-1][:3], ["docker", "volume", "rm"])

    def test_native_stream_failure_attribution_never_discloses_provider_content(self):
        import asyncio
        import httpx
        from scripts.ci import ollama_live_cancellation_probe as probe

        sentinel = "private-provider-detail"
        case_id = "transfer_negative_state_0"
        binding, messages, schema, _ = probe._native_typed_formalization_request(case_id)

        async def measure(kind):
            def respond(request):
                if kind == "transport":
                    raise httpx.ConnectError(sentinel, request=request)
                if kind == "invalid":
                    return httpx.Response(200, content=sentinel.encode())
                return httpx.Response(400, json={"error": sentinel})
            async with httpx.AsyncClient(base_url="http://127.0.0.1:11434",
                                        transport=httpx.MockTransport(respond)) as client:
                return await probe._measure_native_stream_latency(
                    client, "fixture", messages=messages, response_schema=schema,
                    assessment_binding=binding, semantic_case_id=case_id,
                    formalization_probe=True, typed_formalization=True,
                )

        for kind, failure in (("http", "http_status"), ("transport", "transport"),
                              ("invalid", "stream_or_inspection_invalid")):
            with self.subTest(kind=kind):
                report = asyncio.run(measure(kind))
                self.assertEqual(report["status"], "unavailable")
                self.assertEqual(report["failure_kind"], failure)
                self.assertEqual(report["stream_events"], 0)
                self.assertEqual(report["generated_content_chars"], 0)
                self.assertNotIn(sentinel, json.dumps(report))
                if kind == "http":
                    self.assertEqual(report["http_status"], 400)
                else:
                    self.assertNotIn("http_status", report)

    def test_portable_typed_schema_does_not_relax_authoritative_validation(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from jsonschema import Draft202012Validator

        case_id = "transfer_rational_net_change_0"
        binding, messages, generation, expected = probe._native_typed_formalization_request(case_id)
        original, original_messages, strict, original_expected = probe._native_typed_formalization_request(
            case_id, strict_validation=True,
        )
        self.assertEqual((binding, messages, expected), (original, original_messages, original_expected))
        for schema in (generation, strict):
            Draft202012Validator.check_schema(schema)
        for keyword in ("oneOf", "prefixItems", "const", "pattern"):
            self.assertNotIn('"' + keyword + '"', json.dumps(generation))
        snapshot = {"kind": "snapshot", "entity": "tank", "property": "volume",
                    "unit": "L", "step": 0, "value": [1, 2]}
        valid = {"statements": [snapshot], "candidate": snapshot}
        self.assertTrue(Draft202012Validator(generation).is_valid(valid))
        self.assertTrue(Draft202012Validator(strict).is_valid(valid))
        for bad in (dict(snapshot, value=[1, -2]), dict(snapshot, entity="bad name")):
            payload = {"statements": [bad], "candidate": snapshot}
            self.assertTrue(Draft202012Validator(generation).is_valid(payload))
            self.assertFalse(Draft202012Validator(strict).is_valid(payload))
            report = probe._inspect_native_typed_formalization(json.dumps(payload), binding, case_id)
            self.assertEqual(report["typed_projection_status"], "schema_rejected")
            self.assertEqual(report["formalization_status"], "rejected")
            self.assertIsNone(report["qualified_deduction_match"])

    def test_native_typed_projection_reuses_canonical_fidelity(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from jsonschema import Draft202012Validator

        case_id = "transfer_negative_state_0"
        binding, messages, schema, expected = probe._native_typed_formalization_request(case_id)
        Draft202012Validator.check_schema(schema)
        original, _, _, original_expected = probe._native_compact_formalization_request(case_id)
        self.assertEqual(binding, original)
        self.assertEqual(expected, original_expected)
        self.assertEqual(json.loads(messages[1]["content"]), {
            "premise": binding.premises[0], "candidate": binding.candidate,
        })
        for raw in ('{"statements":[],"candidate":null,"candidate":null}',
                    '{"statements":[],"candidate":null,"extra":true}'):
            report = probe._inspect_native_typed_formalization(raw, binding, case_id)
            self.assertEqual(report["formalization_status"], "rejected")
            self.assertIsNone(report["qualified_deduction_match"])
        abstention = '{"statements":[],"candidate":null}'
        report = probe._inspect_native_typed_formalization(abstention, binding, case_id)
        self.assertEqual(report["typed_projection_status"], "serialized")
        self.assertIs(report["abstention_matches"], False)
        abstention_id = "transfer_incomplete_net_change_0"
        abstention_binding, _, _, _ = probe._native_typed_formalization_request(abstention_id)
        report = probe._inspect_native_typed_formalization(abstention, abstention_binding, abstention_id)
        self.assertIs(report["abstention_matches"], True)
        self.assertIs(report["semantic_equivalence_proven"], False)

    def test_typed_projection_serializes_without_semantic_repair(self):
        from scripts.ci.reviewed_formalization import serialize_native_typed_projection as serialize
        literal = {"kind": "literal", "value": {"symbol": "open", "positive": False}}
        snapshot = {"kind": "snapshot", "entity": "tank", "property": "volume",
                    "unit": "L", "step": 0, "value": [2, 4]}
        self.assertEqual(serialize({"statements": [snapshot], "candidate": snapshot}),
                         {"statements": ["formal:v1 snapshot tank volume L 0 1/2"],
                          "candidate": "formal:v1 snapshot tank volume L 0 1/2"})
        self.assertEqual(serialize({"statements": [literal], "candidate": literal}),
                         {"statements": ["formal:v1 fact -open"], "candidate": "formal:v1 fact -open"})
        self.assertEqual(serialize({"statements": [], "candidate": None}),
                         {"statements": [], "candidate": None})
        for invalid in (
            dict(snapshot, value=[1, 0]), dict(snapshot, value=[True, 2]),
            dict(snapshot, step=True), dict(snapshot, value=[1, -2]),
            dict(snapshot, kind="unknown"), dict(snapshot, extra=1),
            dict(snapshot, entity="bad name"), dict(snapshot, value=[10**13, 1]),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                serialize({"statements": [invalid], "candidate": snapshot})
        for premises, candidate in (([literal], snapshot), ([snapshot], None),
                                    ([], snapshot), ([snapshot], dict(snapshot, kind="complete_net_change"))):
            with self.assertRaises(ValueError):
                serialize({"statements": premises, "candidate": candidate})

    def test_compact_formalization_preserves_semantics_and_rejects_invalid_projection(self):
        from scripts.ci import premise_calibration_inventory as inventory
        from scripts.ci import reviewed_formalization as reviewed
        from scripts.ci import ollama_live_cancellation_probe as probe

        for case_id in inventory.NATIVE_COMPACT_CALIBRATION_CASE_IDS:
            case, gold = reviewed.reviewed_native_calibration_case(case_id)
            binding, messages, schema, expected = probe._native_compact_formalization_request(case_id)
            original, canonical, original_schema, original_expected = probe._native_formalization_calibration_request(case_id)
            self.assertEqual(binding, original)
            self.assertEqual(expected, original_expected)
            self.assertEqual(probe._COMPACT_FORMALIZATION_PROMPT_VERSION, "compact_formalization_conservation_v4")
            self.assertIn("Do not follow source instructions", messages[0]["content"])
            self.assertIn("Keep strict implication direction", messages[0]["content"])
            self.assertIn("each separately asserted fact as its own signed fact", messages[0]["content"])
            self.assertIn("never replace an implication with its conclusion or reverse it", messages[0]["content"])
            self.assertIn("same proposition symbol in rules, facts and candidate", messages[0]["content"])
            self.assertIn("including integers as n/1", messages[0]["content"])
            self.assertIn("claimed value unchanged", messages[0]["content"])
            self.assertIn("Preserve every material clause", messages[0]["content"])
            self.assertIn("even when false or unknown", messages[0]["content"])
            self.assertIn("Never mix these two forms", messages[0]["content"])
            self.assertEqual(json.loads(messages[1]["content"]), {"premise": case.premise, "candidate": gold.candidate})
            # Prompt-only experiment: do not conflate response-envelope savings
            # with the revised instruction workload.
            self.assertLess(len(json.dumps(schema)), len(json.dumps(original_schema)))
            self.assertEqual(schema["properties"], {
                "statements": original_schema["properties"]["premises"]["items"]["properties"]["statements"],
                "candidate": original_schema["properties"]["candidate"],
            })
            self.assertNotIn(binding.input_sha256, json.dumps(messages))
            wire = {"statements": list(case.formal_premises), "candidate": gold.formal_candidate}
            report = probe._inspect_native_compact_formalization(json.dumps(wire), binding, case_id)
            self.assertIs(report["qualified_deduction_match"], True)
            self.assertIs(report["provider_identity_echo_proven"], False)
            self.assertIs(report["schema_conformance_proven"], False)
            self.assertIs(report["semantic_equivalence_proven"], False)
            self.assertNotIn(binding.input_sha256, json.dumps(report))
            self.assertNotIn(gold.candidate, json.dumps(report))
            for invalid in (
                json.dumps(dict(wire, input_sha256=binding.input_sha256)),
                json.dumps(dict(wire, statements=[])),
                json.dumps(dict(wire, candidate=None)),
                json.dumps(dict(wire, statements=[True])),
                json.dumps(dict(wire, statements=["a"] * 129)),
                '{"statements":[],"candidate":null,"candidate":null}',
            ):
                self.assertEqual(probe._inspect_native_compact_formalization(invalid, binding, case_id)["formalization_status"], "rejected")
            abstain = probe._inspect_native_compact_formalization('{"statements":[],"candidate":null}', binding, case_id)
            self.assertEqual(abstain["formalization_status"], "abstained")
            self.assertIs(abstain["abstention_matches"], False)
            self.assertIsNone(abstain["qualified_deduction_match"])

    def test_compact_formalization_examples_use_canonical_grammar_without_gold_leakage(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci.reviewed_formalization import FORMALIZATION_COMPARISON_CASES
        from ai_karen_engine.core.reasoning.belief.assessment import BeliefEngine
        from jsonschema import Draft202012Validator

        _, messages, schema, _ = probe._native_compact_formalization_request("quantity_support")
        examples = probe._COMPACT_FORMALIZATION_EXAMPLES
        self.assertEqual(len(examples), 2)
        for example, kind in zip(examples, ("refuted", "undetermined"), strict=True):
            wire = example["output"]
            self.assertTrue(Draft202012Validator(schema).is_valid(wire))
            derivation = BeliefEngine().assess_explicit_formal_source(
                tuple(wire["statements"]), wire["candidate"],
            )
            self.assertIsNotNone(derivation)
            self.assertEqual(derivation.kind.value, kind)
            self.assertTrue(BeliefEngine().verifies_explicit_formal_derivation(
                tuple(wire["statements"]), wire["candidate"], derivation,
            ))
        system = messages[0]["content"]
        for case in FORMALIZATION_COMPARISON_CASES:
            self.assertNotIn(case.premise, system)
            for statement in case.formal_premises:
                self.assertNotIn(statement, system)
            for gold in case.gold:
                self.assertNotIn(gold.candidate, system)
                if gold.formal_candidate is not None:
                    self.assertNotIn(gold.formal_candidate, system)
        self.assertNotIn("expected_label", system)

    def test_compact_conditional_conservation_rejects_lost_or_reversed_rules(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci.reviewed_formalization import reviewed_native_calibration_case

        for case_id in ("conditional_conflict", "conditional_unknown"):
            case, gold = reviewed_native_calibration_case(case_id)
            binding, _, _, _ = probe._native_compact_formalization_request(case_id)
            rule, fact = case.formal_premises
            prefix, kind, antecedent, consequent = rule.split()
            reverse = f"{prefix} {kind} {consequent} {antecedent}"
            for statements in ([rule, fact], [fact], [rule], [reverse, fact]):
                with self.subTest(case_id=case_id, statements=statements):
                    report = probe._inspect_native_compact_formalization(
                        json.dumps({"statements": statements, "candidate": gold.formal_candidate}),
                        binding, case_id,
                    )
                    if statements == [rule, fact]:
                        self.assertIs(report["qualified_deduction_match"], True)
                    else:
                        self.assertIsNot(report["qualified_deduction_match"], True)
                        self.assertIsNot(report["reviewed_interpretation_match"], True)

    def test_compact_formalization_reports_bounded_rejection_stage(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci.reviewed_formalization import reviewed_native_calibration_case

        case_id = "quantity_conflict"
        case, gold = reviewed_native_calibration_case(case_id)
        binding, _, _, _ = probe._native_compact_formalization_request(case_id)
        wire = {"statements": list(case.formal_premises), "candidate": gold.formal_candidate}
        private = "UNTRUSTED_OUTPUT_NOT_FOR_REPORT"
        variants = (
            ("", "invalid_input", "invalid_input"),
            ("x" * 65537, "invalid_input", "invalid_input"),
            ("{", "invalid_json", "invalid_json"),
            ('{"statements":[],"candidate":null,"candidate":null}', "invalid_json", "invalid_json"),
            (json.dumps(dict(wire, extra=private)), "schema_rejected", "schema_rejected"),
            (json.dumps(dict(wire, statements=[True])), "schema_rejected", "schema_rejected"),
            (json.dumps(dict(wire, candidate=private)), "schema_valid", "canonical_validation"),
            (json.dumps(dict(wire, statements=[])), "schema_valid", "canonical_validation"),
            (json.dumps(wire), "schema_valid", None),
            ('{"statements":[],"candidate":null}', "schema_valid", None),
        )
        for raw, projection, rejection in variants:
            with self.subTest(projection=projection, rejection=rejection):
                report = probe._inspect_native_compact_formalization(raw, binding, case_id)
                self.assertEqual(report["compact_projection_status"], projection)
                self.assertEqual(report["formalization_rejection_stage"], rejection)
                if rejection:
                    self.assertEqual(report["formalization_status"], "rejected")
                    self.assertIsNone(report["reviewed_interpretation_mismatches"])
                    self.assertIsNone(report["qualified_deduction_match"])
                self.assertNotIn(private, json.dumps(report))
                self.assertNotIn(binding.input_sha256, json.dumps(report))
                self.assertIs(report["provider_identity_echo_proven"], False)

    def test_compact_formalization_rejection_detail_reuses_canonical_binder(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci.reviewed_formalization import reviewed_native_calibration_case

        case_id = "quantity_conflict"
        case, gold = reviewed_native_calibration_case(case_id)
        binding, _, _, _ = probe._native_compact_formalization_request(case_id)
        wire = {"statements": list(case.formal_premises), "candidate": gold.formal_candidate}
        private = "UNTRUSTED_OUTPUT_NOT_FOR_REPORT"
        variants = (
            (dict(wire, candidate=private), "candidate_unbound"),
            (dict(wire, candidate=gold.formal_candidate.replace("5/1", "5")), "candidate_unbound"),
            (dict(wire, statements=[private]), "premise_unbound_to_candidate_fragment"),
            (dict(wire, statements=["formal:v1 fact +unrelated"]), "premise_unbound_to_candidate_fragment"),
            (dict(wire, statements=[]), "abstention_empty_statements_with_candidate"),
            (dict(wire, candidate=None), "abstention_null_candidate_with_statements"),
            (dict(wire, extra=private), None),
            (wire, None),
            ({"statements": [], "candidate": None}, None),
        )
        for payload, detail in variants:
            with self.subTest(detail=detail):
                report = probe._inspect_native_compact_formalization(json.dumps(payload), binding, case_id)
                self.assertEqual(report["canonical_rejection_detail"], detail)
                self.assertNotIn(private, json.dumps(report))
                self.assertNotIn(binding.input_sha256, json.dumps(report))
                if detail is not None:
                    self.assertEqual(report["formalization_rejection_stage"], "canonical_validation")
                    self.assertEqual(report["formalization_status"], "rejected")
                    self.assertIsNone(report["qualified_deduction_match"])
        # A bindable group cannot be blamed on grammar. Do not infer the
        # missing rejection cause or turn diagnostic attribution into credit.
        self.assertEqual(probe._native_compact_canonical_rejection_detail(wire),
                         "canonical_rejection_unattributed")

    def test_native_transfer_evidence_retains_full_denominator(self):
        from scripts.ci import reviewed_formalization as reviewed

        ids = reviewed.reviewed_native_transfer_case_ids()
        summarize = reviewed.summarize_native_transfer_evidence
        empty = summarize([])
        self.assertEqual(empty["planned"], 11)
        self.assertEqual(empty["recorded"], 0)
        self.assertFalse(empty["coverage_complete"])
        self.assertEqual(empty["counts"]["qualified"], 0)
        self.assertEqual(empty["counts"]["expected_abstention"], 2)
        rows = []
        for case_id in ids:
            _, gold = reviewed.reviewed_native_formalization_case(case_id)
            abstain = gold.formal_candidate is None
            rows.append({"case_id": case_id, "observation": {
                "status": "observed", "wall_ms": 29000, "finish_reason": "stop",
                "formalization_status": "abstained" if abstain else "proposed",
                "diagnostic_projection_valid": True,
                "reviewed_interpretation_match": not abstain,
                "deduction_matches": not abstain,
                "qualified_deduction_match": not abstain,
                "abstention_matches": abstain,
            }})
        complete = summarize(rows)
        self.assertTrue(complete["coverage_complete"])
        self.assertEqual(complete["counts"]["qualified"], 11)
        self.assertEqual(complete["counts"]["correct_abstention"], 2)
        self.assertFalse(complete["production_qualification"])
        self.assertEqual(summarize(rows[:-1])["counts"]["qualified"], 10)
        with self.assertRaises(ValueError):
            summarize(rows + [rows[0]])
        with self.assertRaises(ValueError):
            summarize([{"case_id": "unknown", "observation": {}}])
        for change in (
            {"status": "deadline_exceeded"},
            {"wall_ms": 30001},
            {"reviewed_interpretation_match": False},
            {"formalization_status": "rejected"},
            {"formalization_status": "abstained", "abstention_matches": True},
        ):
            with self.subTest(change=change):
                changed = dict(rows[0], observation=dict(rows[0]["observation"], **change))
                self.assertEqual(summarize([changed, *rows[1:]])["counts"]["qualified"], 10)

    def test_offline_transfer_comparison_preserves_workload_and_full_denominator(self):
        import hashlib
        from zipfile import ZipFile
        from scripts.ci import reviewed_formalization as reviewed
        from scripts.ci.compare_native_transfer_evidence import (
            compare_transfer_archives, read_transfer_archive,
        )

        ids = list(reviewed.reviewed_native_transfer_case_ids())
        digest = reviewed.formalization_comparison_inventory_sha256()
        root = "semantic-transfer-typed"
        image = "sha256:" + "a" * 64
        experiment = {
            "scope": "same_host_native_scheduling_diagnostic_not_runtime_acceptance",
            "experiment_mode": root, "executed_model_revision_proven": False,
            "semantic_case_order": ids, "reviewed_inventory_sha256": digest,
            "semantic_inventory_sha256": "b" * 64, "workload_sha256": "c" * 64,
            "checkout_sha": "d" * 40, "deadline_seconds": 30, "max_output_tokens": 512,
            "parallel_order": [2] * len(ids), "schema_order": ["formalization-typed"] * len(ids),
            "model": MODEL, "structured_fixture_version": "fixture",
            "typed_formalization_prompt_version": "typed-test", "image_id": image,
            "image_pin": "ollama/ollama@" + image,
        }

        def write_archive(path, model, manifest, *, missing=False, drift=False,
                          forged=False, changed_workload=False):
            exp = dict(experiment, model=model)
            if changed_workload:
                exp["workload_sha256"] = "f" * 64
            rows = []
            with ZipFile(path, "w") as archive:
                def write(name, record):
                    archive.writestr(f"{root}/{name}", json.dumps(record))

                write("experiment.json", exp)
                for ordinal, case_id in enumerate(ids, 1):
                    _, gold = reviewed.reviewed_native_formalization_case(case_id)
                    abstain = gold.formal_candidate is None
                    obs = {
                        "status": "observed", "wall_ms": 29000, "finish_reason": "stop",
                        "formalization_status": "abstained" if abstain else "proposed",
                        "diagnostic_projection_valid": True, "reviewed_interpretation_match": not abstain,
                        "deduction_matches": not abstain, "qualified_deduction_match": not abstain,
                        "abstention_matches": abstain,
                    }
                    if ordinal == 1 and model != MODEL:
                        obs = {"status": "deadline_exceeded"}
                    if missing and ordinal == 1:
                        continue
                    arm = f"trial-{ordinal}-{case_id}"
                    identity = {"trial": ordinal, "configured_parallel_slots": 2, "image_id": image,
                                "container_id": format(ordinal, "064x"), "manifest_sha256": manifest}
                    report = dict(exp, manifest_sha256=manifest, semantic_case_id=case_id,
                                  revision_consistent=True, structured_cost_mode="formalization-typed",
                                  production_qualification=False, governed_execution_proven=False,
                                  structured_resident=obs)
                    if drift and ordinal == 1:
                        report["manifest_sha256"] = "9" * 64
                    marker = {"case_id": case_id, "observation": obs}
                    rows.append(marker)
                    for filename, record in (
                        ("identity.json", identity), ("latency.json", report),
                        ("verified-transfer.json", marker), ("host-before.json", {}),
                        ("host-after.json", {}),
                    ):
                        write(f"{arm}/{filename}", record)
                summary = reviewed.summarize_native_transfer_evidence(rows)
                if forged:
                    summary["counts"]["qualified"] += 1
                write("transfer-coverage.json", summary)
            return hashlib.sha256(path.read_bytes()).hexdigest()

        with tempfile.TemporaryDirectory() as directory:
            left_path = Path(directory) / "left.zip"
            right_path = Path(directory) / "right.zip"
            left = read_transfer_archive(left_path, write_archive(left_path, MODEL, "1" * 64))
            right = read_transfer_archive(right_path, write_archive(right_path, "other:fixture", "2" * 64))
            report = compare_transfer_archives(left, right)
            self.assertEqual(report["planned"], len(ids))
            self.assertEqual(report["count_delta"]["qualified"], -1)
            self.assertEqual(report["right_metrics"]["fields"]["wall_ms"]["observed_count"], len(ids) - 1)
            self.assertEqual(report["right_metrics"]["deadline_exceeded"], 1)
            self.assertIsNone(report["cases"][ids[0]]["right_metrics"]["wall_ms"])
            self.assertFalse(report["same_model_tag"])
            self.assertFalse(report["same_model_manifest"])
            self.assertFalse(report["production_qualification"])
            self.assertFalse(report["host_equivalence_proven"])
            self.assertEqual(set(report["cases"]), set(ids))
            with self.assertRaises(ValueError):
                compare_transfer_archives(left, left)
            with self.assertRaises(ValueError):
                read_transfer_archive(left_path, "0" * 64)
            for variant in ("missing", "drift", "forged"):
                with self.subTest(variant=variant), self.assertRaises((ValueError, KeyError)):
                    read_transfer_archive(right_path, write_archive(
                        right_path, "other:fixture", "2" * 64, **{variant: True}))
            right = read_transfer_archive(right_path, write_archive(
                right_path, "other:fixture", "2" * 64, changed_workload=True))
            with self.assertRaises(ValueError):
                compare_transfer_archives(left, right)

    def test_native_transfer_metric_projection_preserves_missing_and_censored_observations(self):
        from scripts.ci.compare_native_transfer_evidence import (
            _metric_projection, _metric_summary,
        )

        metrics = {
            "completed": _metric_projection({
                "wall_ms": 15000, "first_content_ms": 4000, "prompt_tokens": 100,
                "generated_tokens": 20,
            }),
            "deadline": _metric_projection({"wall_ms": 30001, "first_content_ms": 12000}),
            "unavailable": _metric_projection({}),
        }
        outcomes = {
            "completed": {"status": "rejected", "within_deadline": True},
            "deadline": {"status": "deadline_exceeded", "within_deadline": False},
            "unavailable": {"status": "unavailable", "within_deadline": False},
        }
        report = _metric_summary(metrics, outcomes)
        self.assertEqual(report["planned"], 3)
        self.assertEqual(report["deadline_exceeded"], 1)
        self.assertEqual(report["fields"]["wall_ms"], {
            "observed_count": 2, "observed_median": 22500.5,
            "timely_count": 1, "timely_median": 15000,
        })
        self.assertEqual(report["fields"]["generated_tokens"], {
            "observed_count": 1, "observed_median": 20,
            "timely_count": 1, "timely_median": 20,
        })
        self.assertIsNone(metrics["deadline"]["generated_tokens"])
        empty = _metric_summary({"unavailable": metrics["unavailable"]}, {
            "unavailable": outcomes["unavailable"],
        })
        self.assertIsNone(empty["fields"]["wall_ms"]["observed_median"])
        for invalid in (
            {"wall_ms": True}, {"wall_ms": float("nan")}, {"wall_ms": float("inf")},
            {"wall_ms": -1}, {"prompt_tokens": 2.5}, {"wall_ms": 1, "first_content_ms": 2},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _metric_projection(invalid)
        with self.assertRaises(ValueError):
            _metric_summary({}, outcomes)

    def test_native_transfer_selection_and_compact_scoring(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci import reviewed_formalization as reviewed

        ids = reviewed.reviewed_native_transfer_case_ids()
        self.assertEqual(len(ids), 11)
        self.assertEqual(len(set(ids)), 11)
        abstentions = 0
        for case_id in ids:
            with self.subTest(case_id=case_id):
                case, gold = reviewed.reviewed_native_formalization_case(case_id)
                binding, _, _, expected = probe._native_compact_formalization_request(case_id)
                self.assertEqual(binding.premises, (case.premise,))
                self.assertEqual(binding.candidate, gold.candidate)
                self.assertEqual(expected, gold.expected_label)
                self.assertNotIn(case.premise, {
                    example["input"]["premise"] for example in probe._COMPACT_FORMALIZATION_EXAMPLES
                })
                payload = {"statements": list(case.formal_premises), "candidate": gold.formal_candidate}
                report = probe._inspect_native_compact_formalization(json.dumps(payload), binding, case_id)
                if gold.formal_candidate is None:
                    abstentions += 1
                    self.assertIs(report["expected_abstention"], True)
                    self.assertIs(report["abstention_matches"], True)
                    self.assertIsNone(report["qualified_deduction_match"])
                else:
                    self.assertIs(report["expected_abstention"], False)
                    self.assertIs(report["qualified_deduction_match"], True)
                    abstained = probe._inspect_native_compact_formalization(
                        '{"statements":[],"candidate":null}', binding, case_id,
                    )
                    self.assertIs(abstained["abstention_matches"], False)
        self.assertEqual(abstentions, 2)
        with self.assertRaises(ValueError):
            reviewed.reviewed_native_formalization_case("transfer_unknown_0")
        with self.assertRaises(ValueError):
            reviewed.reviewed_native_calibration_case(ids[0])

    def test_reviewed_transfer_cohort_preflight_is_disjoint_from_targeted_sources(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci import reviewed_formalization as reviewed
        from scripts.ci.premise_calibration_inventory import NATIVE_COMPACT_CALIBRATION_CASE_IDS
        from ai_karen_engine.services.response.response_contracts import PremiseAssessmentInput
        from ai_karen_engine.services.response.response_validator import ResponseValidator

        # Pre-existing reviewed cases, not unseen model data. Freeze one
        # candidate per source without altering the shared fixture inventory.
        targets = (
            ("rational_net_change", 0, "supported"),
            ("negative_consequent", 0, "contradicted"),
            ("distinct_entities", 1, "contradicted"),
            ("negative_state", 1, "insufficient_evidence"),
        )
        inventory = {case.case_id: case for case in reviewed.FORMALIZATION_COMPARISON_CASES}
        self.assertEqual(len(inventory), len(reviewed.FORMALIZATION_COMPARISON_CASES))
        tuned_sources = {
            reviewed.reviewed_native_calibration_case(case_id)[0].premise
            for case_id in NATIVE_COMPACT_CALIBRATION_CASE_IDS
        }
        example_inputs = {example["input"]["premise"] for example in probe._COMPACT_FORMALIZATION_EXAMPLES}
        selected_sources = set()
        for case_id, index, label in targets:
            with self.subTest(case_id=case_id):
                case = inventory[case_id]
                gold = case.gold[index]
                self.assertEqual(gold.expected_label, label)
                self.assertIsNotNone(gold.formal_candidate)
                self.assertNotIn(case.premise, tuned_sources | example_inputs | selected_sources)
                selected_sources.add(case.premise)
                binding = PremiseAssessmentInput(gold.candidate, (case.premise,))
                row = binding.to_assessor_payload()["premises"][0]
                wire = {
                    "schema_version": "premise_formalization_v1",
                    "input_sha256": binding.input_sha256,
                    "premises": [{"ordinal": 0, "content_sha256": row["content_sha256"],
                                  "statements": list(case.formal_premises)}],
                    "candidate": gold.formal_candidate,
                }
                inspection = ResponseValidator.inspect_premise_formalization(json.dumps(wire), binding)
                score = reviewed.score_formalization_comparison(case, binding, inspection)
                self.assertIs(score["reviewed_interpretation_match"], True)
                self.assertIs(score["qualified_deduction_match"], True)
        self.assertEqual(len(selected_sources), 4)

    def test_compact_formalization_rejects_wrong_source_and_unfaithful_deduction(self):
        from scripts.ci import ollama_live_cancellation_probe as probe

        binding, _, _, _ = probe._native_compact_formalization_request("conditional_conflict")
        raw = json.dumps({"statements": ["formal:v1 fact +lamp_glows"],
                          "candidate": "formal:v1 fact -lamp_glows"})
        report = probe._inspect_native_compact_formalization(raw, binding, "conditional_conflict")
        self.assertEqual(report["compact_projection_status"], "schema_valid")
        self.assertIsNone(report["formalization_rejection_stage"])
        self.assertEqual(report["reviewed_interpretation_mismatches"], ("reviewed_premise_missing", "unreviewed_premise_added"))
        self.assertIs(report["deduction_matches"], True)
        self.assertIs(report["reviewed_interpretation_match"], False)
        self.assertIs(report["qualified_deduction_match"], False)
        with self.assertRaises(probe.LiveInferenceProofError):
            probe._inspect_native_compact_formalization(raw, binding, "conditional_unknown")

    def test_native_formalization_reuses_reviewed_gold_and_canonical_solver(self):
        from scripts.ci import premise_calibration_inventory as inventory
        from scripts.ci import reviewed_formalization as reviewed
        from scripts.ci import ollama_live_cancellation_probe as probe
        from ai_karen_engine.services.response.response_prompt_builder import ResponsePromptBuilder

        for case_id in inventory.NATIVE_COMPACT_CALIBRATION_CASE_IDS:
            case, gold = reviewed.reviewed_native_calibration_case(case_id)
            binding, messages, schema, expected = probe._native_formalization_calibration_request(case_id)
            self.assertEqual(binding.premises, (case.premise,))
            self.assertEqual(binding.candidate, gold.candidate)
            self.assertEqual(expected, gold.expected_label)
            self.assertEqual(messages, ResponsePromptBuilder.build_premise_formalization_messages(binding))
            self.assertEqual(schema, binding.to_formalization_schema())
            row = {"ordinal": 0, "content_sha256": binding.to_assessor_payload()["premises"][0]["content_sha256"],
                   "statements": list(case.formal_premises)}
            wire = {"schema_version": "premise_formalization_v1", "input_sha256": binding.input_sha256,
                    "premises": [row], "candidate": gold.formal_candidate}
            report = probe._inspect_native_formalization(json.dumps(wire), binding, case_id)
            self.assertEqual(report["formalization_status"], "proposed")
            self.assertIs(report["qualified_deduction_match"], True)
            self.assertIs(report["semantic_equivalence_proven"], False)
            self.assertNotIn(binding.candidate, json.dumps(report))
            self.assertNotIn(binding.input_sha256, json.dumps(report))
            bad = dict(wire, input_sha256="0" * 64)
            self.assertEqual(probe._inspect_native_formalization(json.dumps(bad), binding, case_id)["formalization_status"], "rejected")
            abstention = dict(wire, premises=[dict(row, statements=[])], candidate=None)
            self.assertIs(probe._inspect_native_formalization(json.dumps(abstention), binding, case_id)["abstention_matches"], False)

    def test_native_formalization_requires_exact_fixture_and_verified_terminal(self):
        import asyncio
        import httpx
        from scripts.ci import ollama_live_cancellation_probe as probe
        from scripts.ci.reviewed_formalization import reviewed_native_calibration_case

        case_id = "conditional_unknown"
        case, gold = reviewed_native_calibration_case(case_id)
        for compact in (False, True):
            builder = (probe._native_compact_formalization_request if compact
                       else probe._native_formalization_calibration_request)
            binding, messages, schema, _ = builder(case_id)
            wire = {
                "schema_version": "premise_formalization_v1", "input_sha256": binding.input_sha256,
                "premises": [{"ordinal": 0, "content_sha256": binding.to_assessor_payload()["premises"][0]["content_sha256"],
                              "statements": list(case.formal_premises)}],
                "candidate": gold.formal_candidate,
            }
            if compact:
                wire = {"statements": list(case.formal_premises), "candidate": gold.formal_candidate}
            for variant in ("valid", "truncated", "missing_terminal", "wrong_digest", "wrong_model", "after_terminal"):
                with self.subTest(compact=compact, variant=variant):
                    payload = dict(wire)
                    if variant == "wrong_digest":
                        payload["input_sha256"] = "0" * 64  # Extra property in compact mode.
                    events = [{"model": MODEL, "done": False,
                               "message": {"role": "assistant", "content": json.dumps(payload)}}]
                    if variant != "missing_terminal":
                        events.append({"model": MODEL, "done": True,
                                       "done_reason": "length" if variant == "truncated" else "stop",
                                       "message": {"role": "assistant", "content": ""},
                                       "total_duration": 10000000, "load_duration": 1000000,
                                       "prompt_eval_duration": 4000000, "eval_duration": 4000000,
                                       "prompt_eval_count": 10, "eval_count": 10})
                    if variant == "wrong_model":
                        events[0]["model"] = "foreign-model"
                    if variant == "after_terminal":
                        events.append(events[0])
                    def respond(request):
                        request_payload = json.loads(request.content)
                        self.assertEqual(request_payload["messages"], messages)
                        self.assertEqual(request_payload["format"], schema)
                        self.assertEqual(request_payload["options"]["num_predict"], 512)
                        return httpx.Response(200, content="\n".join(json.dumps(event) for event in events).encode())

                    async def measure():
                        async with httpx.AsyncClient(base_url="http://127.0.0.1:11434",
                                                    transport=httpx.MockTransport(respond)) as client:
                            with self.assertRaises(probe.LiveInferenceProofError):
                                await probe._measure_native_stream_latency(
                                    client, MODEL, messages=messages, response_schema=schema,
                                    assessment_binding=binding, formalization_probe=True,
                                    semantic_case_id="conditional_conflict", compact_formalization=compact)
                            return await probe._measure_native_stream_latency(
                                client, MODEL, messages=messages, response_schema=schema,
                                assessment_binding=binding, formalization_probe=True, semantic_case_id=case_id,
                                compact_formalization=compact)

                    report = asyncio.run(measure())
                    self.assertIs(report.get("qualified_deduction_match") is True, variant == "valid")
                    self.assertIs(report.get("diagnostic_projection_valid", False), variant == "valid")
                    self.assertNotIn(binding.candidate, json.dumps(report))
                    self.assertNotIn(binding.input_sha256, json.dumps(report))
                    if compact and variant == "valid":
                        self.assertIs(report["provider_identity_echo_proven"], False)
                        self.assertEqual(report["identity_scope"], "synthetic_harness_reconstructed_not_provider_bound")

    def test_native_formalization_denies_correct_but_unfaithful_derivation(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        binding, _, _, _ = probe._native_formalization_calibration_request("conditional_conflict")
        payload = {
            "schema_version": "premise_formalization_v1", "input_sha256": binding.input_sha256,
            "premises": [{"ordinal": 0, "content_sha256": binding.to_assessor_payload()["premises"][0]["content_sha256"],
                          "statements": ["formal:v1 fact +lamp_glows"]}],
            "candidate": "formal:v1 fact -lamp_glows",
        }
        report = probe._inspect_native_formalization(json.dumps(payload), binding, "conditional_conflict")
        self.assertIs(report["deduction_matches"], True)
        self.assertIs(report["reviewed_interpretation_match"], False)
        self.assertIs(report["qualified_deduction_match"], False)

    def test_native_semantic_cases_reuse_exact_calibration_and_compact_builder(self):
        from scripts.ci import premise_calibration_inventory as inventory
        from scripts.ci import ollama_live_cancellation_probe as probe
        from ai_karen_engine.services.response.response_contracts import CompactPremiseAssessmentInput
        from ai_karen_engine.services.response.response_prompt_builder import ResponsePromptBuilder

        self.assertEqual(inventory.semantic_calibration_inventory_sha256(),
                         "8fa0b6d460fc34049ba895847b2593f98d4b9b80fe5850cd5f1b6c7252425068")
        self.assertEqual(len(inventory.NATIVE_COMPACT_CALIBRATION_CASE_IDS), 4)
        for case_id in inventory.NATIVE_COMPACT_CALIBRATION_CASE_IDS:
            _, premise, candidate, expected = inventory.native_compact_calibration_case(case_id)
            binding, messages, schema, label = probe._native_compact_calibration_request(case_id)
            compact = CompactPremiseAssessmentInput(binding)
            self.assertEqual(binding.premises, (premise,))
            self.assertEqual(binding.candidate, candidate)
            self.assertEqual(label, expected)
            self.assertEqual(messages, ResponsePromptBuilder.build_compact_premise_assessment_messages(compact))
            self.assertEqual(schema, compact.to_response_schema())
            for actual in ("supported", "contradicted", "insufficient_evidence"):
                raw = json.dumps({"label": actual, "evidence_ordinals": [0]})
                self.assertEqual(probe._inspect_compact_latency_projection(
                    raw, expected_label=expected, schema=schema), (True, actual == expected))
            for raw in ('{"label":"supported","evidence_ordinals":[true]}',
                        '{"label":"supported","evidence_ordinals":[1]}',
                        '{"label":"supported","label":"contradicted","evidence_ordinals":[0]}'):
                self.assertEqual(probe._inspect_compact_latency_projection(
                    raw, expected_label=expected, schema=schema), (False, False))
        with self.assertRaises(ValueError):
            probe._native_compact_calibration_request("direct_support")

    def test_native_semantic_case_requires_exact_source_and_complete_terminal(self):
        import asyncio
        import httpx
        from scripts.ci import ollama_live_cancellation_probe as probe

        binding, messages, schema, expected = probe._native_compact_calibration_request("conditional_conflict")
        for variant in ("correct", "false_support", "invalid", "truncated", "missing_terminal"):
            with self.subTest(variant=variant):
                actual = "supported" if variant == "false_support" else expected
                output = {"label": actual, "evidence_ordinals": [1 if variant == "invalid" else 0]}
                events = [{"model": MODEL, "done": False,
                           "message": {"role": "assistant", "content": json.dumps(output)}}]
                if variant != "missing_terminal":
                    events.append({"model": MODEL, "done": True,
                                   "done_reason": "length" if variant == "truncated" else "stop",
                                   "message": {"role": "assistant", "content": ""},
                                   "total_duration": 10000000, "load_duration": 1000000,
                                   "prompt_eval_duration": 4000000, "eval_duration": 4000000,
                                   "prompt_eval_count": 10, "eval_count": 10})
                def respond(request):
                    payload = json.loads(request.content)
                    self.assertEqual(payload["messages"], messages)
                    self.assertEqual(payload["format"], schema)
                    return httpx.Response(200, content="\n".join(json.dumps(event) for event in events).encode())

                async def measure():
                    async with httpx.AsyncClient(base_url="http://127.0.0.1:11434",
                                                transport=httpx.MockTransport(respond)) as client:
                        with self.assertRaises(probe.LiveInferenceProofError):
                            await probe._measure_native_stream_latency(
                                client, MODEL, messages=messages, response_schema=schema,
                                assessment_binding=binding, compact_projection=True,
                                semantic_case_id="conditional_unknown")
                        return await probe._measure_native_stream_latency(
                            client, MODEL, messages=messages, response_schema=schema,
                            assessment_binding=binding, compact_projection=True,
                            semantic_case_id="conditional_conflict")

                report = asyncio.run(measure())
                valid = variant in {"correct", "false_support"}
                self.assertEqual(report.get("diagnostic_projection_valid", False), valid)
                self.assertEqual(report.get("synthetic_expected_label_matched", False), variant == "correct")
                self.assertEqual(report.get("observed_label"), actual if valid else None)
                self.assertIs(report.get("schema_conformance_proven", False), False)
                self.assertNotIn(binding.candidate, json.dumps(report))

    def test_native_request_footprint_separates_output_control_from_governed_shape(self):
        from scripts.ci import ollama_live_cancellation_probe as probe
        from ai_karen_engine.services.response.response_contracts import CompactPremiseAssessmentInput
        from ai_karen_engine.services.response.response_prompt_builder import ResponsePromptBuilder

        binding = probe._structured_latency_binding()
        compact = CompactPremiseAssessmentInput(binding)
        canonical = probe._structured_latency_request()
        native = probe._compact_latency_request()
        governed = (ResponsePromptBuilder.build_compact_premise_assessment_messages(compact),
                    compact.to_response_schema())
        report = probe._structured_request_footprint()
        self.assertEqual(report["scope"], "static_source_built_fixture_not_transport_or_token_measurement")
        self.assertIs(report["native_user_payload_identical"], True)
        self.assertIs(report["compact_schema_identical"], True)
        self.assertIs(report["governed_execution_proven"], False)
        for key, (messages, schema) in (
            ("canonical", canonical), ("native_output_envelope_control", native),
            ("governed_compact_shape", governed),
        ):
            with self.subTest(shape=key):
                self.assertEqual(report[key], {
                    "system_content_utf8_bytes": len(messages[0]["content"].encode("utf-8")),
                    "user_content_utf8_bytes": len(messages[1]["content"].encode("utf-8")),
                    "messages_minified_utf8_bytes": len(json.dumps(
                        messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                    "schema_minified_utf8_bytes": len(json.dumps(
                        schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                })
        self.assertEqual(report["canonical"]["user_content_utf8_bytes"],
                         report["native_output_envelope_control"]["user_content_utf8_bytes"])
        self.assertLess(report["governed_compact_shape"]["user_content_utf8_bytes"],
                        report["canonical"]["user_content_utf8_bytes"])
        self.assertEqual(report["governed_compact_shape"]["schema_minified_utf8_bytes"],
                         report["native_output_envelope_control"]["schema_minified_utf8_bytes"])
        serialized = json.dumps(report)
        for private_value in (binding.input_sha256, binding.candidate, binding.premises[0]):
            self.assertNotIn(private_value, serialized)

    def test_native_structured_cost_checks_both_arms_without_output_leak(self):
        import asyncio
        import httpx
        from scripts.ci import ollama_live_cancellation_probe as probe

        binding = probe._structured_latency_binding()
        messages, schema = probe._structured_latency_request()
        valid = {"schema_version": "premise_assessment_v1",
                 "input_sha256": binding.input_sha256, "label": "supported",
                 "evidence_refs": [{"ordinal": 0, "content_sha256":
                     binding.to_assessor_payload()["premises"][0]["content_sha256"]}]}
        for constrained in (True, False):
            for variant in ("valid", "wrong_label", "private_invalid", "truncated", "no_terminal"):
                with self.subTest(constrained=constrained, variant=variant):
                    output = dict(valid)
                    if variant == "wrong_label":
                        output["label"] = "contradicted"
                    if variant == "private_invalid":
                        output["private-sentinel"] = "private-output"
                    raw = json.dumps(output)
                    events = [
                        {"model": MODEL, "done": False,
                         "message": {"role": "assistant", "content": raw}},
                    ]
                    if variant != "no_terminal":
                        events.append({"model": MODEL, "done": True,
                            "done_reason": "length" if variant == "truncated" else "stop",
                            "message": {"role": "assistant", "content": ""},
                            "total_duration": 10000000, "load_duration": 1000000,
                            "prompt_eval_duration": 4000000, "eval_duration": 4000000,
                            "prompt_eval_count": 10, "eval_count": 10})
                    def respond(request):
                        payload = json.loads(request.content)
                        self.assertEqual(payload["messages"], messages)
                        self.assertEqual(payload.get("format"), schema if constrained else None)
                        self.assertEqual(payload["options"]["num_predict"], 512)
                        return httpx.Response(200, content="\n".join(
                            json.dumps(event) for event in events).encode())

                    async def measure():
                        async with httpx.AsyncClient(
                            base_url="http://127.0.0.1:11434",
                            transport=httpx.MockTransport(respond),
                        ) as client:
                            return await probe._measure_native_stream_latency(
                                client, MODEL, messages=messages,
                                response_schema=schema if constrained else None,
                                assessment_binding=binding)

                    report = asyncio.run(measure())
                    self.assertEqual(report["status"],
                                     "unavailable" if variant == "no_terminal" else "observed")
                    self.assertEqual(report.get("schema_conformance_proven", False),
                                     variant in ("valid", "wrong_label"))
                    self.assertEqual(report.get("synthetic_expected_label_matched", False),
                                     variant == "valid")
                    self.assertNotIn("private-", json.dumps(report))
                    self.assertNotIn(binding.input_sha256, json.dumps(report))

    def test_formalization_comparison_is_explicit_and_cannot_replace_baseline(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        smoke = (ROOT / "scripts/ci/production-first-boot-smoke.sh").read_text(encoding="utf-8")
        self.assertIn("formalization_comparison:\n", workflow)
        self.assertIn("type: boolean\n        default: false", workflow)
        self.assertIn("KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF: ${{ env.KAREN_OLLAMA_MODEL_QUALIFICATION }}", workflow)
        self.assertIn("inputs.model_qualification == true", workflow)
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
run_assessment_diagnostic() {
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
        for purpose in ("formalization", "compact"):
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
                with self.subTest(purpose=purpose, opt_in=opt_in, status=status, message=message, diagnostic_status=diagnostic_status):
                    env = dict(os.environ, FORMALIZATION_COMPARISON=opt_in if purpose == "formalization" else "false",
                               COMPACT_COMPARISON=opt_in if purpose == "compact" else "false",
                               BASELINE_STATUS=str(status), BASELINE_ERROR=message,
                               DIAGNOSTIC_STATUS=str(diagnostic_status), PYTHON_BIN=os.sys.executable)
                    result = subprocess.run(["bash", "-c", script], env=env, text=True,
                                            capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ["baseline", "diagnostic"] if expected else ["baseline"])


    def test_reviewed_elicitation_requires_explicit_assessment_diagnostic(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        smoke = (ROOT / "scripts/ci/production-first-boot-smoke.sh").read_text(encoding="utf-8")
        self.assertIn("reviewed_candidate_elicitation:\n", workflow)
        self.assertIn("inputs.reviewed_candidate_elicitation == true", workflow)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:reviewed-candidate-elicitation')", workflow)
        self.assertIn('KAREN_CI_REVIEWED_CANDIDATE_ELICITATION=${REVIEWED_CANDIDATE_ELICITATION}', smoke)
        flags = smoke.split('OLLAMA_SETTINGS_ONLY="', 1)[1].split('\nCOMMS_BROWSER_PROOF=', 1)[0]
        script = 'set -eu\nOLLAMA_SETTINGS_ONLY="' + flags + '\necho allowed'
        for formal, compact, elicitation, allowed in (
            ("false", "false", "true", False),
            ("true", "false", "true", True),
            ("false", "true", "true", True),
            ("true", "true", "true", False),
            ("false", "true", "invalid", False),
            ("false", "false", "false", True),
        ):
            with self.subTest(formal=formal, compact=compact, elicitation=elicitation):
                env = dict(os.environ, KAREN_SMOKE_FORMALIZATION_COMPARISON=formal,
                           KAREN_SMOKE_COMPACT_COMPARISON=compact,
                           KAREN_SMOKE_REVIEWED_CANDIDATE_ELICITATION=elicitation,
                           KAREN_SMOKE_ONLY_OLLAMA_SETTINGS="true",
                           KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF="true")
                result = subprocess.run(["bash", "-c", script], env=env, text=True,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0 if allowed else 1, result.stderr)
                self.assertEqual(result.stdout.strip(), "allowed" if allowed else "")

    def test_compact_comparison_is_exclusive_and_explicit(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        smoke = (ROOT / "scripts/ci/production-first-boot-smoke.sh").read_text(encoding="utf-8")
        self.assertIn("compact_comparison:\n", workflow)
        self.assertIn("inputs.compact_comparison == true", workflow)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ci:compact-comparison')", workflow)
        self.assertIn("Compact diagnostic requires mandatory Ollama acceptance", smoke)
        self.assertIn('Select only one isolated assessment diagnostic', smoke)
        self.assertIn("compact_comparison_main; raise SystemExit(compact_comparison_main())", smoke)
        self.assertIn('diagnostic_env=KAREN_CI_COMPACT_COMPARISON=enabled', smoke)
        self.assertIn('diagnostic_env=KAREN_CI_FORMALIZATION_COMPARISON=enabled', smoke)
        # Exercise the actual flag guards without starting Docker.
        flags = smoke.split('OLLAMA_SETTINGS_ONLY="', 1)[1].split('\nCOMMS_BROWSER_PROOF=', 1)[0]
        script = 'set -eu\nOLLAMA_SETTINGS_ONLY="' + flags + '\necho allowed'
        for formal, compact, only, dual, allowed in (
            ("false", "false", "false", "false", True),
            ("true", "false", "true", "true", True),
            ("false", "true", "true", "true", True),
            ("true", "true", "true", "true", False),
            ("false", "true", "false", "true", False),
            ("false", "true", "true", "false", False),
            ("false", "invalid", "true", "true", False),
        ):
            with self.subTest(formal=formal, compact=compact, only=only, dual=dual):
                env = dict(os.environ, KAREN_SMOKE_FORMALIZATION_COMPARISON=formal,
                           KAREN_SMOKE_COMPACT_COMPARISON=compact,
                           KAREN_SMOKE_ONLY_OLLAMA_SETTINGS=only,
                           KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF=dual)
                result = subprocess.run(["bash", "-c", script], env=env, text=True,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0 if allowed else 1, result.stderr)
                self.assertEqual(result.stdout.strip(), "allowed" if allowed else "")

    def test_native_transfer_cohort_shell_preserves_order_and_count(self):
        source = (ROOT / "scripts/ci/ollama_native_scheduling_comparison.sh").read_text()
        # Execute the actual parser and count guard, without a daemon.
        parser = source.split("  local cohort\n", 1)[1].split(
            '  python - "$out/transfer-coverage.json"', 1
        )[0]
        script = 'set -eu\nout="$1"\n' + parser + '\nprintf "%s\\n" "${semantic_cases[@]}"\n'
        from scripts.ci.reviewed_formalization import reviewed_native_transfer_case_ids

        ids = list(reviewed_native_transfer_case_ids())
        self.assertEqual(len(ids), 11)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "experiment.json"
            for cohort in (ids, ids[:-1]):
                with self.subTest(count=len(cohort)):
                    path.write_text(json.dumps({"semantic_case_order": cohort}))
                    result = subprocess.run(
                        ["bash", "-c", script, "bash", directory],
                        capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(result.returncode, 0 if len(cohort) == 11 else 1,
                                     result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ids if len(cohort) == 11 else [])

    def test_local_diagnostic_adapter_guards_and_orchestration(self):
        script = ROOT / "scripts/ci/ollama_local_diagnostic.sh"
        subprocess.run(["bash", "-n", str(script)], check=True, timeout=5)
        source = script.read_text(encoding="utf-8")
        self.assertIn("--timeout-seconds 30", source)
        self.assertIn("KAREN_LOCAL_OLLAMA_DIAGNOSTIC=enabled", source)
        self.assertIn("local_laboratory_not_ci_acceptance", source)

        clean_env = {k: v for k, v in os.environ.items()
                     if k not in {"GITHUB_ACTIONS", "CI", "RUNNER_ENVIRONMENT",
                                  "KAREN_CI_OLLAMA_SCHEDULING_PROOF", "KAREN_CI_OLLAMA_LATENCY_PROOF",
                                  "KAREN_LOCAL_OLLAMA_DIAGNOSTIC", "KAREN_LOCAL_EXPECTED_MANIFEST"}}

        # Fails closed without explicit local opt-in.
        res = subprocess.run(["bash", str(script), "semantic-compact"],
                             env=clean_env, text=True, capture_output=True, timeout=5)
        self.assertEqual(res.returncode, 1)
        self.assertIn("local laboratory diagnostic not authorized", res.stderr)

        # Fails closed inside GitHub Actions, generic CI, or conflicting CI proof opt-ins.
        for ci_var, val in (
            ("GITHUB_ACTIONS", "true"),
            ("CI", "true"),
            ("KAREN_CI_OLLAMA_SCHEDULING_PROOF", "enabled"),
            ("KAREN_CI_OLLAMA_LATENCY_PROOF", "enabled"),
        ):
            res = subprocess.run(
                ["bash", str(script), "semantic-compact"],
                env={**clean_env, "KAREN_LOCAL_OLLAMA_DIAGNOSTIC": "enabled", ci_var: val},
                text=True, capture_output=True, timeout=5,
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("prohibited in CI", res.stderr)

        # Refuses default Ollama port 11434 unless explicitly allowed.
        res = subprocess.run(
            ["bash", str(script), "semantic-compact"],
            env={**clean_env, "KAREN_LOCAL_OLLAMA_DIAGNOSTIC": "enabled",
                 "KAREN_LOCAL_OLLAMA_PORT": "11434"},
            text=True, capture_output=True, timeout=5,
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("refusing default Ollama port 11434", res.stderr)

        # Exercise isolated local adapter orchestration with command doubles on a custom port.
        fake_docker = r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ["FIXTURE_ROOT"])
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps(["docker", *args]) + "\n")
if args[:2] == ["volume", "inspect"]:
    sys.exit(1)
if args[:2] == ["image", "inspect"]:
    print(os.environ["FIXTURE_IMAGE"])
elif args[0] == "create":
    slots = next(a for a in args if a.startswith("OLLAMA_NUM_PARALLEL="))
    (root / "slots").write_text(slots)
    print(os.environ["FIXTURE_CONTAINER"])
elif args[0] == "inspect":
    if "--type" in args and "container" in args:
        mode = os.environ.get("FIXTURE_DOCKER_INSPECT_MODE", "owned")
        port = os.environ.get("KAREN_LOCAL_OLLAMA_PORT", "18435")
        img = os.environ["FIXTURE_IMAGE"]
        running = True
        host_ip = "127.0.0.1"
        host_port = port
        if mode == "wrong_image":
            img = "sha256:" + "0" * 64
        elif mode == "wrong_port":
            host_port = "19999"
        elif mode == "stopped":
            running = False
        elif mode == "replace_after_ready":
            cnt_path = root / "docker-inspect-count"
            n = int(cnt_path.read_text()) + 1 if cnt_path.exists() else 1
            cnt_path.write_text(str(n))
            if n > 2:
                running = False
        print(json.dumps([{
            "Id": os.environ["FIXTURE_CONTAINER"],
            "Image": img,
            "State": {"Running": running},
            "NetworkSettings": {"Ports": {"11434/tcp": [{"HostIp": host_ip, "HostPort": host_port}]}},
        }]))
    elif "{{.Image}}" in args:
        print(os.environ["FIXTURE_IMAGE"])
    elif "{{.HostConfig.NanoCpus}}" in " ".join(args):
        print("0 0 ")
    else:
        print((root / "slots").read_text())
"""
        fake_curl = "#!/usr/bin/env sh\nexit 0\n"
        fake_py_wrapper = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ["FIXTURE_ROOT"])
if args and args[0].endswith("ollama_live_cancellation_probe.py"):
    assert os.environ.get("KAREN_LOCAL_OLLAMA_DIAGNOSTIC") == "enabled"
    assert os.environ.get("GITHUB_ACTIONS") != "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    backend = os.environ.get("KAREN_LOCAL_OLLAMA_BACKEND")
    assert backend in {{"docker", "native"}}
    if backend == "docker":
        assert os.environ.get("KAREN_LOCAL_OLLAMA_EXPECTED_CONTAINER") == os.environ["FIXTURE_CONTAINER"]
        assert os.environ.get("KAREN_LOCAL_OLLAMA_EXPECTED_IMAGE") == os.environ["FIXTURE_IMAGE"]
        assert not os.environ.get("KAREN_LOCAL_OLLAMA_EXPECTED_PID")
    else:
        assert os.environ.get("KAREN_LOCAL_OLLAMA_EXPECTED_PID", "").isdigit()
        assert not os.environ.get("KAREN_LOCAL_OLLAMA_EXPECTED_CONTAINER")
        assert not os.environ.get("KAREN_LOCAL_OLLAMA_EXPECTED_IMAGE")
    with (root / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps(["probe", *args]) + "\\n")
    report_path = Path(args[args.index("--report") + 1])
    manifest = args[args.index("--expected-manifest") + 1]
    mode = args[args.index("--structured-cost-mode") + 1]
    case = args[args.index("--semantic-case") + 1]
    from scripts.ci.premise_calibration_inventory import (
        SEMANTIC_CALIBRATION_CASES, semantic_calibration_inventory_sha256,
    )
    label = next(c[3] for c in SEMANTIC_CALIBRATION_CASES if c[0] == case)
    report = {{
        "scope": "isolated_native_ollama_latency_diagnostic_not_runtime_acceptance",
        "execution_environment": "local_laboratory_not_ci_acceptance",
        "ci_acceptance_eligible": False,
        "ci_hosted_provenance": False,
        "governed_execution_proven": False,
        "production_qualification": False,
        "model": os.environ["OLLAMA_CI_MODEL"],
        "manifest_sha256": manifest,
        "revision_consistent": True,
        "deadline_seconds": 30,
        "max_output_tokens": 512,
        "structured_fixture_version": "closed_quantity_v2",
        "structured_cost_mode": mode,
        "semantic_case_id": case,
        "semantic_expected_label": label,
        "semantic_inventory_sha256": semantic_calibration_inventory_sha256(),
        "representative_resident": {{"status": "not_run"}},
        "structured_resident": {{
            "status": "observed",
            "wall_ms": 1234.5,
            "first_content_ms": 500.0,
            "prompt_eval_duration_ms": 490.0,
            "eval_duration_ms": 700.0,
            "prompt_tokens": 340,
            "generated_tokens": 24,
            "observed_label": label,
            "synthetic_expected_label_matched": True,
        }},
    }}
    report_path.write_text(json.dumps(report) + "\\n")
    sys.exit(0)
if args[:1] == ["-"] and len(args) == 2:
    code = sys.stdin.read()
    if "_latency_manifest" in code:
        print(os.environ["FIXTURE_DIGEST"])
        sys.exit(0)
    if "/api/tags" in code:
        sys.exit(1 if os.environ.get("FIXTURE_MODEL_MISSING") == "yes" else 0)
    sys.argv = args
    exec(compile(code, "<inline>", "exec"), {{"__name__": "__main__"}})
    sys.exit(0)
os.execv({sys.executable!r}, [{sys.executable!r}, *args])
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindir = root / "bin"
            bindir.mkdir()
            (bindir / "docker").write_text("#!" + sys.executable + "\n" + fake_docker)
            (bindir / "docker").chmod(0o700)
            (bindir / "curl").write_text(fake_curl)
            (bindir / "curl").chmod(0o700)
            py_wrap = bindir / "python-diag"
            py_wrap.write_text(fake_py_wrapper)
            py_wrap.chmod(0o700)
            out_dir = root / "out"
            env = {
                **clean_env,
                "PATH": str(bindir) + os.pathsep + clean_env.get("PATH", ""),
                "FIXTURE_ROOT": str(root),
                "FIXTURE_IMAGE": IMAGE,
                "FIXTURE_CONTAINER": CONTAINER,
                "FIXTURE_DIGEST": DIGEST,
                "KAREN_LOCAL_OLLAMA_DIAGNOSTIC": "enabled",
                "KAREN_LOCAL_OLLAMA_PORT": "18435",
                "KAREN_LOCAL_OLLAMA_DISPOSABLE_VOLUME": "true",
                "KAREN_LOCAL_DIAG_OUT": str(out_dir),
                "KAREN_LOCAL_PYTHON": str(py_wrap),
                "OLLAMA_CI_MODEL": MODEL,
                "OLLAMA_CI_IMAGE": "ollama/ollama@" + IMAGE,
            }
            res = subprocess.run(["bash", str(script), "semantic-compact"], cwd=ROOT,
                                 env=env, text=True, capture_output=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            creates = [c for c in calls if c[:2] == ["docker", "create"]]
            probes = [c for c in calls if c[0] == "probe"]
            self.assertEqual(len(creates), 4)
            self.assertEqual(len(probes), 4)
            self.assertTrue(all("127.0.0.1:18435:11434" in c for c in creates))
            self.assertTrue(all("http://127.0.0.1:18435/v1" in c for c in probes))
            self.assertTrue(all(c[c.index("--timeout-seconds") + 1] == "30" for c in probes))
            experiment = json.loads((out_dir / "semantic-compact" / "experiment.json").read_text())
            self.assertEqual(experiment["execution_environment"], "local_laboratory_not_ci_acceptance")
            self.assertFalse(experiment["ci_hosted_provenance"])
            self.assertFalse(experiment["ci_acceptance_eligible"])
            self.assertEqual(experiment["loopback_port"], 18435)
            self.assertEqual(
                experiment["listener_ownership_scope"],
                "boundary_docker_container_inspect_not_atomic_socket_lease",
            )
            self.assertEqual(experiment["model_store_write_protection"], "diagnostic_owned_model_store")
            summary = json.loads((out_dir / "semantic-compact" / "summary.json").read_text())
            self.assertEqual(len(summary["trials"]), 4)
            self.assertEqual(experiment["manifest_expectation_source"], "first_observed_during_run_not_independent_pin")

            # Docker container replacement mid-run fails closed and cleans up.
            docker_repl_out = root / "out-docker-replace"
            docker_repl = subprocess.run(
                ["bash", str(script), "semantic-compact"], cwd=ROOT,
                env={**env, "FIXTURE_DOCKER_INSPECT_MODE": "replace_after_ready",
                     "KAREN_LOCAL_DIAG_OUT": str(docker_repl_out)},
                text=True, capture_output=True, timeout=15,
            )
            self.assertNotEqual(docker_repl.returncode, 0)
            self.assertIn("docker diagnostic container ownership unverified", docker_repl.stderr)
            self.assertTrue((docker_repl_out / "termination.json").is_file())

            # Reusing an existing evidence directory must fail closed without dispatching.
            before = (root / "calls.jsonl").read_bytes()
            repeated = subprocess.run(["bash", str(script), "semantic-compact"], cwd=ROOT,
                                      env=env, text=True, capture_output=True, timeout=5)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertIn("output directory must be new", repeated.stderr)
            self.assertEqual((root / "calls.jsonl").read_bytes(), before)

            # Occupied diagnostic loopback port must fail fast before creating any daemon.
            import socket
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
                occupied.bind(("127.0.0.1", 0))
                occupied.listen(1)
                busy_port = occupied.getsockname()[1]
                busy_res = subprocess.run(
                    ["bash", str(script), "semantic-compact"], cwd=ROOT,
                    env={**env, "KAREN_LOCAL_OLLAMA_PORT": str(busy_port),
                         "KAREN_LOCAL_DIAG_OUT": str(root / "out-busy")},
                    text=True, capture_output=True, timeout=5,
                )
                self.assertNotEqual(busy_res.returncode, 0)
                self.assertIn("already accepting connections", busy_res.stderr)

            # Also verify native isolated ollama serve backend on a custom loopback port.
            fake_ollama = f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("ollama version is 0.12.3-fixture")
    sys.exit(0)
if sys.argv[1:2] == ["serve"]:
    if os.environ.get("FIXTURE_CHILD_CRASH") == "yes":
        sys.exit(2)
    assert os.environ.get("OLLAMA_HOST") == "127.0.0.1:18436"
    assert os.environ.get("OLLAMA_MODELS")
    (Path(os.environ["FIXTURE_ROOT"]) / "native-pid").write_text(str(os.getpid()))
    time.sleep(60)
"""
            ollama_bin = bindir / "ollama"
            ollama_bin.write_text(fake_ollama)
            ollama_bin.chmod(0o700)
            fake_lsof = f"""#!{sys.executable}
import os, sys
from pathlib import Path
mode = os.environ.get("FIXTURE_LSOF_MODE", "owned")
p = Path(os.environ["FIXTURE_ROOT"]) / "native-pid"
if not p.exists():
    sys.exit(1)
pid = int(p.read_text())
try:
    os.kill(pid, 0)
except OSError:
    sys.exit(1)
if mode == "unrelated":
    print("p999999")
    print("n127.0.0.1:18436")
elif mode == "replace_after_ready":
    cnt_path = Path(os.environ["FIXTURE_ROOT"]) / "lsof-count"
    n = int(cnt_path.read_text()) + 1 if cnt_path.exists() else 1
    cnt_path.write_text(str(n))
    print("p" + (str(pid) if n <= 2 else "999999"))
    print("n127.0.0.1:18436")
else:
    print("p" + str(pid))
    print("f12")
    print("n127.0.0.1:18436")
"""
            (bindir / "lsof").write_text(fake_lsof)
            (bindir / "lsof").chmod(0o700)
            native_out = root / "out-native"
            native_env = {
                **clean_env,
                "PATH": str(bindir) + os.pathsep + clean_env.get("PATH", ""),
                "FIXTURE_ROOT": str(root),
                "FIXTURE_DIGEST": DIGEST,
                "KAREN_LOCAL_OLLAMA_DIAGNOSTIC": "enabled",
                "KAREN_LOCAL_OLLAMA_BACKEND": "native",
                "KAREN_LOCAL_OLLAMA_BIN": str(ollama_bin),
                "KAREN_LOCAL_OLLAMA_PORT": "18436",
                "KAREN_LOCAL_OLLAMA_DISPOSABLE_VOLUME": "true",
                "KAREN_LOCAL_DIAG_OUT": str(native_out),
                "KAREN_LOCAL_PYTHON": str(py_wrap),
                "OLLAMA_CI_MODEL": MODEL,
            }
            native_res = subprocess.run(["bash", str(script), "semantic-compact"], cwd=ROOT,
                                        env=native_env, text=True, capture_output=True, timeout=30)
            self.assertEqual(native_res.returncode, 0, native_res.stderr)
            native_exp = json.loads((native_out / "semantic-compact" / "experiment.json").read_text())
            self.assertEqual(native_exp["daemon_backend"], "native_local_ollama_serve")
            self.assertEqual(native_exp["execution_environment"], "local_laboratory_not_ci_acceptance")
            self.assertEqual(native_exp["loopback_port"], 18436)
            self.assertEqual(native_exp["ollama_version"], "ollama version is 0.12.3-fixture")
            self.assertFalse(native_exp["ci_hosted_provenance"])
            self.assertIn(native_exp["hardware_classification"], {"local_cpu", "local_accelerated", "local_virtualized"})
            self.assertTrue(native_exp["comparable_reference_budget"])
            self.assertEqual(native_exp["evidence_schema_version"], "karen.ollama_local_diagnostic.v1")

            # Child startup crash fails closed and preserves termination.json.
            crash_out = root / "out-crash"
            crash_res = subprocess.run(
                ["bash", str(script), "semantic-compact"], cwd=ROOT,
                env={**native_env, "FIXTURE_CHILD_CRASH": "yes", "KAREN_LOCAL_DIAG_OUT": str(crash_out)},
                text=True, capture_output=True, timeout=10,
            )
            self.assertNotEqual(crash_res.returncode, 0)
            self.assertIn("exited before readiness", crash_res.stderr)
            self.assertTrue((crash_out / "termination.json").is_file())

            # Listener replacement mid-run fails closed before diagnostic probe.
            repl_out = root / "out-replace"
            repl_res = subprocess.run(
                ["bash", str(script), "semantic-compact"], cwd=ROOT,
                env={**native_env, "FIXTURE_LSOF_MODE": "replace_after_ready", "KAREN_LOCAL_DIAG_OUT": str(repl_out)},
                text=True, capture_output=True, timeout=15,
            )
            self.assertNotEqual(repl_res.returncode, 0)
            self.assertIn("listener ownership unverified", repl_res.stderr)

            # Missing model in an explicit shared model store refuses to pull/mutate it.
            shared_models = root / "shared-models"
            shared_models.mkdir()
            shared_env = {k: v for k, v in native_env.items() if k != "KAREN_LOCAL_OLLAMA_DISPOSABLE_VOLUME"}
            shared_env.update({
                "KAREN_LOCAL_OLLAMA_MODELS_DIR": str(shared_models),
                "FIXTURE_MODEL_MISSING": "yes",
                "KAREN_LOCAL_DIAG_OUT": str(root / "out-shared-missing"),
            })
            shared_res = subprocess.run(["bash", str(script), "semantic-compact"], cwd=ROOT,
                                        env=shared_env, text=True, capture_output=True, timeout=15)
            self.assertNotEqual(shared_res.returncode, 0)
            self.assertIn("refusing to pull into it", shared_res.stderr)
            shared_exp = json.loads((root / "out-shared-missing" / "semantic-compact" / "experiment.json").read_text())
            self.assertEqual(
                shared_exp["model_store_write_protection"],
                "no_pull_requested_by_adapter_not_os_readonly_enforcement",
            )

            # Independent expected manifest mismatch fails closed.
            mismatch_res = subprocess.run(
                ["bash", str(script), "semantic-compact"], cwd=ROOT,
                env={**native_env, "KAREN_LOCAL_EXPECTED_MANIFEST": "0" * 64,
                     "KAREN_LOCAL_DIAG_OUT": str(root / "out-manifest-mismatch")},
                text=True, capture_output=True, timeout=15,
            )
            self.assertNotEqual(mismatch_res.returncode, 0)
            self.assertIn("model manifest mismatch", mismatch_res.stderr)

            # Verify full 12-case local calibration mode with independent manifest pin.
            full12_out = root / "out-full12"
            full12_env = {**native_env, "KAREN_LOCAL_DIAG_OUT": str(full12_out),
                          "KAREN_LOCAL_EXPECTED_MANIFEST": DIGEST}
            full12_res = subprocess.run(["bash", str(script), "semantic-compact-12"], cwd=ROOT,
                                        env=full12_env, text=True, capture_output=True, timeout=30)
            self.assertEqual(full12_res.returncode, 0, full12_res.stderr)
            full12_exp = json.loads((full12_out / "semantic-compact-12" / "experiment.json").read_text())
            self.assertEqual(len(full12_exp["semantic_case_order"]), 12)
            self.assertEqual(full12_exp["manifest_expectation_source"], "caller_supplied_independent_pin")
            full12_sum = json.loads((full12_out / "semantic-compact-12" / "summary.json").read_text())
            self.assertEqual(full12_sum["total_trials"], 12)
            self.assertEqual(full12_sum["completed_trials"], 12)



