# Delivery roadmap and acceptance

KWS slice identifiers are subordinate design work packages mapped to the existing [KCON living ledger](../../capabilities/copilotkit-execution-plan.md), not a replacement checklist. All are PROPOSED / NOT ACCEPTED at baseline. Update applicable KCON rows in the same implementation PR, retaining existing IDs.

| Slice | Scope / exit evidence | KCON |
|---|---|---|
| KWS-01A | Pin main, open PR overlap, exact source/caller/config/tests map; classify legacy paths and existing local-compute | 004, 520 |
| KWS-01B | Pin OpenSandbox server, SDK, execd, image digests, backend, license/SBOM/CVEs; real allocate/inspect/command/file/stop/destroy, native arch evidence | 520, 602 |
| KWS-01C | Narrow lifecycle/ownership/profile/lease/error contract through existing owner; strict inputs and unsupported denial | 520, 471 |
| KWS-01D | Optional authenticated local Compose profile, disabled/offline first-boot parity; no raw socket exposed to app/guest | 520, 920 |
| KWS-01E | Original admission and meter, enforced default-deny egress, quotas, cancellation and cleanup; hostile tests | 520, 602, 604 |
| KWS-01F | Artifact admission, bounded import/export, digest and readback; text first, binary only after qualification | 480, 530, 760 |
| KWS-02A/B | Small authenticated prompt-to-Python calculation and verified artifact; failure/stop/reload; no sandbox for ordinary chat | 210, 520, 770, 930 |
| KWS-02C | Approved first-party plugin consumes same workspace path, no raw infrastructure privileges | 500, 520 |
| KWS-03A/B | Playwright browser and Agent Desktop candidate in controlled profiles; observed state, stale-target fences, stop/takeover, separate external-effect approvals | 520, 602, 604, 901 |
| KWS-03C | Existing Medusa specialist delegates with shared budget, scoped artifacts, cancellation and durable terminal status | 470–472, 480, 604 |
| KWS-04A | Developer workspace with authorized repo read/build/test and independently verified outputs; no implicit PR/merge/deploy | 480, 520, 602 |
| KWS-04B | Persistent project state, snapshot/volume compatibility, retention, restart, erasure, reconciliation | 244, 471, 520 |
| KWS-04C | Demonstration/skill rehearsal and approved reuse; memory/authority negative tests | 230, 240, 472 |
| KWS-05A | Pools, credential proxy, Kubernetes/microVMs, tenant isolation, utilization and cost measurement by profile | 520, 602, 650–651 |
| KWS-05B | License and supply-chain, packaging/upgrade/rollback, native AMD64/ARM64, independent review and exact-head release acceptance | 920, 930 |

## Profiles and milestones
0.1 experimental: ephemeral isolated compute; 0.2 governed alpha: authenticated end-to-end Python + artifacts; 0.3 consumer alpha: controlled browser/desktop and task UX; 0.5 beta: recovery and native ARM proof; 1.0 only after all declared deployment-specific acceptance. Proposed milestones, not versions already shipped. Initial local profile must work without Kubernetes, required cloud accounts or mandatory model provider. Do not enable runc for hostile workloads just to achieve a passing test; choose qualified stronger isolation or defer. Evaluate host CPU/RAM/disk and native AMD64/ARM64 independently.

## Mandatory reference workflows
| ID | Test and independent assertion |
|---|---|
| W01 | Allocate/inspect/destroy; provider confirms resource state |
| W02 | Python calculation; independent numeric expected result |
| W03 | CSV; known totals and verified input digest |
| W04 | Chart; validated image and stored readback |
| W05 | Document; content and format verified (only once binary path qualifies) |
| W06 | Unauthorized artifact, no bytes or metadata leaked |
| W07 | Default-deny egress including protected internal services, no connection |
| W08 | Parent deadline, actual command stopped |
| W09 | Cancel parent run, revoked lease and confirmed provider termination or honest cleanup_pending |
| W10 | Cross-tenant/owner and stale lease attempts denied |
| W11 | Worker crash/restart reconciled, no automatic uncertain-effect replay |
| W12 | Persistence outage, no false terminal success |
| W13 | Provider disabled/unavailable; ordinary chat and first boot unaffected |
| W14 | Native AMD64/ARM64 per advertised profile, no undisclosed emulation |
| W15 | Missing isolation prerequisite, no fallback to weaker backend |

Advanced: malicious webpage/visual instructions, target revision changes, approval-bound form submission, concurrent takeover, credential revocation, snapshot restore/delete, pool sanitization, plugin provenance and multi-agent artifact exchange. Verify external state independently; a successful click/command is not completion. Measure p50/p95 cold/warm latency, memory/CPU/disk/network, action/model calls, cancellation, cleanup and cost. Set thresholds after real baseline; zero unauthorized access, duplicate consequential effect, silent downgrade or false success in required tests.

## Release gates
Relevant unit/regression/architecture tests; real OpenSandbox + PostgreSQL integration; hostile isolation tests; signed-in browser journey; exact-head relevant CI and independent review; postmerge checks; production first-boot and disabled profile; SBOM/licenses and rollback. Record commands, SHA, environment, result and skipped cases. No mocked or skipped test qualifies real workload; no merge/deployment gate bypass. Actual UI readiness comes from host observations; no inert controls or invented progress. Use existing traces/metrics without secret content or high-cardinality identities in labels.
