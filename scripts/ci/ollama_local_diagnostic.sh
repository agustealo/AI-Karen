#!/usr/bin/env bash
# Local laboratory adapter for Karen's canonical native Ollama diagnostic probe.
#
# Reuses scripts/ci/ollama_live_cancellation_probe.py with identical fixtures,
# schemas, 30-second diagnostic deadline, 512-token output ceiling and manifest
# verification, while providing isolated disposable daemon instances (either a
# digest-pinned Docker container or a native isolated `ollama serve` process),
# collision-free loopback ports, platform-aware host snapshots and explicit
# non-CI provenance.
#
# Never runs in GitHub Actions and never replaces hosted CI integration proof
# or governed runtime acceptance.
set -euo pipefail
umask 077

if [[ "${GITHUB_ACTIONS:-}" == true || "${CI:-}" == true || "${KAREN_CI_OLLAMA_SCHEDULING_PROOF:-}" == enabled || "${KAREN_CI_OLLAMA_LATENCY_PROOF:-}" == enabled ]]; then
  echo "local laboratory diagnostic prohibited in CI environment" >&2
  exit 1
fi
if [[ "${KAREN_LOCAL_OLLAMA_DIAGNOSTIC:-}" != enabled ]]; then
  echo "local laboratory diagnostic not authorized; set KAREN_LOCAL_OLLAMA_DIAGNOSTIC=enabled" >&2
  exit 1
fi

mode="${1:-semantic-compact}"
if [[ "$#" -gt 1 ]] || ! [[ "$mode" =~ ^(scheduling|structured-cost|combined|envelope-cost|semantic-compact|semantic-formalization|semantic-formalization-compact|semantic-transfer-compact|semantic-transfer-typed)$ ]]; then
  echo "unsupported local diagnostic mode: $mode" >&2
  exit 1
fi

backend="${KAREN_LOCAL_OLLAMA_BACKEND:-docker}"
if [[ "$backend" != docker && "$backend" != native ]]; then
  echo "KAREN_LOCAL_OLLAMA_BACKEND must be 'docker' or 'native' (got: $backend)" >&2
  exit 1
fi

OLLAMA_CI_IMAGE="${OLLAMA_CI_IMAGE:-ollama/ollama@sha256:7e8c7ba387b11b09dcce1eff1118b1ab433564ed263434a7730c209f2ee346f4}"
OLLAMA_CI_MODEL="${OLLAMA_CI_MODEL:-qwen3:4b-instruct}"
export OLLAMA_CI_IMAGE OLLAMA_CI_MODEL

if [[ "$backend" == docker ]]; then
  if ! [[ "$OLLAMA_CI_IMAGE" =~ ^ollama/ollama@sha256:[0-9a-f]{64}$ ]]; then
    echo "OLLAMA_CI_IMAGE must be digest-pinned (ollama/ollama@sha256:...)" >&2
    exit 1
  fi
fi
if [[ -z "$OLLAMA_CI_MODEL" ]]; then
  echo "OLLAMA_CI_MODEL must be non-empty" >&2
  exit 1
fi

port="${KAREN_LOCAL_OLLAMA_PORT:-11435}"
if ! [[ "$port" =~ ^[0-9]+$ ]] || (( port < 1024 || port > 65535 )); then
  echo "KAREN_LOCAL_OLLAMA_PORT must be an integer between 1024 and 65535" >&2
  exit 1
fi
if [[ "$port" -eq 11434 && "${KAREN_LOCAL_OLLAMA_ALLOW_DEFAULT_PORT:-false}" != true ]]; then
  echo "refusing default Ollama port 11434 to avoid colliding with host daemon; set KAREN_LOCAL_OLLAMA_PORT (default 11435)" >&2
  exit 1
fi

# Resolve Python interpreter with required diagnostic dependencies.
python_bin="${KAREN_LOCAL_PYTHON:-}"
if [[ -z "$python_bin" ]]; then
  for candidate in ".venv/bin/python" "venv/bin/python" "$(command -v python3 || true)" "$(command -v python || true)"; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then
      if "$candidate" -c 'import httpx, jsonschema' >/dev/null 2>&1; then
        python_bin="$candidate"
        break
      fi
    fi
  done
fi
if [[ -z "$python_bin" || ! -x "$python_bin" ]]; then
  echo "Python with httpx and jsonschema is required; set KAREN_LOCAL_PYTHON or install 'httpx>=0.27,<1' 'jsonschema>=4,<5'" >&2
  exit 1
fi
if ! "$python_bin" -c 'import httpx, jsonschema' >/dev/null 2>&1; then
  echo "Selected Python ($python_bin) is missing httpx or jsonschema" >&2
  exit 1
fi

# Fail fast if the target loopback port is already occupied.
"$python_bin" - "$port" <<'PY'
import socket
import sys

port = int(sys.argv[1])
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    try:
        sock.bind(("127.0.0.1", port))
    except OSError as exc:
        print(f"local diagnostic loopback port 127.0.0.1:{port} is unavailable: {exc}", file=sys.stderr)
        sys.exit(1)
PY

checkout_sha="$(git rev-parse HEAD)"
[[ "$checkout_sha" =~ ^[0-9a-f]{40}$ ]]
git_dirty="false"
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  git_dirty="true"
fi

run_tag="${KAREN_LOCAL_DIAG_RUN_TAG:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
out_root="${KAREN_LOCAL_DIAG_OUT:-build/ollama-local-diagnostic/$run_tag}"
disposable_volume="${KAREN_LOCAL_OLLAMA_DISPOSABLE_VOLUME:-false}"

# Never mix evidence from prior runs, including partial or interrupted runs.
mkdir -p "$(dirname "$out_root")"
if ! mkdir "$out_root"; then
  echo "diagnostic output directory must be new: $out_root" >&2
  exit 1
fi

export PYTHONPATH="src:."
trial_id=""
trial_pid=""
volume=""
volume_created=false
models_dir=""
models_dir_created=false
image_id=""
daemon_version=""
volume_scope=""

cleanup() {
  local status=$?
  trap - EXIT
  if [[ -n "$trial_id" ]]; then
    docker rm -f "$trial_id" >/dev/null 2>&1 || status=1
  fi
  if [[ -n "$trial_pid" ]]; then
    kill "$trial_pid" >/dev/null 2>&1 || true
    wait "$trial_pid" >/dev/null 2>&1 || true
  fi
  if [[ "$disposable_volume" == true && "$volume_created" == true && -n "$volume" ]]; then
    docker volume rm "$volume" >/dev/null 2>&1 || status=1
  fi
  if [[ "$disposable_volume" == true && "$models_dir_created" == true && -n "$models_dir" ]]; then
    rm -rf "$models_dir" || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ "$backend" == docker ]]; then
  if [[ "$disposable_volume" == true ]]; then
    volume="karen-local-diag-vol-$run_tag"
    volume_scope="disposable_per_run_volume_fresh_daemon_per_trial"
    if docker volume inspect "$volume" >/dev/null 2>&1; then
      echo "disposable diagnostic volume already exists: $volume" >&2
      exit 1
    fi
    docker volume create "$volume" >/dev/null
    volume_created=true
  else
    volume="${KAREN_LOCAL_OLLAMA_CACHE_VOLUME:-karen-local-ollama-diag-models}"
    volume_scope="reusable_local_model_cache_fresh_daemon_per_trial"
    if ! docker volume inspect "$volume" >/dev/null 2>&1; then
      docker volume create "$volume" >/dev/null
      volume_created=true
    fi
  fi

  if ! docker image inspect "$OLLAMA_CI_IMAGE" >/dev/null 2>&1; then
    echo "Pulling pinned Ollama image: $OLLAMA_CI_IMAGE"
    docker pull "$OLLAMA_CI_IMAGE"
  fi
  image_id="$(docker image inspect --format '{{.Id}}' "$OLLAMA_CI_IMAGE")"
  [[ "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]]
  daemon_backend_label="docker_pinned_ollama_container"
else
  ollama_bin="${KAREN_LOCAL_OLLAMA_BIN:-$(command -v ollama || true)}"
  if [[ -z "$ollama_bin" || ! -x "$ollama_bin" ]]; then
    echo "native backend requires ollama binary in PATH or KAREN_LOCAL_OLLAMA_BIN" >&2
    exit 1
  fi
  if ! command -v lsof >/dev/null 2>&1; then
    echo "native diagnostic requires lsof for loopback listener ownership" >&2
    exit 1
  fi
  daemon_version="$("$ollama_bin" --version 2>&1 | head -n 1 | tr -d '\r')"
  if [[ "$disposable_volume" == true ]]; then
    models_dir="$(mktemp -d "${TMPDIR:-/tmp}/karen-local-ollama-models.XXXXXX")"
    models_dir_created=true
    volume_scope="disposable_per_run_models_dir_fresh_daemon_per_trial"
  else
    models_dir="${KAREN_LOCAL_OLLAMA_MODELS_DIR:-$HOME/.cache/karen-local-ollama-diag-models}"
    if [[ -n "${KAREN_LOCAL_OLLAMA_MODELS_DIR:-}" ]]; then
      [[ -d "$models_dir" ]] || { echo "explicit model store must already exist" >&2; exit 1; }
      volume_scope="explicit_existing_model_store_fresh_daemon_per_trial"
    else
      mkdir -p "$models_dir"
      volume_scope="reusable_local_models_dir_fresh_daemon_per_trial"
    fi
  fi
  daemon_backend_label="native_local_ollama_serve"
fi

# The port availability preflight is not a lease. Check the actual listener
# before contacting it; a failed child startup must never authorize unload/pull
# against a different daemon. This is boundary evidence, not an atomic socket lease.
native_listener_owned() {
  [[ "$backend" == native ]] || return 0
  [[ "$trial_pid" =~ ^[0-9]+$ ]] && kill -0 "$trial_pid" 2>/dev/null || return 1
  local listeners line owners=0 sockets=0
  listeners="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -Fpn 2>/dev/null)" || return 1
  while IFS= read -r line; do
    case "$line" in
      "p$trial_pid") owners=$((owners + 1)) ;;
      "n127.0.0.1:$port") sockets=$((sockets + 1)) ;;
      f[0-9]*) [[ "$line" =~ ^f[0-9]+$ ]] || return 1 ;;
      *) return 1 ;;
    esac
  done <<< "$listeners"
  [[ "$owners" -eq 1 && "$sockets" -eq 1 ]]
}

require_native_listener() {
  if ! native_listener_owned; then
    echo "native diagnostic loopback listener ownership unverified" >&2
    return 1
  fi
}

snapshot_host() {
  "$python_bin" - "$1" "$backend" "$trial_id" "$port" <<'PY'
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import urllib.request

out_path, backend, container_id, port = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
system = platform.system()
report = {
    "scope": "local_host_boundary_snapshot_not_per_request_attribution",
    "execution_environment": "local_laboratory_not_ci_acceptance",
    "daemon_backend": backend,
    "platform_system": system,
    "platform_machine": platform.machine(),
    "logical_cpus": os.cpu_count(),
}

if system == "Darwin":
    for key, sysctl_name in (("cpu_brand", "machdep.cpu.brand_string"), ("mem_total_bytes", "hw.memsize")):
        try:
            value = subprocess.check_output(["sysctl", "-n", sysctl_name], timeout=3, text=True).strip()
            report[key] = int(value) if key == "mem_total_bytes" else value
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    try:
        vm = subprocess.check_output(["vm_stat"], timeout=3, text=True)
        pages = {}
        for line in vm.splitlines():
            if "page size of" in line:
                for token in line.split():
                    if token.isdigit():
                        pages["page_size_bytes"] = int(token)
            elif ":" in line:
                k, v = line.split(":", 1)
                digits = v.strip().rstrip(".")
                if digits.isdigit() and k.strip() in {"Pages free", "Pages active", "Pages inactive", "Pages wired down"}:
                    pages[k.strip().lower().replace(" ", "_")] = int(digits)
        if pages:
            report["darwin_vm_stat"] = pages
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
elif Path("/proc/meminfo").is_file():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith(("MemTotal:", "MemAvailable:")):
            key, value = line.split(":", 1)
            report[key + "_kib"] = int(value.split()[0])

if backend == "docker" and container_id:
    try:
        raw = subprocess.check_output(
            ["docker", "inspect", "--format",
             "{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}} {{.HostConfig.CpusetCpus}}",
             container_id],
            timeout=5, text=True,
        ).strip()
        parts = raw.split(" ", 2)
        report["daemon_container_limits"] = {
            "status": "observed",
            "nano_cpus": int(parts[0]) if parts and parts[0].isdigit() else None,
            "memory_bytes": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None,
            "cpuset_cpus": parts[2].strip() if len(parts) > 2 else "",
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        report["daemon_container_limits"] = {"status": "unavailable"}

try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/api/ps", timeout=3) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ValueError("oversized inventory")
    models = json.loads(raw)["models"]
    if type(models) is not list:
        raise ValueError("invalid inventory")
    matches = [row for row in models if type(row) is dict and row.get("name") == os.environ["OLLAMA_CI_MODEL"]]
    if len(matches) > 1:
        raise ValueError("ambiguous residency")
    context = matches[0].get("context_length") if matches else None
    report["native_residency"] = {
        "status": "observed",
        "model_listed": bool(matches),
        "reported_context_length": context if type(context) is int and context > 0 else None,
        "scope": "native_inventory_boundary_not_effective_request_context",
    }
except (OSError, ValueError, KeyError, TypeError):
    report["native_residency"] = {"status": "unavailable"}

Path(out_path).write_text(json.dumps(report, sort_keys=True) + "\n")
PY
}

capture_manifest() {
  "$python_bin" - "$port" <<'PY'
import asyncio
import os
import sys
import httpx
from scripts.ci.ollama_live_cancellation_probe import _latency_manifest

port = int(sys.argv[1])

async def main():
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", timeout=httpx.Timeout(10),
        trust_env=False, follow_redirects=False,
    ) as client:
        async with asyncio.timeout(10):
            return await _latency_manifest(client, os.environ["OLLAMA_CI_MODEL"])

print(asyncio.run(main()))
PY
}

model_installed() {
  "$python_bin" - "$port" <<'PY'
import json
import os
import sys
import urllib.request

port = int(sys.argv[1])
wanted = os.environ["OLLAMA_CI_MODEL"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(f"http://127.0.0.1:{port}/api/tags", timeout=5) as response:
    payload = json.loads(response.read(4194304))
names = {item.get("name") for item in payload.get("models", []) if isinstance(item, dict)}
sys.exit(0 if wanted in names else 1)
PY
}

expected_manifest=""
run_phase() {
  local phase_mode="$1"
  local out="$out_root"
  local ordinal=0 slots arm cost_arm ready attempt actual_parallel semantic_case
  local -a semantic_cases=(quantity_support quantity_conflict conditional_conflict conditional_unknown)
  local -a cost_args=()
  if [[ "$phase_mode" != scheduling ]]; then
    out="$out/$phase_mode"
  fi
  mkdir -p "$out"
  echo "Local laboratory native diagnostic phase: $phase_mode (backend=$backend, port=127.0.0.1:$port, out=$out)"

  "$python_bin" - "$out/experiment.json" "$image_id" "$phase_mode" "$checkout_sha" "$git_dirty" "$port" "$volume_scope" "$daemon_backend_label" "$daemon_version" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
from scripts.ci import ollama_live_cancellation_probe as probe

out_path, image_id, mode, checkout_sha, git_dirty, port, volume_scope, daemon_backend_label, daemon_version = sys.argv[1:]
messages, schema = probe._structured_latency_request()
workloads = {
    "small": probe._LATENCY_PROMPT,
    "representative": probe._representative_latency_messages(),
    "structured": {"messages": messages, "schema": schema},
    "structured_fixture_version": probe._STRUCTURED_LATENCY_FIXTURE_VERSION,
    "deadline_seconds": probe._LATENCY_SECONDS,
    "max_output_tokens": probe._LATENCY_OUTPUT_TOKENS,
}
if mode == "envelope-cost":
    compact_messages, compact_schema = probe._compact_latency_request()
    workloads["compact_projection"] = {"messages": compact_messages, "schema": compact_schema}
if mode in {"semantic-compact", "semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"}:
    from scripts.ci.premise_calibration_inventory import (
        NATIVE_COMPACT_CALIBRATION_CASE_IDS, semantic_calibration_inventory_sha256,
    )
    from scripts.ci.reviewed_formalization import reviewed_native_transfer_case_ids
    case_ids = (reviewed_native_transfer_case_ids() if mode in {"semantic-transfer-compact", "semantic-transfer-typed"}
                else NATIVE_COMPACT_CALIBRATION_CASE_IDS)
    builder = (probe._native_typed_formalization_request if mode == "semantic-transfer-typed"
               else probe._native_compact_formalization_request if mode in {"semantic-formalization-compact", "semantic-transfer-compact"}
               else probe._native_formalization_calibration_request if mode == "semantic-formalization"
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
    if mode in {"semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"}:
        from scripts.ci.reviewed_formalization import formalization_comparison_inventory_sha256
        workloads["reviewed_inventory_sha256"] = formalization_comparison_inventory_sha256()
    if mode == "semantic-transfer-typed":
        workloads["typed_formalization_prompt_version"] = probe._TYPED_FORMALIZATION_PROMPT_VERSION
    if mode in {"semantic-formalization-compact", "semantic-transfer-compact"}:
        workloads["compact_formalization_prompt_version"] = probe._COMPACT_FORMALIZATION_PROMPT_VERSION

report = {
    "scope": "local_laboratory_native_diagnostic_not_ci_or_runtime_acceptance",
    "execution_environment": "local_laboratory_not_ci_acceptance",
    "daemon_backend": daemon_backend_label,
    "ci_acceptance_eligible": False,
    "ci_hosted_provenance": False,
    "governed_execution_proven": False,
    "production_qualification": False,
    "execution_platform": {"system": platform.system(), "machine": platform.machine()},
    "checkout_sha": checkout_sha,
    "git_dirty": git_dirty == "true",
    "loopback_port": int(port),
    "volume_scope": volume_scope,
    "model": os.environ["OLLAMA_CI_MODEL"],
    **({"image_pin": os.environ["OLLAMA_CI_IMAGE"], "image_id": image_id} if image_id else {"ollama_version": daemon_version}),
    "parallel_order": ([2] * len(case_ids) if mode in {"semantic-transfer-compact", "semantic-transfer-typed"} else
                       [2, 2, 2, 2] if mode != "scheduling" else [1, 2, 2, 1]),
    "experiment_mode": mode,
    "structured_fixture_version": probe._STRUCTURED_LATENCY_FIXTURE_VERSION,
    **({"semantic_case_order": list(case_ids),
        "semantic_inventory_sha256": workloads["semantic_inventory_sha256"]}
       if mode in {"semantic-compact", "semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"} else {}),
    **({"reviewed_inventory_sha256": workloads["reviewed_inventory_sha256"]}
       if mode in {"semantic-formalization", "semantic-formalization-compact", "semantic-transfer-compact", "semantic-transfer-typed"} else {}),
    **({"compact_formalization_prompt_version": workloads["compact_formalization_prompt_version"]}
       if mode in {"semantic-formalization-compact", "semantic-transfer-compact"} else {}),
    **({"typed_formalization_prompt_version": workloads["typed_formalization_prompt_version"]}
       if mode == "semantic-transfer-typed" else {}),
    "schema_order": (["formalization-typed"] * len(case_ids) if mode == "semantic-transfer-typed" else
                     ["formalization-compact"] * len(case_ids) if mode in {"semantic-formalization-compact", "semantic-transfer-compact"} else
                     ["formalization"] * 4 if mode == "semantic-formalization" else
                     ["compact"] * 4 if mode == "semantic-compact" else
                     ["schema", "unconstrained", "unconstrained", "schema"]
                     if mode == "structured-cost" else
                     ["schema", "compact", "compact", "schema"]
                     if mode == "envelope-cost" else None),
    "workload_sha256": hashlib.sha256(json.dumps(
        workloads, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest(),
    "deadline_seconds": probe._LATENCY_SECONDS,
    "max_output_tokens": probe._LATENCY_OUTPUT_TOKENS,
    "queue_duration_proven": False,
    "executed_model_revision_proven": False,
}
Path(out_path).write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
PY

  local -a trial_slots=(1 2 2 1)
  if [[ "$phase_mode" == semantic-transfer-compact || "$phase_mode" == semantic-transfer-typed ]]; then
    local line
    semantic_cases=()
    while IFS= read -r line; do
      semantic_cases+=("$line")
    done < <("$python_bin" -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["semantic_case_order"]))' "$out/experiment.json")
    [[ "${#semantic_cases[@]}" -eq 11 ]]
    trial_slots=()
    for semantic_case in "${semantic_cases[@]}"; do trial_slots+=(2); done
  fi

  for slots in "${trial_slots[@]}"; do
    ordinal=$((ordinal + 1))
    cost_args=()
    if [[ "$phase_mode" == semantic-compact || "$phase_mode" == semantic-formalization || "$phase_mode" == semantic-formalization-compact || "$phase_mode" == semantic-transfer-compact || "$phase_mode" == semantic-transfer-typed ]]; then
      slots=2
      semantic_case="${semantic_cases[$((ordinal - 1))]}"
      cost_arm=compact
      if [[ "$phase_mode" == semantic-formalization ]]; then cost_arm=formalization; fi
      if [[ "$phase_mode" == semantic-formalization-compact || "$phase_mode" == semantic-transfer-compact ]]; then cost_arm=formalization-compact; fi
      if [[ "$phase_mode" == semantic-transfer-typed ]]; then cost_arm=formalization-typed; fi
      cost_args=(--structured-cost-mode "$cost_arm" --semantic-case "$semantic_case")
      arm="$out/trial-$ordinal-$semantic_case"
    elif [[ "$phase_mode" != scheduling ]]; then
      cost_arm=schema
      if [[ "$slots" != 1 ]]; then
        if [[ "$phase_mode" == envelope-cost ]]; then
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
    if [[ "$backend" == docker ]]; then
      trial_id="$(docker create --name "karen-local-diag-$run_tag-$phase_mode-t$ordinal" \
        --pull never -e "OLLAMA_NUM_PARALLEL=$slots" \
        -v "$volume:/root/.ollama" \
        -p "127.0.0.1:$port:11434" "$image_id")"
      [[ "$trial_id" =~ ^[0-9a-f]{64}$ ]]
      [[ "$(docker inspect --format '{{.Image}}' "$trial_id")" == "$image_id" ]]
      actual_parallel="$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' \
        "$trial_id" | grep '^OLLAMA_NUM_PARALLEL=')"
      [[ "$actual_parallel" == "OLLAMA_NUM_PARALLEL=$slots" ]]
      docker start "$trial_id" >/dev/null
    else
      OLLAMA_HOST="127.0.0.1:$port" \
      OLLAMA_MODELS="$models_dir" \
      OLLAMA_NUM_PARALLEL="$slots" \
      OLLAMA_KEEP_ALIVE="5m" \
        "$ollama_bin" serve >"$arm/daemon.log" 2>&1 &
      trial_pid="$!"
    fi

    ready=false
    for attempt in $(seq 1 30); do
      if [[ "$backend" == native ]] && ! kill -0 "$trial_pid" 2>/dev/null; then
        echo "native diagnostic daemon exited before readiness" >&2
        exit 1
      fi
      if native_listener_owned && curl --noproxy "*" --fail --silent --max-time 3 --max-filesize 4194304 \
        "http://127.0.0.1:$port/api/tags" >/dev/null; then
        ready=true
        break
      fi
      sleep 1
    done
    [[ "$ready" == true ]]
    require_native_listener

    if ! model_installed; then
      if [[ "$backend" == native && "$volume_scope" == explicit_existing_model_store_fresh_daemon_per_trial ]]; then
        echo "model missing from explicit existing model store; refusing to pull into it" >&2
        exit 1
      fi
      require_native_listener
      echo "Pulling model $OLLAMA_CI_MODEL into laboratory store..."
      if [[ "$backend" == docker ]]; then
        docker exec "$trial_id" ollama pull "$OLLAMA_CI_MODEL"
      else
        OLLAMA_HOST="127.0.0.1:$port" "$ollama_bin" pull "$OLLAMA_CI_MODEL"
      fi
    fi
    require_native_listener
    if [[ -z "$expected_manifest" ]]; then
      expected_manifest="$(capture_manifest)"
      [[ "$expected_manifest" =~ ^[0-9a-f]{64}$ ]]
    fi
    [[ "$(capture_manifest)" == "$expected_manifest" ]]

    "$python_bin" - "$arm/identity.json" "$ordinal" "$slots" "$backend" "$trial_id" "$trial_pid" "$image_id" "$daemon_version" "$expected_manifest" "$port" <<'PY'
import json
from pathlib import Path
import sys

path, ordinal, slots, backend, container, pid, image, version, manifest, port = sys.argv[1:]
payload = {
    "trial": int(ordinal),
    "configured_parallel_slots": int(slots),
    "daemon_backend": backend,
    "manifest_sha256": manifest,
    "loopback_port": int(port),
    "execution_environment": "local_laboratory_not_ci_acceptance",
    "native_parallel_execution_proven": False,
}
if backend == "docker":
    payload.update(container_id=container, image_id=image)
else:
    payload.update(daemon_pid=int(pid), ollama_version=version)
Path(path).write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")
PY

    require_native_listener
    snapshot_host "$arm/host-before.json"
    require_native_listener
    KAREN_LOCAL_OLLAMA_DIAGNOSTIC=enabled \
      "$python_bin" scripts/ci/ollama_live_cancellation_probe.py \
        --diagnose-latency --base-url "http://127.0.0.1:$port/v1" \
        --model "$OLLAMA_CI_MODEL" --timeout-seconds 30 \
        --expected-manifest "$expected_manifest" --report "$arm/latency.json" "${cost_args[@]}" >/dev/null
    require_native_listener
    snapshot_host "$arm/host-after.json"

    "$python_bin" - "$arm/latency.json" "$expected_manifest" "${cost_args[@]}" <<'PY'
import json
import os
from pathlib import Path
import sys

report = json.loads(Path(sys.argv[1]).read_text())
assert report["scope"] == "isolated_native_ollama_latency_diagnostic_not_runtime_acceptance"
assert report["execution_environment"] == "local_laboratory_not_ci_acceptance"
assert report["ci_acceptance_eligible"] is False
assert report["ci_hosted_provenance"] is False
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
    if experiment["experiment_mode"].startswith("semantic-"):
        assert sys.argv[5] == "--semantic-case"
        assert report["semantic_case_id"] == sys.argv[6]
        assert report["semantic_inventory_sha256"] == experiment["semantic_inventory_sha256"]
        assert report["governed_execution_proven"] is False
        assert report["production_qualification"] is False
PY

    require_native_listener
    [[ "$(capture_manifest)" == "$expected_manifest" ]]
    if [[ "$backend" == docker ]]; then
      docker rm -f "$trial_id" >/dev/null
      trial_id=""
    else
      kill "$trial_pid" >/dev/null 2>&1 || true
      wait "$trial_pid" >/dev/null 2>&1 || true
      trial_pid=""
    fi
  done

  "$python_bin" - "$out" <<'PY'
import json
from pathlib import Path
import sys

out = Path(sys.argv[1])
rows = []
for trial in sorted(out.glob("trial-*")):
    lat = json.loads((trial / "latency.json").read_text())
    sr = lat["structured_resident"]
    rows.append({
        "trial": trial.name,
        "status": sr.get("status"),
        "wall_ms": sr.get("wall_ms"),
        "first_content_ms": sr.get("first_content_ms"),
        "prompt_eval_ms": sr.get("prompt_eval_duration_ms"),
        "eval_ms": sr.get("eval_duration_ms"),
        "prompt_tokens": sr.get("prompt_tokens"),
        "generated_tokens": sr.get("generated_tokens"),
        "expected": lat.get("semantic_expected_label"),
        "observed": sr.get("observed_label"),
        "matched": sr.get("synthetic_expected_label_matched"),
        "formalization_status": sr.get("formalization_status"),
        "deduction_matches": sr.get("deduction_matches"),
        "qualified_deduction_match": sr.get("qualified_deduction_match"),
    })
summary_path = out / "summary.json"
summary_path.write_text(json.dumps({"trials": rows}, sort_keys=True, indent=2) + "\n")
print(json.dumps({"summary_path": str(summary_path), "trials": rows}, indent=2))
PY
}

if [[ "$mode" == combined ]]; then
  run_phase scheduling
  run_phase structured-cost
else
  run_phase "$mode"
fi
