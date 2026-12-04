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
