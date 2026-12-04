# Baseline audit and target integration

Baseline: [main ed02bc348f967cabfe9e8955572150696a61b9dd](https://github.com/agustealo/AI-Karen/commit/ed02bc348f967cabfe9e8955572150696a61b9dd), 2026-12-04. Findings are source inspection, not a complete caller trace or runtime proof. Relative links refer to repository sources; re-pin when auditing.

| Source | Observed contract | Disposition |
|---|---|---|
| [CodeExecutionService](../../../src/ai_karen_engine/services/tooling/code_execution_service.py) / [legacy API](../../../src/ai_karen_engine/api_routes/tools/code_execution.py) | Returns LEGACY_EXECUTION_UNAVAILABLE, execution_performed=false; authenticated deprecated API returns 503 | Retain denial until a canonical replacement is proven; never trust historical security_level/env fields |
| [subprocess utility](../../../src/ai_karen_engine/utils/sandbox.py) | Best-effort RLIMIT and subprocess termination, not an OS security boundary | Trace callers; don't use for untrusted workloads |
| [ExtensionSandboxManager](../../../src/ai_karen_engine/extensions/platform/core/integration/sandbox_manager.py) | Historical isolation-oriented code; wiring/enforcement unproven | Audit, consolidate or retire only after dependency proof |
| [legacy substrate](../../../src/ai_karen_engine/extensions/unified/core/execution_substrate.py) | Disabled initialization/execution | Don't resurrect |
| [plugin trust](../../plugins/04-lifecycle-and-trust.md) / [execution](../../plugins/05-execution-and-apis.md) / [executor](../../../src/ai_karen_engine/extensions/executor.py) | Canonical gate chain; unsupported untrusted execution fails closed | Extend only through existing authority; no bypass or uploaded ZIP promotion |
| [specialist bridges](../../../src/ai_karen_engine/agent_medusa/specialists/bridges.py) / [durable run ledger](../../../src/ai_karen_engine/agent_medusa/execution/durable_run_ledger.py) | Canonical generation and tool bridge; durable PostgreSQL run history and transient Redis coordination | Inherit parent scope, meter and deadline; propagate cancellation to provider |
| [direct capability executor](../../../src/ai_karen_engine/core/runtime/direct_capability_executor.py) / [ChatRuntime](../../../src/ai_karen_engine/core/runtime/chat_runtime.py) | Existing direct and chat execution paths | Trace real composition, don't add second chat runner |
| [AI capability types](../../../src/ai_karen_engine/core/ai_runtime/capability_types.py) | AI/ML enum including vision; not a generic sandbox registry | Reuse actual tool/plugin ownership, not arbitrary AI registry expansion |
| [ArtifactStore](../../../src/ai_karen_engine/services/database/repositories/artifact_store.py) | Owner-active digest checks; bounded text read; reserved UTF-8 text writing restricted to txt/md | Reuse canonical storage; qualify binary profiles separately |
| [Identity Vault](../../../src/ai_karen_engine/services/identity_vault/credential_vault_service.py) | Tenant credential authority and audit | No second credential store; scoped injection only after qualification |
| [PersonaPromptContext](../../../src/ai_karen_engine/core/runtime/prompt/persona_contract.py) | Presentation-only allowlist; rejects permissions/tools/provider/workflow | No workspace grant or allocation from persona |
| [governed receipts](../../architecture/governed-tool-execution-receipts.md) | Medusa ToolBridge acknowledgments distinct from independent verification | Extend appropriate existing path; do not assume universal coverage |
| [Compose](../../../docker-compose.yml) | Existing local services and profiles | Inspect all actual deployment variants; optional profile only |
| [merged composer #1480](https://github.com/agustealo/AI-Karen/pull/1480) | Native capability discovery entrypoint | Reuse UI; no duplicate toolbar or task view |

## Target path (proposed, not wired)
User/authorized task → CORTEX recommendation → RuntimePolicy issued plan → ChatRuntime/Medusa → existing ToolService or ExtensionExecutionService with relevant ActionExecutionGate and plugin gates → narrow workspace resource adapter → authenticated OpenSandbox lifecycle and execd → qualified environment → typed observation → independent verifier → existing ArtifactStore/OutcomeStore → authorized presentation. Trace actual applicable gate order in each path; do not impose an invented universal call chain.

Workspace resource state is separate from task state. Bind owner, tenant, parent run/request, policy decision, provider binding, profile/image revision, lease generation, expiry and cleanup status. Derive identity server-side. Reuse persistence first; only add a migration-owned resource binding if missing. Provider resource inventory never grants access. Expired or orphaned resources reconcile before release/reuse.

### Operations and lifecycle
Proposed internal operations allocate/inspect/renew/release/cancel; bounded command and file transfer; later pause/resume/checkpoint/restore only if supported. Use absolute inherited deadlines and shared meter (no fresh budget per action). State observed at provider must match binding and current lease. Cancellation revokes admission immediately; terminate actual command and resource, record cleanup_pending when unconfirmed. Acknowledge/observe/verify are distinct; a lost response after possible effect is reconciliation_required, not retry authorization.

### Artifact and credential mediation
Owner-active artifact IDs, bounded transfer and digest verify before staging; per-workspace filesystem; no direct bucket access. Validate path, symlink, MIME, size, archive expansion and malware risks; publish through canonical owner-scoped store with readback and provenance. Initial reserved text contract cannot be used for arbitrary binary output. Credential proxy is only a qualified enforcement adapter to existing Vault, never a new vault owner. No credentials in guest env, prompts, logs, screenshots, snapshots or pool images. Revocation must fence live access.

### Integration boundaries
Chat: no sandbox for simple conversation, drafting, time queries or persona switch. Use smallest eligible action; search remains SearXNG. Medusa: existing specialists, shared parent budget, scoped artifact exchange, no unrestricted shared mounts. Plugins: trusted handlers may request approved workloads, not raw SDK or Docker access. ChannelHost remains transport owner. Knowledge: extracted content enters authorized existing ingestion; no competing index. Memory: only eligible outcome-derived evidence through MemoryFormation/NeuroVault; no automatic training or raw screen retention. Model Runtime: vision and evaluation remain governed, no default inference in sandbox. UI: existing composer/tasks/agent/presentation surfaces with honest readiness and stop/approval controls.

## Remaining trace
Resolve actual local-compute workflow admission and callers, all executor paths, isolation-mode gates, auth/session revalidation, artifact transfer, cancellation propagation, dependency/config composition and CI. Inspect #1482 parent-deadline changes and #1483 Knowledge contract before relevant implementation. No deletion or bypass authorized until caller/reference/tests/docs/deployment audit.
