# MRS-08N: Local hardware qualification handoff

Status: Current reference-model operator qualification NOT_RUN. GitHub acceptance remains mandatory and unchanged. See KPERF-CI-03A below for the current candidate; historical instructions are retained for evidence.
Source baseline: PR #1476, published revision `69b6aeaf5e25421d9f05e7f485e45eef494398c2`.
Purpose: reproduce the existing real authenticated inference/semantic/durable proof on the operator's machine, without replacing their normal Karen installation. This is a qualification harness, not a second runtime or deployment method.

## Evidence and blocker

GitHub job 144587297284 (run 47199620613, artifact 15771889116) executed the previous combined native diagnostic. Four scheduling arms timed out without first ordinary content (30.019, 30.015, 30.032, 30.032 seconds); structured follow-ups correctly not run. Separate structured-cost ABBA: schema and unconstrained both 0/2 terminal completions; observed prefixes 71/74 bytes and 80/83 bytes respectively, first content approximately 24.76–25.16 seconds. Installed manifest consistent with prior runs (0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0); actual loaded weights not attested. Earlier same-model native trials completed ordinary chat in approximately 16–23 seconds. Host sensitivity is supported; precise hardware cause, target-machine performance and semantic correctness are not established.

## Latest mandatory acceptance (same published baseline)

Job 144587296952 completed authenticated ordinary inference (17.960s HTTP, 17.219s gateway, 0.21ms assembly, 776/34 reported tokens). All 12 semantic calibration cases completed with valid provider contracts; raw provider 6/12, effective BeliefEngine/provider 9/12. Raw errors: missing_information, chain_conflict, reverse_inference, quantity_conflict, conditional_conflict, conditional_unknown. BeliefEngine reconciled the first three; final three remained wrong. Gate failed semantic_calibration_failed, not deadline. Follow-up isolated ordinary/structured native requests completed 14.795s/21.370s, the latter with stop and 260 observed bytes but canonical schema conformance not inspected in that native mode. Hardware acceptance cannot repair semantic errors; formal reasoning PR #1478 owns the separate general reasoning enhancement. Preserve raw AND effective calibration gates. Do not use fixture-specific corrections or label bias.

## KPERF-CI-03A — current operator hardware handoff (2026-12-13)

**Actual reference-model hardware run: NOT_RUN.** The earlier baseline below is historical. The current laboratory adapter is available on the existing unmerged candidate PR #1543, not on main. Use exact head `6bd2a5060d1e9ac13bccc8c7dd4ee18a155bc69a` for this comparison; do not substitute the acceptance staging branch (it does not contain the adapter). The most recent governed hosted failure is run 49104172327/job 151048859377: `direct_support`, 30.01732 s, one charged call, meter not exhausted, response headers not received. The local 1.5B measurements cannot settle this reference-model failure.

### 1. Prepare an isolated exact worktree

From the normal clone, fetch the existing stabilization branch. The new directory must not exist. No checkout, service, or database belonging to the normal installation is changed. Run the following commands in Bash, not an interactive shell with unknown startup state.

```bash
git fetch origin fix/kperf-kinfra-stabilization
REV=6bd2a5060d1e9ac13bccc8c7dd4ee18a155bc69a
git cat-file -e "$REV^{commit}"
git worktree add --detach "../karen-hardware-${REV:0:12}" "$REV"
cd "../karen-hardware-${REV:0:12}"
```

Run the following guard and subsequent commands together in the same Bash process. The fixed identity is deliberate. Do not change the manifest to match a newly pulled tag. A mismatch is a new candidate requiring review.

```bash
set -euo pipefail
REV=6bd2a5060d1e9ac13bccc8c7dd4ee18a155bc69a
MODEL=qwen3:4b-instruct
MANIFEST=0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0
OLLAMA_IMAGE=ollama/ollama@sha256:7e8c7ba387b11b09dcce1eff1118b1ab433564ed263434a7730c209f2ee346f4
[[ "${GITHUB_ACTIONS:-}" != true && "${CI:-}" != true ]]
[[ "$(git rev-parse HEAD)" == "$REV" ]]
[[ -z "$(git status --porcelain --untracked-files=all)" ]]
[[ -f scripts/ci/ollama_local_diagnostic.sh ]]
[[ -f scripts/ci/production-first-boot-smoke.sh ]]
[[ -f scripts/ci/ollama_live_cancellation_probe.py ]]
printf 'Reference checkout and clean worktree verified.\n'
```

### 2. Run the existing native laboratory adapter

Prerequisites: absolute Python interpreter path with `httpx` and `jsonschema`, local Docker Engine or Docker Desktop and an unused loopback port 11435. For Docker, inspect the context and ensure it is local, not an SSH/TCP remote host. Use native only when the installed Ollama binary and `lsof` are available. Native daemon version and Docker daemon image are different experimental environments. Prefer the pinned Docker backend for reference comparison; no automatic GPU selection or acceleration claim is made. Do not stop the user's Ollama service or use port 11434. Use a fresh disposable diagnostic-owned model store; downloading the pinned reference tag requires network and adequate disk.

```bash
PYTHON_BIN="$(command -v python3)"
[[ "$PYTHON_BIN" == /* && -x "$PYTHON_BIN" ]]
"$PYTHON_BIN" -c 'import httpx, jsonschema'
command -v docker >/dev/null
docker_local() { env -i HOME="$HOME" PATH="$PATH" docker "$@"; }
DOCKER_CONTEXT_NAME="$(docker_local context show)"
DOCKER_ENDPOINT="$(docker_local context inspect --format '{{.Endpoints.docker.Host}}' "$DOCKER_CONTEXT_NAME")"
[[ "$DOCKER_ENDPOINT" == unix:///* ]]
[[ -S "${DOCKER_ENDPOINT#unix://}" ]]
# Local socket presence is a preflight, not proof that a daemon cannot proxy remotely.
docker_local info >/dev/null
umask 077
EVIDENCE="$(mktemp -d "${TMPDIR:-/tmp}/karen-reference-proof.XXXXXXXX")"
run_reference() {
  local mode="$1"
  env -i HOME="$HOME" PATH="$PATH" \
    KAREN_LOCAL_PYTHON="$PYTHON_BIN" \
    KAREN_LOCAL_OLLAMA_DIAGNOSTIC=enabled \
    KAREN_LOCAL_OLLAMA_BACKEND=docker \
    KAREN_LOCAL_OLLAMA_PORT=11435 \
    KAREN_LOCAL_OLLAMA_DISPOSABLE_VOLUME=true \
    KAREN_LOCAL_EXPECTED_MANIFEST="$MANIFEST" \
    OLLAMA_CI_MODEL="$MODEL" OLLAMA_CI_IMAGE="$OLLAMA_IMAGE" \
    KAREN_LOCAL_DIAG_OUT="$EVIDENCE/$mode" \
    bash scripts/ci/ollama_local_diagnostic.sh "$mode"
}
printf 'Private evidence directory: %s\n' "$EVIDENCE"
run_reference scheduling
```

After reviewing the scheduling evidence, run `run_reference structured-cost` in the same prepared shell for the schema/unconstrained control; then `run_reference semantic-transfer-typed` for the reviewed 11-case transfer diagnostic. Each mode must have a fresh evidence directory. A failed run must be retained; do not reuse its directory or silently rerun only successful arms. For a separately labeled native Mac comparison, use `KAREN_LOCAL_OLLAMA_BACKEND=native` in the same adapter invocation, with the `lsof` and native Ollama prerequisites and a separate evidence root. Never treat the native version or an unmeasured GPU as equivalent to the pinned container.

### 3. Evidence required before advancing

- Preserve each experiment.json, trial identity.json, host-before/after.json and latency.json, plus all failure outcomes. Share only reviewed sanitized evidence; exclude daemon logs, credentials, machine-identifying paths and user data.
- Compare the four scheduling arms in their declared ABBA order; record all timeout and missing observations. The 30-second and 512-token bounds stay unchanged. Capture ordinary completion, first content, structured terminal status and actual model-manifest consistency. Compare against hosted evidence only where workload and model identities match; distinct daemon versions and host resource constraints remain confounders.
- The 11-case transfer suite measures representational fidelity independently of speed. Even 11 timely responses do not prove semantic correctness. Native diagnostic results cannot certify authenticated ChatRuntime, durable lineage, production cancellation, or CI.
- Follow with the existing production-first-boot smoke owner on a dedicated disposable Linux Docker host after the target stack/network isolation has been verified. The older example below is not approved as a current execution recipe: its CI-only latency diagnostic flag is incompatible with the current local-laboratory guard, and its bridge publication requires isolation review. Do not run it unchanged or expose an unauthenticated daemon to a shared network. The full authenticated semantic and durable proof remains required and NOT_RUN.

### Current execution record

The current agent container is Linux x86_64 without Docker or Ollama; github.com name resolution is unavailable. Therefore no daemon, GPU or operator machine was accessed, no live reference inference was attempted, and no local runtime qualification is claimed. The exact checkout guard was syntax-checked and tested in a disposable Git fixture (with only the expected SHA replaced by the fixture commit): 7/7 cases passed, covering clean exact checkout, wrong revision, CI/GitHub Actions, untracked and modified files, and missing source. Remaining commands are source-reviewed, not executed. Production HOLD.

---

## Historical operator runbook (Linux Docker Engine; superseded, do not execute unchanged)

Prerequisites: existing AI-Karen git clone, Bash, Git, Docker Engine with permission to run disposable containers, curl, Python 3, free disk for images and the 4B model. Ports 11435 and 18001 must be unused. If Docker is remote or rootless, or bridge publication is unsupported, stop at preflight and report the connectivity issue. For an NVIDIA GPU, select the optional GPU argument ONLY after verifying NVIDIA Container Toolkit; otherwise CPU results describe CPU only. Do not expose Ollama on a public interface.

Run from the existing clone root. Worktree is a separate directory and does not modify the working branch. The exact published baseline is intentional; do not substitute a floating head.

```bash
git fetch origin fix/runtime-local-only-config-contract
REV=69b6aeaf5e25421d9f05e7f485e45eef494398c2
git worktree add --detach "../karen-proof-${REV:0:12}" "$REV"
cd "../karen-proof-${REV:0:12}"
test "$(git rev-parse HEAD)" = "$REV"
```

In that worktree, run the following as a Bash script. It uses the existing first-boot harness, exact pinned CI Ollama image, same model, fresh synthetic identities and independent temporary database/cache. The Docker host-gateway binding is preflight-tested from the API image. No production secrets, volumes, Docker prune, Supabase reset, or existing stack restart. If either requested port is already occupied, choose free ports and keep the mappings consistent. Stop other heavy inference workloads voluntarily if feasible; do not stop existing services as part of the script.

```bash
set -euo pipefail
umask 077
REV=69b6aeaf5e25421d9f05e7f485e45eef494398c2
test "$(git rev-parse HEAD)" = "$REV"
MODEL=qwen3:4b-instruct
OLLAMA_IMAGE=ollama/ollama@sha256:7e8c7ba387b11b09dcce1eff1118b1ab433564ed263434a7730c209f2ee346f4
API_IMAGE="ai-karen-api:local-proof-${REV:0:12}"
PROOF_PORT=11435
SMOKE_PORT=18001
NAME="karen-local-proof-$$"
EVIDENCE="$(mktemp -d "$PWD/build-local-proof.XXXXXXXX")"
GATEWAY="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
test -n "$GATEWAY"
# CPU by default. For configured NVIDIA GPU, use: gpu=(--gpus all)
gpu=()
created=false
cleanup() {
  if [[ "$created" == true ]]; then
    docker rm -f -v "$NAME" >/dev/null || true
  fi
}
trap cleanup EXIT

git rev-parse HEAD > "$EVIDENCE/checkout.txt"
uname -sm > "$EVIDENCE/host.txt"
lscpu >> "$EVIDENCE/host.txt"
free -m >> "$EVIDENCE/host.txt"
docker version > "$EVIDENCE/docker-version.txt"

docker build --target app --build-arg PROFILE=runtime \
  --build-arg KAREN_DEPLOYED_COMMIT_SHA="$REV" \
  -t "$API_IMAGE" .
docker run -d --name "$NAME" "${gpu[@]}" \
  -e OLLAMA_NUM_PARALLEL=2 \
  -p "127.0.0.1:$PROOF_PORT:11434" \
  -p "$GATEWAY:$PROOF_PORT:11434" "$OLLAMA_IMAGE" >/dev/null
created=true
for attempt in $(seq 1 60); do
  if curl -fsS --max-time 3 "http://127.0.0.1:$PROOF_PORT/api/tags" >/dev/null; then
    break
  fi
  sleep 2
done
curl -fsS --max-time 5 "http://127.0.0.1:$PROOF_PORT/api/tags" >/dev/null
docker exec "$NAME" ollama pull "$MODEL"
docker inspect --format '{{.Id}} {{.Image}}' "$NAME" > "$EVIDENCE/daemon-before.txt"
docker image inspect --format '{{.Id}}' "$API_IMAGE" > "$EVIDENCE/api-image.txt"
capture_manifest() {
  curl -fsS --max-time 10 "http://127.0.0.1:$PROOF_PORT/api/tags" |
    docker run --rm -i --entrypoint python "$API_IMAGE" -c '
import json,sys
from ai_karen_engine.core.model_runtime.ollama_model_inventory import parse_ollama_revision_inventory
model=sys.argv[1]
payload=json.load(sys.stdin)
rows=[x for x in payload["models"] if x.get("name")==model or x.get("model")==model]
assert len(rows)==1 and rows[0].get("name")==model and rows[0].get("model",model)==model
matches=[x for x in parse_ollama_revision_inventory(payload) if x.model_id==model]
assert len(matches)==1 and matches[0].manifest_sha256 is not None
print(matches[0].manifest_sha256)
' "$MODEL"
}
capture_manifest > "$EVIDENCE/manifest-before.txt"
# Verify the exact host-gateway path used by the existing smoke harness.
docker run --rm --add-host host.docker.internal:host-gateway \
  --entrypoint python "$API_IMAGE" -c '
import json,sys,urllib.request
with urllib.request.urlopen(sys.argv[1],timeout=5) as response:
    assert sys.argv[2] in {r["name"] for r in json.load(response)["models"]}
' "http://host.docker.internal:$PROOF_PORT/api/tags" "$MODEL"

# Capture the actual cancellation/residency proof on the isolated daemon first.
# Host networking is Linux-only. No GITHUB_ACTIONS/RUNNER_ENVIRONMENT spoofing.
docker run --rm --network host --entrypoint python \
  -v "$PWD/scripts/ci:/proof:ro" -v "$EVIDENCE:/evidence" \
  "$API_IMAGE" /proof/ollama_live_cancellation_probe.py \
  --base-url "http://127.0.0.1:$PROOF_PORT/v1" --model "$MODEL" \
  --timeout-seconds 120 --report /evidence/cancellation.json \
  2>&1 | tee "$EVIDENCE/cancellation.log"

# Existing production harness owns bootstrap, migrations, authentication,
# ordinary chat, semantic calibration and durable lineage. Keep every gate.
set +e
KAREN_SMOKE_API_IMAGE="$API_IMAGE" \
KAREN_SMOKE_API_PORT="$SMOKE_PORT" \
KAREN_SMOKE_LIVE_MODEL_BASE_URL="http://127.0.0.1:$PROOF_PORT/v1" \
KAREN_SMOKE_LIVE_MODEL_PROVIDER=ollama-local \
KAREN_SMOKE_LIVE_MODEL_NAME="$MODEL" \
KAREN_SMOKE_LIVE_MODEL_TIMEOUT_SECONDS=120 \
KAREN_SMOKE_ONLY_OLLAMA_SETTINGS=true \
KAREN_SMOKE_DUAL_STRATEGY_LIVE_PROOF=true \
KAREN_SMOKE_DURABLE_STRATEGY_LIVE_PROOF=true \
KAREN_SMOKE_VERIFIED_DURABLE_STRATEGY_LIVE_PROOF=true \
bash scripts/ci/production-first-boot-smoke.sh 2>&1 | tee "$EVIDENCE/smoke.log"
statuses=("${PIPESTATUS[@]}")
set -e
printf '%s\n' "${statuses[0]}" > "$EVIDENCE/smoke-exit.txt"
test "${statuses[1]}" -eq 0
docker inspect --format '{{.Id}} {{.Image}}' "$NAME" > "$EVIDENCE/daemon-after.txt"
capture_manifest > "$EVIDENCE/manifest-after.txt"
cmp "$EVIDENCE/manifest-before.txt" "$EVIDENCE/manifest-after.txt"
cmp "$EVIDENCE/daemon-before.txt" "$EVIDENCE/daemon-after.txt"
# Capture bounded native latency only on a failed smoke; the opt-in diagnostic
# is non-authoritative and unloads this disposable model, never the user's daemon.
if [[ "${statuses[0]}" -ne 0 ]]; then
  docker run --rm --network host --entrypoint python \
    -e KAREN_CI_OLLAMA_LATENCY_PROOF=enabled \
    -v "$PWD/scripts/ci:/proof:ro" -v "$EVIDENCE:/evidence" \
    "$API_IMAGE" /proof/ollama_live_cancellation_probe.py \
    --diagnose-latency --base-url "http://127.0.0.1:$PROOF_PORT/v1" \
    --model "$MODEL" --timeout-seconds 30 \
    --expected-manifest "$(cat "$EVIDENCE/manifest-after.txt")" \
    --report /evidence/native-latency.json \
    2>&1 | tee "$EVIDENCE/native-latency.log" || true
fi
printf 'Evidence: %s\n' "$EVIDENCE"
exit "${statuses[0]}"
```

## Evidence and acceptance

Do not infer success from a diagnostic exit code. A successful qualification requires unchanged manifest/daemon identity, the expected cancellation and survival/reload assertions, authenticated discovery/save/unforced ordinary inference with actual ollama-local model and no fallback, full 12-case raw AND effective semantic calibration, independent direct/verify/stream paths, durable lineage and verified durable proof. Smoke must exit zero with `PRODUCTION OLLAMA SETTINGS-TO-RUNTIME LIVE PROOF PASSED`; preserve each intermediate marker and structured outcome. A 120-second outer smoke transport allowance does not extend the governed 30-second inference deadline.

Return checkout SHA, host CPU/RAM and GPU type/VRAM (if present), selected CPU/GPU run mode, model and manifest before/after, image identities, cancellation report, smoke exit, sanitized proof JSON and any failure codes, elapsed times and native diagnostic JSON. Inspect logs locally before sharing; remove tokens, cookies, credentials, private IDs, prompts and private paths. Do not send .env or raw production logs. Installed manifest is provenance, not executed-weight attestation. CPU vs GPU runs are distinct environments; don't pool timings.

If setup fails, report the failing command and sanitized error rather than changing security flags or deadlines. If smoke fails before calibration, record that stage; later durable gates are not run, not passed. If local smoke succeeds while hosted CI fails, record target-machine evidence independently; no automatic CI waiver, merge or production release. The compact-envelope comparison remains a separate synthetic diagnostic on the successor, not a production protocol. Do not spoof hosted runner flags on your machine.

Cleanup removes only the named disposable Ollama container (including its anonymous volume) and the existing smoke harness cleans its named containers/network. The existing smoke script may leave anonymous volumes; do not globally prune. Preserve evidence and image for re-run. Remove the worktree only after moving evidence elsewhere and reviewing its status. No reset of the normal checkout/database.

After isolated proof, separately verify your real running installation with its actual settings and authorized account: `docker compose ps`, `curl -fsS http://localhost:8000/health/live`, browser at `http://localhost:8010`, model Settings discovery/save and ordinary chat, then a real premise-based reasoning journey and persisted transcript after refresh. Do not run disposable proof code directly in a real tenant. A successful isolated smoke does not certify the installed user-facing stack.

Commands source-reviewed against the published workflow and smoke harness. Operator run NOT RUN. Production HOLD.

## MRS-09D.2 independent installed-model switching (candidate; not run)

After the original mandatory single-model qualification has been recorded, use a separate disposable smoke invocation with two explicitly installed, distinct model manifests. Do not run this on a shared consumer or production installation. Reuse the daemon/image/API/bootstrap setup above, install the second chosen model on that disposable daemon, and supply the existing smoke environment with `KAREN_SMOKE_ONLY_OLLAMA_SETTINGS=true`, `KAREN_SMOKE_OLLAMA_SWITCH_MODEL=<exact second installed tag>`, explicit `KAREN_SMOKE_LIVE_MODEL_NAME`, and all three dual/durable/verified strategy flags false. The original mandatory semantic proof remains unchanged and must run separately. The existing authenticated Settings script executes A→B→A with fresh sessions and normal nonfallback completion; it fails on absent/matching manifest identities, manifest drift or any failed transition. The disposable smoke owner cleans up its stack even on failure; do not treat an unfinished transition as restored or successful. Installed manifests do not attest executed weights. No host/container or restart qualification implied.
