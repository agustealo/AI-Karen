# Continuity runbook and evidence register

## Current checkpoint — 2026-12-04
- Baseline main: `ed02bc348f967cabfe9e8955572150696a61b9dd` (merged #1480 native composer discovery).
- Enumerated recursive source inventory: 4,481 blobs; not a complete source/caller audit.
- Open PR #1482: `e93405b83e667298c35d4a5e1a4d55e79ae130ca`, plugin parent deadline and KCON ledger changes. #1483: `ff330047d1670bd78ead36b2cbd0406a164b2bfa`, draft Knowledge plan and developer README. Both inspected for changed paths, not qualified or merged here.
- Canonical KCON-520 remains unchecked. This wiki links it without duplicating or changing its status. Do not edit concurrent KCON/README changes unnecessarily; reconcile after relevant PRs land.
- OpenSandbox upstream docs refreshed 2026-12-04; exact package/image release pin and tests outstanding.
- No installation, runtime invocation, test execution, migrations or config changes performed for this documentation checkpoint. No production capability claimed.

| Evidence | Classification | Reference / next proof |
|---|---|---|
| Legacy code execution unavailable | INSPECTED_SOURCE | [architecture](ARCHITECTURE.md); actual ingress/composition trace |
| Historical sandbox limits best-effort | INSPECTED_SOURCE | caller trace + isolation denial |
| Plugin trust/executor and Medusa contracts | INSPECTED_SOURCE | original issued admission, real cancellation |
| Persona presentation boundary | INSPECTED_SOURCE | authority-denial regression in real workflow |
| ArtifactStore bounded text contract | INSPECTED_SOURCE | actual owner-active import/export readback |
| OpenSandbox lifecycle and backend support | DOCUMENTED_UPSTREAM | [matrix](CAPABILITIES.md); pin/boot |
| Default-deny egress, stronger isolation, ARM | UNPROVEN | native hardware + hostile tests |
| Commercial redistribution | UNPROVEN | version-specific notices, SBOM and guest license review |
| Consumer workspace and proprietary uses | PROPOSED | [roadmap](ROADMAP.md); real user journeys |

## Next eligible work
KWS-01A: recover latest main/PRs/checks, trace CodeExecutionService and sandbox callers, ToolService/ExtensionExecutionService, direct/local-compute and Medusa admission, resource and artifact contracts. Produce precise owner/caller/wiring/test map, no duplicate implementation. In parallel KWS-01B may pin candidate SDK/server/execd/image/backend and gather isolated real runtime evidence outside release-critical work. Missing target runtime/hardware is a blocker for that proof, not permission to claim success or halt independent audit. Select smallest governed code-interpreter vertical slice only after its security prerequisites are satisfied.

## Every session
1. Read this checkpoint, manifest, roadmap, architecture, and existing KCON rows. Fetch live main, PR heads and CI. Check overlap before branching.
2. Trace real callers and configuration, dependencies, migrations, tests and actual SDK types. Reuse first; consolidate before extending.
3. Select smallest eligible unfinished gate. Record evidence, decisions and explicit deferrals. If blocked, identify prerequisite and independent work.
4. Implement only authorized slice; focused regression, negative cases and real integration as applicable.
5. Update this register and relevant canonical KCON rows in same implementation PR, including failed/skipped tests. Record exact head and review. Do not replace this wiki with a second plan.
6. After eligible merge, verify main and postmerge runs. Keep deployment/consumer acceptance separate. Record next slice.

## Handoff record template
- Slice / objective / acceptance:
- Main baseline / relevant open PRs / ownership and overlap:
- Candidate upstream SHA, versions, image digest, license / deployment profile:
- Branch / PR / exact head / changed paths:
- Reuse, removal and security review:
- Commands / environment / tests and failures (real vs mocked):
- Runtime outcome / independent verification / cancellation and cleanup:
- CI links / review / merge SHA / postmerge evidence:
- Blocker, residual risks, decisions and smallest next step:

No status promotion without evidence. The documentation branch itself requires normal review/CI; it does not authorize execution or deployment.


## KWS-01A/B follow-up — 2026-12-04 (SOURCE_INSPECTED, runtime NOT_RUN)

Main remains `ed02bc348f967cabfe9e8955572150696a61b9dd`. Reused #1484 rather than creating a competing branch. #1482 at `e93405b83e667298c35d4a5e1a4d55e79ae130ca` changes ChatRuntime, DirectCapabilityExecutor, response contracts, tests, plugin CI and KCON ledger. #1483 at `ff330047d1670bd78ead36b2cbd0406a164b2bfa` changes Knowledge development docs. Neither overlaps this continuity file. Do not qualify or merge either from this checkpoint. Previous #1484 head `f7dddff37235f40536a83aef5fc62be986333393`: dev-fast success; [Main Quality gate](https://github.com/agustealo/AI-Karen/actions/runs/47381640677/job/145211040483) failed explicitly because ACCEPTANCE_REQUESTED=false; prerequisites skipped. Not a runtime test failure; no acceptance inherited by a new head.

### Narrowed owner/ingress trace

| Pinned source | Observed behavior | Implementation constraint |
|---|---|---|
| [Production tool catalog](../../../src/ai_karen_engine/tools/__init__.py) | Six lazy-loaded built-in factories, including DataAnalysisTool; interpreters exported as compatibility subpackage, not registered by this factory | Preserve deterministic bounded tools; no blanket migration of computation. Registry presence alone is not execution permission. |
| [ToolService](../../../src/ai_karen_engine/services/tooling/tool_service.py), lines 671–748 | Resolves actual tool, disables cache for governed calls, checks workflow_local_compute flag, exact registered name and metadata; web_search has its own governed admission requirement | Do not treat booleans or tool metadata as issuer-bound workspace authority. Require original authenticated context, plan and shared meter at allocation and final execution. |
| [Generic tool HTTP ingress](../../../src/ai_karen_engine/api_routes/tools/tools.py), lines 150–179 | Constructs ToolInput from parameters and user context, overwrites identity/tenant/roles, calls ToolService directly | New execution must deny this generic path absent original admission. Verify mounting/auth dependency and all callers before declaring an exploitable defect. |
| [ExtensionExecutionService](../../../src/ai_karen_engine/extensions/executor.py), lines 390–460 | Validates scope/schema/budget; refuses untrusted or non-IN_PROCESS modes before resolving handler | Keep denial intact. Trusted adapter may request separately isolated workloads; uploaded third-party plugins remain quarantined. |
| [Legacy interpreter exports](../../../src/ai_karen_engine/tools/interpreters/__init__.py) | Exports Python, Docker, subprocess and IPython interpreters | Compatibility presence is not live registration; trace imports and wiring before removal. |
| [PythonInterpreter](../../../src/ai_karen_engine/tools/interpreters/python_interpreter.py) | Executes compiled code in-process; import list includes OS, filesystem and network modules | Not an isolation boundary; no arbitrary model code here. |
| [SubprocessInterpreter](../../../src/ai_karen_engine/tools/interpreters/subprocess_interpreter.py) | Host subprocess execution of shell/Python/Node; command whitelist and environment controls | Not a tenant/host isolation boundary. Never use as fallback. |
| [DockerInterpreter](../../../src/ai_karen_engine/tools/interpreters/docker_interpreter.py) | Direct Docker CLI, mutable default image tags, configurable network | Do not revive as alternative execution authority; inspect full invocation/callers before migration. |
| [LangGraph tool node](../../../src/ai_karen_engine/core/langgraph_orchestrator/nodes/tool_exec.py) | Existing graph tool entrypoint; local-compute admission must be traced downstream | Graph does not confer general-purpose execution; verify actual issuer and meter. |

Existing [governed tool receipts](../../../tests/agent_medusa/test_governed_tool_receipts.py) and [cache contract](../../../tests/services/test_governed_tool_cache_contract.py) are regression candidates, not workspace tests. KCON-520 stays unchecked. Exact code search returned zero even for known symbols; this search is not negative reference proof. No dead code deletion authorized. Remaining KWS-01A: complete local-compute delegation and actual composition/mount paths, full interpreter/sandbox callers, auth and cancellation, tests/config variants and provider registration ownership.

### Upstream candidate and version evidence

- [Release 1.3.0](https://github.com/opensandbox-group/OpenSandbox/releases/tag/release-1.3.0), published 2026-11-30. Release notes state server, CLI and SDK packages publish at 1.3.0; platform images carry release-1.3.0. Candidate only.
- Annotated tag object `d3791ea15cf368e004152ebc97fc9fa8646ca74e` resolves to [source commit 8408f65fbee36f6ffc04f04569ecb8cb3164983f](https://github.com/opensandbox-group/OpenSandbox/commit/8408f65fbee36f6ffc04f04569ecb8cb3164983f). GitHub tag verification reports unsigned; annotation separately names build source `380db891f9aa135b237a4dcc77fb95cd75394e71`. Reconcile actual image/wheel provenance before locking; source tag does not attest binaries.
- [Sandbox Python SDK](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/sdks/sandbox/python/pyproject.toml): package opensandbox, Python >=3.10, Pydantic >=2.4.2,<3, httpx >=0.27,<1, optional pool Redis >=5,<6. [Code interpreter SDK](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/sdks/code-interpreter/python/pyproject.toml): opensandbox-code-interpreter, requires opensandbox >=1.3.0,<2. Both Apache-2.0 headers; alpha classifiers. Candidate exact package versions 1.3.0 each, not installed or dependency-resolved. Do not add pool extra by default.
- [Pinned Docker config](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/server/opensandbox_server/examples/example.config.toml) uses execd:v1.1.0 and egress:v1.1.7 examples, optional API key and bridge networking. Example versions are not approved release digests. Reject insecure startup, public guest ports, unsupported egress/stronger-runtime combination, arbitrary host mounts and unqualified image selection.
- [Pinned API compatibility](https://github.com/opensandbox-group/OpenSandbox/blob/8408f65fbee36f6ffc04f04569ecb8cb3164983f/docs/api/implementation-compatibility.md) separates lifecycle, execd, diagnostic and egress APIs; PTY extension is not fully covered by execd OpenAPI. Do not equate lifecycle connectivity with execution, isolation, cancellation or authorization.

### Real qualification prerequisite

Temporary assistant execution environment checked with uname -m, command -v docker/podman, test -e /dev/kvm, test -S /var/run/docker.sock, and Python importlib.util.find_spec("opensandbox"): x86_64, no Docker/Podman executable, no KVM, no Docker socket, SDK absent. Cannot provision a real workspace here. No package install, image pull, runtime test, CI runtime test or ARM proof performed. User workstation or dedicated qualified CI host is required; no insecure runtime fallback.

Next: resolve exact image digests, wheel hashes, build-source discrepancy, dependency compatibility and SBOM/licenses; qualify local isolated Docker profile with private authenticated control/data planes and demonstrable no-egress, no-peer/internal-service reachability; allocate/inspect/execute known numeric fixture and bounded file roundtrip; enforce original deadline, actual stop and destroy; capture observed provider identity and cleanup, then repeat native ARM64. Only after that evidence and KWS-01A closure select narrow authenticated Python vertical slice. Preserve normal chat and all existing retirement/denial gates. No production enablement, no new service or registry, no changes to KCON status.

## KWS-01B.2B — 2026-12-04

#1484 externally merged at `ff626700cf464c58db94f017f1723b91547bca1d`; #1485 reconciled with that main revision without force-push. Previous #1485 head `b5eb3bbbc2add6e741585b40f75250b09e49f23e` had 10/10 offline methods and DEV_FAST passed, full acceptance unrequested. New revision adds download-only BOM/wheel/OCI manifest verifier and offline regressions; published core candidates bound to the existing inventory. No execution or installation of upstream artifacts. Exact-head results pending at commit time; identity/provenance are distinct, production acceptance false. KCON-520 unchecked. See [fixture runbook](../../development/KWS_OPENSANDBOX_TRUSTED_FIXTURE.md) and #1485 for subsequent evidence. Postmerge main checks were still running at inspection. No new PR or runtime changes.

### KWS-01B.2B executed evidence and timeout review correction

At exact head `12103735da8c28ee13736a3eedf5b760e0d55bef`, offline 15/15 methods passed ([logs](https://github.com/agustealo/AI-Karen/actions/runs/47388252134/job/145234333529)); DEV_FAST passed. [Download-only job](https://github.com/agustealo/AI-Karen/actions/runs/47388252134/job/145234449593) verified all six identity groups, including six native-platform child manifest bytes. Retrieved report artifact 15866939334; archive SHA-256 5e0acdf1c312383a08a14cb4f89846268b83ef1e21661d6fd37ae90144acd4a0 matched published archive digest. BOM 5401 bytes, SDK wheel 746961, server wheel 474330; all five GitHub attestation attempts not_verified; Cosign, layers, dependency closure, native execution not_run. No publisher/build provenance clearance. Child manifest digests remain in the report, not production configuration. Main Quality acceptance unrequested. Automated review identified prior detached timeout fixture could accept unrelated nonzero exit. Pinned upstream foreground command path explicitly classifies deadline kills, while detached path does not. Corrected fixture requires foreground CommandTimeout, matching status identity, terminal signal exit, exact configured timeout reason and bounded host/provider elapsed duration; regression rejects early or unrelated errors. New head requires fresh CI and review. No live provider test. KCON-520 unchecked; production HOLD.
