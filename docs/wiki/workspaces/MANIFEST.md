# KWS-01 subsystem developer manifest

**Status:** TARGET / PROPOSED. No runtime adoption, package installation, schema change, production enablement or release approval is implied by this document.

## Mission and decision KWS-ADR-001 (proposed)
Provide a local-first, prompt-first, provider-neutral execution environment for computation, artifact processing, browser/desktop operations and delegated work. Prefer OpenSandbox for qualification; retain replaceability and evaluate E2B or other alternatives only if a specific gap warrants it. Do not implement a virtualization engine. Cua and Botfather are deprioritized; neither is a required dependency.

OpenSandbox is optional infrastructure, not an LLM provider, persona, agent runtime, knowledge store or global prompt hook. User-facing capabilities can be governed tools or plugins through existing discovery/admission. A reviewed first-party adapter is distinct from running untrusted third-party plugin packages; the latter remains denied pending independent qualification.

## Ownership laws
- CORTEX decides intent/capability/topology, never operates resources or authorizes itself.
- RuntimePolicy and ActionExecutionGate authorize actual effects; the original issued plan, principal, meter, approvals and deadline remain bound.
- ChatRuntime owns orchestration and response truth; Medusa owns delegated work; LangGraph only for qualified branching/resumption/human gates.
- PluginKernel/ExtensionExecutionService own extension admission/lifecycle; ToolService owns supported tool execution; no alternate endpoint or registry.
- Model Runtime/PromptRuntime own inference and prompts; Persona remains presentation-only. Skills describe reusable practice, not authority.
- PostgreSQL/Supabase migrations own durable application state; Redis owns scoped coordination; ArtifactStore owns files; Identity Vault owns credentials; OutcomeStore owns execution evidence; existing memory/Knowledge authorities retain their responsibilities.
- OpenSandbox owns provider resource lifecycle, in-guest execution and qualified network enforcement. Its internal infrastructure state is not Karen's user/task authority.
- Reuse composition, configuration, monitoring, auth, presentation and existing UI. Add only a missing responsibility after caller audit.

## Security and distribution policy
Disabled by default; ordinary chat/first boot must remain functional without infrastructure. Approved image digest/profile/runtime only; no arbitrary host mounts, socket, privileged guests, internal services, raw keys, shell on host, or caller-controlled identity/security level. Default-deny egress, explicit authenticated control/data plane, bounded artifacts/resources, owner-scoped leases, no silent isolation downgrade. If required controls are unsupported, deny rather than weaken them. Treat all guest output and on-screen text as untrusted.

Karen MPL-2.0 remains unchanged; OpenSandbox Apache 2.0 is a candidate subject to pinned component and image dependency review, required notices, SBOM and redistribution rights. Separately developed proprietary modules may be independently licensed only where rights permit; never close modified MPL-covered files contrary to obligations. Core safety and evidence are not premium-only. Community/local, Professional, Enterprise/on-prem, Appliance and Cloud are product hypotheses, not releases. No restricted guest software without clearance.

## Decision discipline
First release target: controlled ephemeral compute, Python and inert bounded artifacts, no external egress; real authenticated prompt-to-result workflow. Browser/desktop, persistent state, credentials, plugins, sharing and managed workloads follow independent gates. No new dependencies or permissions are authorized by this document alone. Read [roadmap](ROADMAP.md) and [continuity](CONTINUITY.md) before implementation.
