# KWS-01B.1 — trusted OpenSandbox fixture qualification

Status: SOURCE_CANDIDATE, live NOT_RUN. Related [workspace continuity PR #1484](https://github.com/agustealo/AI-Karen/pull/1484). KCON-520 remains unchecked. Independent source branch preserves the qualified documentation head; reconcile the wiki and canonical KCON ledger after review. No runtime imports, chat/plugin changes, deployment or dependency installation.

## Candidate and prerequisites

- OpenSandbox 1.3.0 candidate, upstream source 8408f65fbee36f6ffc04f04569ecb8cb3164983f; annotated release tag and build-source discrepancy recorded in #1484. Published core image digests and SDK/server wheel checksums are recorded in [candidate inventory](../../scripts/ci/opensandbox_candidate.json). They establish expected identity only; artifact bytes, provenance, transitive locks and native platform manifests remain unverified.
- Dedicated disposable Linux test host, local Docker Unix socket, installed Kata OCI runtime, no production workloads, no user data/credentials and no access to Karen services. Only use a dedicated sandbox server API key. The harness does not install or start the provider, pull images, modify firewall rules or run operator-provided code.
- Upstream [configuration](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/server/configuration.md) and [network security](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/docs/guides/network-security.md) document gVisor incompatibility with integrated egress. Candidate: explicit Kata + bridge + dns+nft; no fallback to runc.
- Loopback server and guest ports; digest-pinned workload, execd and egress images already present for the native architecture. No host binds, no privileged workload, NET_ADMIN and NET_RAW dropped, no-new-privileges, finite PID/CPU/memory limits. Supplied TOML must be actual server configuration; its validation is not proof of how server launched. Independently observe Docker workload configuration AFTER allocation and BEFORE fixed fixture commands; not an admission boundary for hostile images.
- Private IPv4 address bound on dedicated host for controlled TCP canary. Positive control is host-side only, not an unfiltered guest baseline.
- Python 3.11+, isolated environment with verified opensandbox==1.3.0 and resolved dependencies. Set OPEN_SANDBOX_API_KEY outside shell history. Run from repo root:

```bash
python scripts/ci/opensandbox_trusted_fixture.py \
  --dedicated-lab --config "$LAB_CONFIG" --image "$VERIFIED_PYTHON_IMAGE" \
  --arch amd64 --canary-ip "$LAB_PRIVATE_IP" --sdk-wheel "$VERIFIED_SDK_WHEEL"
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

## KWS-01B.2 — release identity and supply-chain evidence (2026-12-04)

- Published BOM pins server, execd and egress; the fixture now rejects unrelated digest-pinned execd/egress images. Server image is an inventory candidate, not proof of the running management process. The lab may use a separately reviewed server wheel instead; establish actual launch provenance separately. A matching local SDK wheel hash is required before SDK import; it does not attest the installed files or transitive dependencies.
- [Build-to-tag comparison](https://github.com/opensandbox-group/OpenSandbox/compare/380db891f9aa135b237a4dcc77fb95cd75394e71...8408f65fbee36f6ffc04f04569ecb8cb3164983f) is three commits ahead, including finalized BOM and substantive execd cgroup QoS changes. Do not assume tag equals build source. Nine inspected fixture-facing Python/config/package files have identical Git blobs at both revisions; execd and isolated API differences remain relevant for later qualification. No binary reproduction performed.
- [Upstream release verification](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/docs/community/release-verification.md) explicitly reports umbrella signing/provenance gaps; [#2463](https://github.com/opensandbox-group/OpenSandbox/issues/2463) tracks the issue. No signature waiver. PyPI shows published SDK/server 1.3.0 wheels without provenance. The 1.3.0 interpreter SDK is declared in the BOM but its exact published artifact was not independently recovered; not needed for this low-level fixed fixture. No fallback or dependency installation.
- [Server package metadata](https://github.com/opensandbox-group/OpenSandbox/blob/380db891f9aa135b237a4dcc77fb95cd75394e71/server/pyproject.toml) requires FastAPI >=0.137.0; Karen [requirements.txt](https://github.com/agustealo/AI-Karen/blob/ed02bc348f967cabfe9e8955572150696a61b9dd/requirements.txt) pins 0.136.1. Keep control plane separate; never install the server into Karen's runtime. SDK httpx constraints include Karen's 0.28.1, but full resolution is NOT_RUN. No changes to production requirements.
- Required before distribution: obtain actual release asset and validate SHA-256; compare bytes to versioned BOM; resolve and validate OCI manifests and native platform child digests; verify signatures/attestations or qualify a reviewed independently built release from a pinned source with reproducible inputs and signed provenance. Obtain complete hash-locked transitive wheel sets per target; scan actual images and dependency closure, produce SBOM/license notices, qualify workload image and Kata host/runtime dependencies. No vulnerability or license clearance claimed. No production activation. Real host tests and KCON-520 remain NOT_RUN/unchecked.

## KWS-01B.2B — download-only identity checks

Run `python scripts/ci/verify_opensandbox_artifacts.py --report opensandbox-identity.json --provenance` in a clean qualification environment. CI performs the same command after offline regression checks; it uses only a read-only GitHub token and public endpoints. No wheel is installed or extracted, no container layers are downloaded or executed, no Docker or privileged runner is needed. Downloads are bounded, TLS origins restricted, authenticated redirects denied. Report independent results for BOM bytes, SDK/server wheel hashes and core image indexes plus their declared Linux AMD64 and ARM64 child manifests. Child manifests are verified by digest and descriptor size, not native runtime proof. GitHub attestation verification is repository-scoped, not source-build binding; OCI bundle verification is attempted, Cosign explicitly NOT_RUN. No verified attestation claim on nonzero return or unavailable tooling. Identity success is not provenance clearance; no signature waiver. A missing artifact or mismatch fails the identity job; partial results still uploaded. No automatic fallback to alternate tags or registries. Dependency closure, actual layer contents, SBOM, vulnerability scan, source-build signing, workload image, Kata and live execution remain outstanding. Do not enable production.

Timeout qualification uses the pinned upstream foreground `CommandTimeout` classification and matching terminal status, with a five-second deadline and bounded observed host/provider elapsed duration. The detached command path does not reliably classify timeout reasons. This checks explicit provider evidence rather than treating any nonzero exit as timeout. Independent process-tree proof still required. Regression covers early and unrelated nonzero outcomes. See [upstream timeout tests](https://github.com/opensandbox-group/OpenSandbox/blob/380db891f9aa135b237a4dcc77fb95cd75394e71/components/execd/pkg/runtime/command_timeout_test.go).
