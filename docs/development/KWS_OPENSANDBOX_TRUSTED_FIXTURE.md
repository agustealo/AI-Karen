# KWS-01B.1 — trusted OpenSandbox fixture qualification

Status: SOURCE_CANDIDATE, live NOT_RUN. Related [workspace continuity PR #1484](https://github.com/agustealo/AI-Karen/pull/1484). KCON-520 remains unchecked. Independent source branch preserves the qualified documentation head; reconcile the wiki and canonical KCON ledger after review. No runtime imports, chat/plugin changes, deployment or dependency installation.

## Candidate and prerequisites

- OpenSandbox 1.3.0 candidate, upstream source 8408f65fbee36f6ffc04f04569ecb8cb3164983f; annotated release tag and build-source discrepancy recorded in #1484. Obtain and verify precise artifact provenance, wheel/dependency hashes and platform-specific image digests before installation. No image digests were established here.
- Dedicated disposable Linux test host, local Docker Unix socket, installed Kata OCI runtime, no production workloads, no user data/credentials and no access to Karen services. Only use a dedicated sandbox server API key. The harness does not install or start the provider, pull images, modify firewall rules or run operator-provided code.
- Upstream [configuration](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/server/configuration.md) and [network security](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/docs/guides/network-security.md) document gVisor incompatibility with integrated egress. Candidate: explicit Kata + bridge + dns+nft; no fallback to runc.
- Loopback server and guest ports; digest-pinned workload, execd and egress images already present for the native architecture. No host binds, no privileged workload, NET_ADMIN and NET_RAW dropped, no-new-privileges, finite PID/CPU/memory limits. Supplied TOML must be actual server configuration; its validation is not proof of how server launched. Independently observe Docker workload configuration AFTER allocation and BEFORE fixed fixture commands; not an admission boundary for hostile images.
- Private IPv4 address bound on dedicated host for controlled TCP canary. Positive control is host-side only, not an unfiltered guest baseline.
- Python 3.11+, isolated environment with verified opensandbox==1.3.0 and resolved dependencies. Set OPEN_SANDBOX_API_KEY outside shell history. Run from repo root:

```bash
python scripts/ci/opensandbox_trusted_fixture.py \
  --dedicated-lab --config "$LAB_CONFIG" --image "$VERIFIED_PYTHON_IMAGE" \
  --arch amd64 --canary-ip "$LAB_PRIVATE_IP"
```

Repeat with arm64 on actual ARM64 hardware. Record host kernel/Kata versions, image provenance, actual runtime and exact repository revision alongside JSON report. Do not publish API keys, raw Docker inspect output, provider exception bodies or private config.

## Evidence and limits

Tests management API missing/invalid/valid credentials; actual workload identity, image, resource settings, sidecar image and loopback publication; deny-policy readback; numeric output 5050; streamed bounded byte roundtrip and digest; one controlled TCP denial probe; provider-reported timeout and interruption terminal status; lifecycle deletion and observed workload, sidecar and runtime-volume disappearance. Cleanup has separate bounded attempt; unknown create outcomes require reconciliation by run label and provider TTL, not blind retry.

Passing is only trusted_fixture_passed with production_acceptance=false. Not broad egress proof, data-plane auth certification, malicious workload isolation, native execution attestation, kernel escape proof, process-tree termination proof, disk quota enforcement, full supply-chain clearance or authenticated Karen runtime integration. Docker runtime names and image architecture metadata alone do not prove VM isolation or native execution. Separately establish launch provenance, guest baseline reachability, peer/internal-service and external egress tests (TCP/UDP/DNS/IPv6), direct execd authentication, actual provider process termination, orphan recovery and strong isolation under hostile workloads. Never expose this harness as a Karen tool or service.

## Offline checks

```bash
python -m py_compile scripts/ci/opensandbox_trusted_fixture.py
python -m unittest discover -s tests/ci -p test_opensandbox_trusted_fixture.py -v
```

Dedicated offline CI runs source-only checks on applicable PRs. No privileged host workflow is triggered. No mocks qualify a live provider. Real qualification remains blocked on verified images, compatible dedicated host and execution. Existing main and review gates remain intact.
