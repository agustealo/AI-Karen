# Capability matrix and product use cases

All entries are proposed Karen uses; upstream features are DOCUMENTED_UPSTREAM unless exact version and real runtime evidence are recorded. Official references: [repo](https://github.com/opensandbox-group/OpenSandbox), [architecture](https://github.com/opensandbox-group/OpenSandbox/blob/main/docs/architecture/index.md), [API](https://github.com/opensandbox-group/OpenSandbox/blob/main/docs/api/index.md), [compatibility](https://open-sandbox.ai/api/implementation-compatibility), [configuration](https://github.com/opensandbox-group/OpenSandbox/blob/main/docs/getting-started/configuration.md), [releases](https://github.com/opensandbox-group/OpenSandbox/releases). These moving docs were reviewed 2026-12-04; pin actual release/commit and images in KWS-01B.

| Feature | Karen use | Gate / caveat |
|---|---|---|
| Create/list/inspect/delete/renew | Ephemeral workspace lifecycle | P0 ownership, expiry, cleanup |
| Commands, bounded output streams, files | Compute and artifact processing | P0 scoped broker; no raw pass-through |
| CPU/memory/disk/process limits | Resource budgets | P0 measure real enforcement |
| Network policy/authenticated endpoints | Private compute and approved destinations | P0 prove backend-specific controls; reject insecure configuration |
| Code interpreter / Python image | Calculations, CSV, analysis, charts | P1 controlled package inventory and independent results |
| Browser/desktop examples | Playwright / Agent Desktop candidates | P1 drivers need separate proof, not included automatically |
| Port endpoints, preview, PTY | UI interaction and developer work | P1/P2 session-scoped proxy; no public ports |
| Pause/resume, snapshots, volumes | Retained project continuity | P2 backend-specific; no snapshot assumption |
| Templates | Curated environment profiles | P2 reference Docker template API returns 501; use approved image config initially |
| Pools | Lower startup latency | P2 prove sanitization; some pool modes reject per-allocation egress |
| Credential proxy | Scoped external access | P2 experimental/backend-dependent; existing Vault is authority |
| Kubernetes/Fast Sandbox microVM | Enterprise/managed scaling | P3 separate qualification, KVM/hardware/network constraints |
| Auto-pause/wake | Reduce idle overhead | P3 verify version support; never replay uncertain action |
| Evaluation workloads | Agent/code/model benchmarks | P2 existing evaluation owner |
| Confidential execution | Enterprise candidate | P3 evaluate, not promised upstream or Karen capability |

Consult [compatibility](https://open-sandbox.ai/api/implementation-compatibility) and [egress proxy](https://github.com/opensandbox-group/OpenSandbox/blob/main/docs/guides/egress-upstream-proxy.md): Kubernetes rootfs snapshot committer rejects gVisor; network policies and vault support depend on runtime/routing. Pool and stronger isolation may conflict with desired egress features. Reject unsupported combinations; do not downgrade silently. Vendor microVM benchmarks are not Karen measurements.

## Consumer and subsystem use
| Consumer | Value / reuse | Avoid |
|---|---|---|
| Chat | Data analysis, document generation, verified charts, code | Spinning sandbox for ordinary reply |
| Analyst/Researcher Medusa specialists | Computation, inspected websites, authorized artifacts | New agent runtime |
| Developer / QA / Computer Operator | Build/test repos, browser/desktop actions; add specialists only if needed | Unrestricted repo/host access |
| Content Intelligence, File Upload | Parse/convert hostile documents in isolated profiles | Bypassing existing attachment admission |
| File Explorer | Owner-scoped artifact references/previews | Exposing guest filesystem as global inventory |
| Intelligent Search | Dynamic web inspection as needed | Replacing SearXNG/retrieval |
| Telegram/WhatsApp/Zulip | Authorized delegated attachment processing | Replacing ChannelHost |
| Pocket TTS | Evaluate only when isolation benefit outweighs overhead | Sandbox all inference |
| Time Query | No meaningful benefit | Unnecessary execution |
| Persona | Presentation, controlled persona evaluation | Workspace grants, identity, tools |
| Knowledge/memory | Authorized ingestion and outcome evidence | Second database, indexing, raw recording persistence |
| Model Runtime | Reproducible executable evaluation | Second inference router |
| Automation | Existing saved task/approval/scheduling path | Independent scheduler |

## Proprietary product hypotheses (not new services)
- **Workbench:** retained owner-bound project files, checkpoint provenance, verified resumption and explicit deletion.
- **Skill Studio:** consented demonstration → sanitized procedural evidence → versioned parameterized skill → clean rehearsal → independent verification → approval/publication → authorized reuse. No recording passwords; no inherited grants.
- **Karen Proof:** extend existing receipts, artifact verification and outcome projections to show acknowledgments vs verified effects; not a competing ledger.
- **Mission Control:** existing Tasks/Agent Runtime UX, real activity, approvals, artifacts and cancellation; no duplicate orchestrator.
- **Intelligence Lab:** reproducible task fixtures, baseline/candidate model comparisons, outcome-based scoring via existing evaluation.
- **Plugin Certification:** isolated pre-release tests, provenance, quotas and behavior validation; third-party execution requires separate trust qualification.
- **Vertical packs:** business operations, real estate, accounting, legal document organization, marketing, engineering, education, data and construction via shared environment profiles and skills, not forks.
- **Managed capacity:** measured resource consumption, retention, utilization and per-task cost; local-first default, policy-bound cloud alternative only.

Proprietary value is Karen-owned integration, reviewed procedures, outcome verification and user continuity; distribution must respect MPL/Apache and third-party rights. Core security remains universal.
