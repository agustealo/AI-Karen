#!/usr/bin/env bash
# CI-only orchestration. Inference and manifest observation reuse the existing
# native latency probe; no production daemon, registry or execution path changes.
set -euo pipefail
if [[ "${KAREN_CI_OLLAMA_SCHEDULING_PROOF:-}" != enabled ||
      "${GITHUB_ACTIONS:-}" != true ||
      "${RUNNER_ENVIRONMENT:-}" != github-hosted ]]; then
  echo "isolated scheduling diagnostic not authorized" >&2
  exit 1
fi
[[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]]
[[ "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]]
[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]
[[ "${OLLAMA_CI_IMAGE:-}" =~ ^ollama/ollama@sha256:[0-9a-f]{64}$ ]]
[[ -n "${OLLAMA_CI_MODEL:-}" ]]
export PYTHONPATH=src:.
mode="${1:-scheduling}"
[[ "$#" -le 1 && ( "$mode" == scheduling || "$mode" == structured-cost || "$mode" == combined || "$mode" == envelope-cost || "$mode" == semantic-compact || "$mode" == semantic-formalization || "$mode" == semantic-formalization-compact || "$mode" == semantic-transfer-compact || "$mode" == semantic-transfer-typed ) ]]
volume="karen-native-scheduling-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
trial_id=""
volume_created=false
cleanup() {
  local status=$?
  trap - EXIT
  if [[ -n "$trial_id" ]]; then
    docker rm -f "$trial_id" >/dev/null || status=1
  fi
  if [[ "$volume_created" == true ]]; then
    docker volume rm "$volume" >/dev/null || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if docker volume inspect "$volume" >/dev/null 2>&1; then
  echo "diagnostic volume already exists" >&2
  exit 1
fi
docker volume create "$volume" >/dev/null
volume_created=true
acquire_fixture() {
  local phase="$1" limit status
  shift
  # CI fixture provisioning is not inference. Two hosted jobs exhausted
  # 300s while downloading the 2.5 GB model (58% and 78%). Keep a bounded
  # phase-specific allowance, with the existing workflow cap still active.
  case "$phase" in
    image_pull) limit=300 ;;
    model_pull) limit=900 ;;
    *) return 1 ;;
  esac
  # Preserve the original exit status; never retry or infer after failed
  # acquisition. All native inference deadlines remain unchanged.
  if timeout "${limit}s" "$@" >/dev/null; then
    return 0
  else
    status=$?
    printf '{"native_acquisition_failure":{"stage":"%s","exit_code":%d,"timeout_seconds":%d,"inference_attempted":false}}\n' "$phase" "$status" "$limit" >&2
    return "$status"
  fi
}
acquire_fixture image_pull docker pull "$OLLAMA_CI_IMAGE"
image_id="$(docker image inspect --format '{{.Id}}' "$OLLAMA_CI_IMAGE")"
[[ "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]]

# Host-wide boundary samples, not peak usage or proof of per-request contention.
snapshot_host() {
  python - "$1" "$trial_id" <<'PY'
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

report = {"scope": "host_boundary_snapshot_not_per_request_attribution",
          "logical_cpus": os.cpu_count()}

def read_small(path):
    with path.open("r", encoding="ascii") as stream:
        value = stream.read(16385)
    if len(value) > 16384:
        raise ValueError("oversized resource observation")
    return value

for line in Path("/proc/meminfo").read_text().splitlines():
    if line.startswith(("MemTotal:", "MemAvailable:")):
        key, value = line.split(":", 1)
        report[key + "_kib"] = int(value.split()[0])
for resource in ("cpu", "memory"):
    path = Path("/proc/pressure") / resource
    if path.is_file():
        report[resource + "_pressure_total_us"] = {
            fields[0]: int(fields[-1].split("=")[1])
            for line in path.read_text().splitlines()
            if (fields := line.split())[0] in {"some", "full"}
            and fields[-1].startswith("total=")
        }

def daemon_pid():
    value = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.State.Pid}}", sys.argv[2]],
        timeout=5, text=True,
    ).strip()
    if not re.fullmatch(r"[1-9][0-9]{0,9}", value):
        raise ValueError("invalid daemon pid")
    return int(value)

def observe_resources(pid, root=Path("/sys/fs/cgroup"), proc=Path("/proc")):
    # Read the host-visible daemon's cgroup, never the diagnostic client's.
    # v1 or inaccessible cgroups are explicitly unavailable.
    rows = read_small(proc / str(pid) / "cgroup").splitlines()
    paths = [row[3:] for row in rows if row.startswith("0::")]
    if len(paths) != 1 or not paths[0].startswith("/"):
        raise ValueError("unavailable unified cgroup")
    root = root.resolve()
    group = (root / paths[0].lstrip("/")).resolve()
    if group == root or not group.is_relative_to(root):
        raise ValueError("unattributed cgroup")
    quota, period = read_small(group / "cpu.max").split()
    period = int(period)
    quota = None if quota == "max" else int(quota)
    if period <= 0 or (quota is not None and quota <= 0):
        raise ValueError("invalid cpu quota")
    counters = {}
    for line in read_small(group / "cpu.stat").splitlines():
        key, value = line.split()
        if key in {"usage_usec", "user_usec", "system_usec", "nr_periods",
                   "nr_throttled", "throttled_usec"}:
            number = int(value)
            if number < 0 or key in counters:
                raise ValueError("invalid cpu counter")
            counters[key] = number
    return {"scope": "daemon_cgroup_v2_leaf_boundary_not_worker_or_effective_ancestor_limit",
            "cpu_quota_us": quota, "cpu_period_us": period,
            "daemon_affinity_cpu_count": len(os.sched_getaffinity(pid)),
            "cpu_stat": counters}

try:
    pid = daemon_pid()
    resources = observe_resources(pid)
    if daemon_pid() != pid:
        raise ValueError("daemon identity changed")
    report["daemon_resources"] = {"status": "observed", **resources}
except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
    report["daemon_resources"] = {"status": "unavailable"}

# Native inventory reports residency/context only if the pinned daemon exposes
# it. Do not log the response, model names, environment or process arguments.
try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:11434/api/ps", timeout=3) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ValueError("oversized inventory")
    models = json.loads(raw)["models"]
    if type(models) is not list:
        raise ValueError("invalid inventory")
    matches = [row for row in models if type(row) is dict and
               row.get("name") == os.environ["OLLAMA_CI_MODEL"]]
    if len(matches) > 1:
        raise ValueError("ambiguous residency")
    context = matches[0].get("context_length") if matches else None
    report["native_residency"] = {
        "status": "observed", "model_listed": bool(matches),
        "reported_context_length": context if type(context) is int and context > 0 else None,
        "scope": "native_inventory_boundary_not_effective_request_context",
    }
except (OSError, ValueError, KeyError, TypeError):
    report["native_residency"] = {"status": "unavailable"}

Path(sys.argv[1]).write_text(json.dumps(report, sort_keys=True) + "\n")
PY
}

capture_manifest() {
  python - <<'PY'
import asyncio
import os
import httpx
from scripts.ci.ollama_live_cancellation_probe import _latency_manifest

async def main():
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", timeout=httpx.Timeout(10),
        trust_env=False, follow_redirects=False,
    ) as client:
        async with asyncio.timeout(10):
            return await _latency_manifest(client, os.environ["OLLAMA_CI_MODEL"])

print(asyncio.run(main()))
PY
}

# One pinned image and verified installed model inventory for the invocation.
# Fresh daemons still isolate every arm, including across phase boundaries.
expected_manifest=""
run_phase() {
  local mode="$1"
  local out=build/ollama-native-scheduling
  local ordinal=0 slots arm cost_arm ready attempt actual_parallel semantic_case
  local -a semantic_cases=(quantity_support quantity_conflict conditional_conflict conditional_unknown)
  local -a cost_args=()
  if [[ "$mode" != scheduling ]]; then
    out="$out/$mode"
  fi
  mkdir -p "$out"
  echo "Native diagnostic phase: $mode"
# Hash only synthetic source-owned workloads. Never collect model outputs or
# consumer prompt content. Same exact checkout and fixture across all arms.
python - "$out/experiment.json" "$image_id" "$mode" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import sys
from scripts.ci import ollama_live_cancellation_probe as probe

messages, schema = probe._structured_latency_request()
workloads = {
    "small": probe._LATENCY_PROMPT,
    "representative": probe._representative_latency_messages(),
    "structured": {"messages": messages, "schema": schema},
    "structured_fixture_version": probe._STRUCTURED_LATENCY_FIXTURE_VERSION,
    "deadline_seconds": probe._LATENCY_SECONDS,
    "max_output_tokens": probe._LATENCY_OUTPUT_TOKENS,
}
if sys.argv[3] == "envelope-cost":
    compact_messages, compact_schema = probe._compact_latency_request()
    workloads["compact_projection"] = {"messages": compact_messages, "schema": compact_schema}
if sys.argv[3] in {"semantic-compact", "semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"}:
    from scripts.ci.premise_calibration_inventory import (
        NATIVE_COMPACT_CALIBRATION_CASE_IDS, semantic_calibration_inventory_sha256,
    )
    from scripts.ci.reviewed_formalization import reviewed_native_transfer_case_ids
    case_ids = (reviewed_native_transfer_case_ids() if sys.argv[3] in {"semantic-transfer-compact", "semantic-transfer-typed"}
                else NATIVE_COMPACT_CALIBRATION_CASE_IDS)
    builder = (probe._native_typed_formalization_request if sys.argv[3] == "semantic-transfer-typed"
               else probe._native_compact_formalization_request if sys.argv[3] in {"semantic-formalization-compact", "semantic-transfer-compact"}
               else probe._native_formalization_calibration_request if sys.argv[3] == "semantic-formalization"
               else probe._native_compact_calibration_request)
    workloads = {
        "cases": [
            {"case_id": case_id, "messages": fixture[1], "schema": fixture[2], "expected_label": fixture[3]}
            for case_id in case_ids
            for fixture in [builder(case_id)]
        ],
        "semantic_inventory_sha256": semantic_calibration_inventory_sha256(),
        "deadline_seconds": probe._LATENCY_SECONDS,
        "max_output_tokens": probe._LATENCY_OUTPUT_TOKENS,
    }
    if sys.argv[3] in {"semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"}:
        from scripts.ci.reviewed_formalization import formalization_comparison_inventory_sha256
        workloads["reviewed_inventory_sha256"] = formalization_comparison_inventory_sha256()
    if sys.argv[3] == "semantic-transfer-typed":
        workloads["typed_formalization_prompt_version"] = probe._TYPED_FORMALIZATION_PROMPT_VERSION
    if sys.argv[3] in {"semantic-formalization-compact", "semantic-transfer-compact"}:
        workloads["compact_formalization_prompt_version"] = probe._COMPACT_FORMALIZATION_PROMPT_VERSION
report = {
    "scope": "same_host_native_scheduling_diagnostic_not_runtime_acceptance",
    "checkout_sha": os.environ["GITHUB_SHA"],
    "model": os.environ["OLLAMA_CI_MODEL"],
    "image_pin": os.environ["OLLAMA_CI_IMAGE"],
    "image_id": sys.argv[2],
    "parallel_order": ([2] * len(case_ids) if sys.argv[3] in {"semantic-transfer-compact", "semantic-transfer-typed"} else
                       [2, 2, 2, 2] if sys.argv[3] != "scheduling" else [1, 2, 2, 1]),
    "experiment_mode": sys.argv[3],
    "structured_fixture_version": probe._STRUCTURED_LATENCY_FIXTURE_VERSION,
    **({"semantic_case_order": list(case_ids),
        "semantic_inventory_sha256": workloads["semantic_inventory_sha256"]}
       if sys.argv[3] in {"semantic-compact", "semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"} else {}),
    **({"reviewed_inventory_sha256": workloads["reviewed_inventory_sha256"]}
       if sys.argv[3] in {"semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"} else {}),
    **({"compact_formalization_prompt_version": workloads["compact_formalization_prompt_version"]}
       if sys.argv[3] in {"semantic-formalization-compact", "semantic-transfer-compact"} else {}),
    **({"typed_formalization_prompt_version": workloads["typed_formalization_prompt_version"]}
       if sys.argv[3] == "semantic-transfer-typed" else {}),
    "schema_order": (["formalization-typed"] * len(case_ids) if sys.argv[3] == "semantic-transfer-typed" else
                     ["formalization-compact"] * len(case_ids) if sys.argv[3] in {"semantic-formalization-compact", "semantic-transfer-compact"} else
                     ["formalization"] * 4 if sys.argv[3] == "semantic-formalization" else
                     ["compact"] * 4 if sys.argv[3] == "semantic-compact" else
                     ["schema", "unconstrained", "unconstrained", "schema"]
                     if sys.argv[3] == "structured-cost" else
                     ["schema", "compact", "compact", "schema"]
                     if sys.argv[3] == "envelope-cost" else None),
    "workload_sha256": hashlib.sha256(json.dumps(
        workloads, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest(),
    "deadline_seconds": probe._LATENCY_SECONDS,
    "max_output_tokens": probe._LATENCY_OUTPUT_TOKENS,
    "queue_duration_proven": False,
    "executed_model_revision_proven": False,
}
Path(sys.argv[1]).write_text(json.dumps(report, sort_keys=True) + "\n")
PY

# ABBA order partially controls order effects. Each arm has a new daemon,
# the same installed model volume and no concurrent sibling daemon.
local -a trial_slots=(1 2 2 1)
if [[ "$mode" == semantic-transfer-compact || "$mode" == semantic-transfer-typed ]]; then
  local cohort
  cohort="$(python -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["semantic_case_order"]))' "$out/experiment.json")"
  mapfile -t semantic_cases <<< "$cohort"
  [[ "${#semantic_cases[@]}" -eq 11 ]]
  python - "$out/transfer-coverage.json" <<'PY'
import json
from pathlib import Path
import sys
from scripts.ci.reviewed_formalization import summarize_native_transfer_evidence
Path(sys.argv[1]).write_text(json.dumps(summarize_native_transfer_evidence([]), sort_keys=True) + "\n")
PY
  trial_slots=()
  for semantic_case in "${semantic_cases[@]}"; do trial_slots+=(2); done
fi
for slots in "${trial_slots[@]}"; do
  ordinal=$((ordinal + 1))
  cost_args=()
  if [[ "$mode" == semantic-compact || "$mode" == semantic-formalization || "$mode" == semantic-formalization-compact || "$mode" == semantic-transfer-compact || "$mode" == semantic-transfer-typed ]]; then
    slots=2
    semantic_case="${semantic_cases[$((ordinal - 1))]}"
    cost_arm=compact
    if [[ "$mode" == semantic-formalization ]]; then cost_arm=formalization; fi
    if [[ "$mode" == semantic-formalization-compact || "$mode" == semantic-transfer-compact ]]; then cost_arm=formalization-compact; fi
    if [[ "$mode" == semantic-transfer-typed ]]; then cost_arm=formalization-typed; fi
    cost_args=(--structured-cost-mode "$cost_arm" --semantic-case "$semantic_case")
    arm="$out/trial-$ordinal-$semantic_case"
  elif [[ "$mode" != scheduling ]]; then
    cost_arm=schema
    if [[ "$slots" != 1 ]]; then
      if [[ "$mode" == envelope-cost ]]; then
        cost_arm=compact
      else
        cost_arm=unconstrained
      fi
    fi
    slots=2
    cost_args=(--structured-cost-mode "$cost_arm")
    arm="$out/trial-$ordinal-$cost_arm"
  else
    arm="$out/trial-$ordinal-parallel-$slots"
  fi
  mkdir -p "$arm"
  trial_id="$(docker create --name "$volume-$mode-trial-$ordinal" \
    --pull never -e "OLLAMA_NUM_PARALLEL=$slots" \
    -v "$volume:/root/.ollama" \
    -p 127.0.0.1:11434:11434 "$image_id")"
  [[ "$trial_id" =~ ^[0-9a-f]{64}$ ]]
  [[ "$(docker inspect --format '{{.Image}}' "$trial_id")" == "$image_id" ]]
  actual_parallel="$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' \
    "$trial_id" | grep '^OLLAMA_NUM_PARALLEL=')"
  [[ "$actual_parallel" == "OLLAMA_NUM_PARALLEL=$slots" ]]
  docker start "$trial_id" >/dev/null
  ready=false
  for attempt in $(seq 1 30); do
    if curl --fail --silent --max-time 3 --max-filesize 4194304 \
      http://127.0.0.1:11434/api/tags >/dev/null; then
      ready=true
      break
    fi
    sleep 1
  done
  [[ "$ready" == true ]]
  if [[ -z "$expected_manifest" ]]; then
    acquire_fixture model_pull docker exec "$trial_id" ollama pull "$OLLAMA_CI_MODEL"
    expected_manifest="$(capture_manifest)"
    [[ "$expected_manifest" =~ ^[0-9a-f]{64}$ ]]
  fi
  [[ "$(capture_manifest)" == "$expected_manifest" ]]
  python - "$arm/identity.json" "$ordinal" "$slots" "$trial_id" "$image_id" "$expected_manifest" <<'PY'
import json
from pathlib import Path
import sys

path, ordinal, slots, container, image, manifest = sys.argv[1:]
Path(path).write_text(json.dumps({
    "trial": int(ordinal), "configured_parallel_slots": int(slots),
    "container_id": container, "image_id": image, "manifest_sha256": manifest,
    "native_parallel_execution_proven": False,
}, sort_keys=True) + "\n")
PY
  snapshot_host "$arm/host-before.json"
  KAREN_CI_OLLAMA_LATENCY_PROOF=enabled \
    python scripts/ci/ollama_live_cancellation_probe.py \
      --diagnose-latency --base-url http://127.0.0.1:11434/v1 \
      --model "$OLLAMA_CI_MODEL" --timeout-seconds 30 \
      --expected-manifest "$expected_manifest" --report "$arm/latency.json" "${cost_args[@]}"
  snapshot_host "$arm/host-after.json"
  python - "$arm/latency.json" "$expected_manifest" "${cost_args[@]}" <<'PY'
import json
import os
from pathlib import Path
import sys

report = json.loads(Path(sys.argv[1]).read_text())
assert report["scope"] == "isolated_native_ollama_latency_diagnostic_not_runtime_acceptance"
assert report["model"] == os.environ["OLLAMA_CI_MODEL"]
assert report["manifest_sha256"] == sys.argv[2]
assert report["revision_consistent"] is True
assert report["deadline_seconds"] == 30
assert report["max_output_tokens"] == 512
experiment = json.loads((Path(sys.argv[1]).parent.parent / "experiment.json").read_text())
assert report["structured_fixture_version"] == experiment["structured_fixture_version"]
if len(sys.argv) > 3:
    assert sys.argv[3] == "--structured-cost-mode"
    assert report["structured_cost_mode"] == sys.argv[4]
    assert report["representative_resident"]["status"] == "not_run"
    observation = report["structured_resident"]
    if observation["status"] != "not_run":
        assert observation["schema_requested"] == (sys.argv[4] != "unconstrained")
        if sys.argv[4] == "compact":
            scope = ("native_semantic_compact_not_admissible"
                     if experiment["experiment_mode"] == "semantic-compact"
                     else "synthetic_compact_projection_not_admissible")
            assert observation["response_contract_scope"] == scope
            assert observation["schema_conformance_proven"] is False
    if experiment["experiment_mode"] in {"semantic-compact", "semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"}:
        from scripts.ci.premise_calibration_inventory import native_compact_calibration_case
        assert len(sys.argv) == 7 and sys.argv[5] == "--semantic-case"
        identity = json.loads((Path(sys.argv[1]).parent / "identity.json").read_text())
        case_id = experiment["semantic_case_order"][identity["trial"] - 1]
        assert sys.argv[6] == report["semantic_case_id"] == case_id
        assert report["semantic_inventory_sha256"] == experiment["semantic_inventory_sha256"]
        if experiment["experiment_mode"] in {"semantic-transfer-compact", "semantic-transfer-typed"}:
            from scripts.ci.reviewed_formalization import reviewed_native_formalization_case, reviewed_native_transfer_case_ids
            assert experiment["semantic_case_order"] == list(reviewed_native_transfer_case_ids())
            gold = reviewed_native_formalization_case(case_id)[1]
            assert report["semantic_expected_label"] == gold.expected_label
            if observation["status"] == "observed" and observation["formalization_status"] != "incomplete":
                assert observation["expected_abstention"] is (gold.formal_candidate is None)
        else:
            assert report["semantic_expected_label"] == native_compact_calibration_case(case_id)[3]
        assert report["governed_execution_proven"] is False
        assert report["production_qualification"] is False
        if experiment["experiment_mode"] in {"semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"}:
            from scripts.ci.reviewed_formalization import formalization_comparison_inventory_sha256
            assert report["reviewed_inventory_sha256"] == experiment["reviewed_inventory_sha256"] == formalization_comparison_inventory_sha256()
            typed_formalization = experiment["experiment_mode"] == "semantic-transfer-typed"
            compact_formalization = experiment["experiment_mode"] in {"semantic-formalization-compact", "semantic-transfer-compact"}
            if typed_formalization:
                from scripts.ci.ollama_live_cancellation_probe import _TYPED_FORMALIZATION_PROMPT_VERSION
                assert report["typed_formalization_prompt_version"] == experiment["typed_formalization_prompt_version"] == _TYPED_FORMALIZATION_PROMPT_VERSION
                assert report["identity_scope"] == "synthetic_harness_reconstructed_not_provider_bound"
                assert report["provider_identity_echo_proven"] is False
            if compact_formalization:
                from scripts.ci.ollama_live_cancellation_probe import _COMPACT_FORMALIZATION_PROMPT_VERSION
                assert report["compact_formalization_prompt_version"] == (
                    experiment["compact_formalization_prompt_version"]
                ) == _COMPACT_FORMALIZATION_PROMPT_VERSION
                assert report["identity_scope"] == "synthetic_harness_reconstructed_not_provider_bound"
                assert report["provider_identity_echo_proven"] is False
            if observation["status"] == "observed":
                assert observation["response_contract_scope"] == (
                    "native_typed_formalization_not_admissible" if typed_formalization
                    else "native_compact_formalization_not_admissible" if compact_formalization
                    else "native_formalization_not_admissible"
                )
                if typed_formalization and observation["formalization_status"] != "incomplete":
                    assert observation["typed_formalization_prompt_version"] == _TYPED_FORMALIZATION_PROMPT_VERSION
                    assert observation["typed_projection_status"] in {"invalid_input", "invalid_json", "schema_rejected", "binding_rejected", "serialized"}
                    if observation["formalization_status"] in {"proposed", "abstained"}:
                        assert observation["typed_projection_status"] == "serialized"
                if (compact_formalization or typed_formalization) and observation["formalization_status"] != "incomplete":
                    assert observation["identity_scope"] == "synthetic_harness_reconstructed_not_provider_bound"
                    assert observation["provider_identity_echo_proven"] is False
                    projection = observation["compact_projection_status"]
                    rejection = observation["formalization_rejection_stage"]
                    assert projection in {"invalid_input", "invalid_json", "schema_rejected", "binding_rejected", "schema_valid"}
                    if observation["formalization_status"] == "rejected":
                        assert rejection == ("canonical_validation" if projection == "schema_valid" else projection)
                    else:
                        assert projection == "schema_valid" and rejection is None
                    detail = observation["canonical_rejection_detail"]
                    if rejection == "canonical_validation":
                        assert detail in {
                            "abstention_empty_statements_with_candidate",
                            "abstention_null_candidate_with_statements", "candidate_unbound",
                            "premise_unbound_to_candidate_fragment", "combined_source_unbound",
                            "canonical_rejection_unattributed",
                        }
                    else:
                        assert detail is None
                reasons = observation.get("reviewed_interpretation_mismatches")
                if reasons is not None:
                    assert type(reasons) is list and len(reasons) == len(set(reasons))
                    assert set(reasons) <= {"reviewed_representation_absent", "source_group_count_mismatch",
                                            "formal_source_unbound", "fragment_mismatch", "split_reviewed_alias",
                                            "reviewed_premise_missing", "unreviewed_premise_added", "candidate_mismatch"}
                    assert observation["reviewed_interpretation_match"] is (not reasons)
                else:
                    assert observation.get("reviewed_interpretation_match") is None
                assert observation["schema_conformance_proven"] is False
                assert observation["semantic_equivalence_proven"] is False
                assert observation["formalization_status"] in {"proposed", "abstained", "rejected", "incomplete"}
                assert observation["diagnostic_projection_valid"] is (observation["formalization_status"] in {"proposed", "abstained"})
                if observation.get("qualified_deduction_match") is True:
                    assert observation["formalization_status"] == "proposed"
                    assert observation["reviewed_interpretation_match"] is True
                    assert observation["deduction_matches"] is True
        elif observation.get("diagnostic_projection_valid") is True:
            assert observation["observed_label"] in {"supported", "contradicted", "insufficient_evidence"}
            assert observation["synthetic_expected_label_matched"] is (
                observation["observed_label"] == report["semantic_expected_label"]
            )
        else:
            assert observation.get("observed_label") is None
# Deadline-exceeded / not-run arms are diagnostic outcomes, not a pass.
PY
  [[ "$(capture_manifest)" == "$expected_manifest" ]]
  # Always retire the disposable daemon before dispatching another arm.
  # A failed removal aborts; never overlap or reuse an uncertain daemon.
  docker rm -f "$trial_id" >/dev/null
  trial_id=""
  if [[ "$mode" == semantic-transfer-compact || "$mode" == semantic-transfer-typed ]]; then
    python - "$out" "$arm" <<'PY'
import json
from pathlib import Path
import sys
from scripts.ci.reviewed_formalization import summarize_native_transfer_evidence

out, arm = map(Path, sys.argv[1:])
report = json.loads((arm / "latency.json").read_text())
# This marker is written only after per-arm validation, manifest recheck
# and successful retirement of the disposable daemon.
marker = arm / "verified-transfer.json"
with marker.open("x") as stream:
    json.dump({"case_id": report["semantic_case_id"],
               "observation": report["structured_resident"]}, stream, sort_keys=True)
rows = [json.loads(path.read_text()) for path in sorted(out.glob("trial-*/verified-transfer.json"))]
summary = summarize_native_transfer_evidence(rows)
temporary = out / "transfer-coverage.tmp"
temporary.write_text(json.dumps(summary, sort_keys=True) + "\n")
temporary.replace(out / "transfer-coverage.json")
PY
  fi
done
if [[ "$mode" == semantic-transfer-compact || "$mode" == semantic-transfer-typed ]]; then
  python - "$out/transfer-coverage.json" <<'PY'
import json
from pathlib import Path
import sys
summary = json.loads(Path(sys.argv[1]).read_text())
assert summary["coverage_complete"] is True
assert summary["recorded"] == summary["planned"] == 11
assert summary["production_qualification"] is False
PY
fi
}

if [[ "$mode" == combined ]]; then
  run_phase scheduling
  run_phase structured-cost
else
  run_phase "$mode"
fi
