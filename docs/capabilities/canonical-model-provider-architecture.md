# KMODEL-CANON: Canonical model provider architecture

Status: architecture decision; implementation and live acceptance remain gated. Production deployment HOLD.

## Authority and execution

CORTEX recommends; RuntimePolicy authorizes; ChatRuntime orchestrates; ExpressionGateway admits eligible engines; Model Runtime owns registry, routing, discovery, health and capabilities; canonical provider execution owns compatible HTTP transport. ResponseValidator validates application judgments. No second inference runtime or provider registry is permitted.

## Compatible providers

Reuse the OpenAI-compatible transport for Ollama, OpenAI, vLLM, LM Studio and other endpoints when their actual protocol and capabilities permit. Provider-specific inventory, installation, removal, health and discovery adapters remain appropriate. Provider names alone do not establish feature compatibility. Do not delete existing paths before tracing callers, config, deployment and tests.

## Structured inference

Response contract → ExpressionTask.response_schema → ExpressionGateway → OpenAICompatibleEngine → canonical provider execution → HTTP response_format → provider → strict application validation.

Require endpoint structured_output capability. Reject incompatible engines, unsupported structured streaming and invalid schemas before dispatch. Never silently downgrade to unconstrained generation. Preserve original authenticated scope, policy issuer, model identity, execution meter, duration, external destination restrictions and attribution. Do not log candidate content or secrets. A schema-valid response is not proof of semantic correctness; independently validate evidence identities, labels, completeness and candidate binding. Conditional premise support is not independent factual verification.

## Source baseline

PR #1432, inspected revision d20b696f3610a61a6684358edf3bd16f2466f637: core/expression/contracts.py, core/expression/gateway.py, core/expression/engines/openai_compatible_engine.py and core/model_runtime/provider_execution.py contain the structured task and transport path. core/runtime/chat_runtime.py assessment consumer does not yet supply response_schema at that revision. services/response/response_contracts.py owns the typed assessment bindings; response_validator.py owns strict judgment acceptance. Paths are relative to src/ai_karen_engine/. This is a source observation, not live execution proof.

## KIQ-A03E3C: Semantic qualification boundary (design, not implemented)

Source audit at a2f9c56f6844178a7ab9a333312fbffbb8ab83ae: ProviderRegistryService owns endpoint registration, capability resolution and registered model names. Its opaque registration identity fences endpoint replacement and observed destination drift within the process. It is not a durable model revision, a weight digest, a qualification receipt or an authorization grant. ModelInfo.capabilities and metadata are registration inputs, not observed semantic evidence. get_registered_models/is_model_available compare names; discover_openai_compatible_model_ids returns IDs only. None of these observations establishes immutable model identity.

Live evidence: Ollama runs 46347355482 and 46348676410 passed ordinary authenticated settings-to-default inference with qwen2.5:1.5b-instruct-q4_K_M, but the existing three-case semantic calibration failed missing_information (expected insufficient_evidence; observed supported then contradicted). Both runs passed direct_support and explicit_conflict. Do not promote these results to general model qualification or independent verification. Retain the exact calibration cases and strict acceptance; positive durable verification was not reached.

Design requirements: reuse Model Runtime inventory and eligibility ownership, not a parallel registry. Audit existing provider-specific revision/digest discovery and durable evaluation evidence owners before choosing a persistence contract. Bind any future qualification to actual endpoint/credential scope, exact observed model revision, engine, assessment contract and evaluation suite versions, material inference configuration and evidence freshness. Only a governed evaluation publisher may establish qualification; caller-supplied metadata, configured hints, model names, health, protocol compatibility and a schema-valid judgment cannot grant it. Fail closed for absent, failed, stale or mismatched qualification. Preserve ordinary chat availability. An alternate assessment target requires original policy authorization, scope, destination checks and shared meter; never silently switch models or grant execution from a qualification receipt. Qualification does not replace candidate-bound validation or establish factual truth.

Outstanding: identify existing revision and evaluation persistence owners; prove publication authority, invalidation, tenant isolation, admission and fallback with adversarial tests and real execution. No qualification runtime, schema migration or durable store is introduced by this decision.

## Acceptance and sequence

1. Audit current registry capability provenance and all inference callers; distinguish declared, wired, reachable and proven.
2. Define schemas in existing response contracts; bind them in the existing assessment execution path. Preserve strict parsers and authorization. Test both premise and research judgments, unsupported endpoints, malformed responses and binding mismatches.
3. Verify actual HTTP schema propagation and genuine Ollama execution using original provider/model and budget; demonstrate nonstream and buffered-stream consumer paths and durable receipt integrity. Do not weaken gates to accommodate small models.
4. Reconcile competing transports only after dependency and compatibility audit. Record exact revision, commands, results and blockers in the existing execution ledger. Fresh exact-head CI and live acceptance are required; merge is not deployment.

## Upstream references

- https://docs.ollama.com/api/openai-compatibility
- https://docs.ollama.com/capabilities/structured-outputs
- https://github.com/agustealo/AI-Karen/pull/1432


## KROOT-01D.2B.1 — Default registry collision containment

At `6bbdb9596df0cbd42c05ff4f8489788de1556557`, the legacy LLMRegistry provider writer and model-download
installation ledger defaulted to the same file. Preserve the installation
ledger path and its existing publication/recovery owner. The legacy
compatibility cache instead defaults to the isolated path configured by
`LEGACY_PROVIDER_REGISTRY_PATH` in the model-download configuration module.
Provider registrations are rebuilt from configured adapters; do not import
old health snapshots as readiness evidence. The old files remain intact.
Legacy compatibility write and backup methods use the isolated instance path.
The default paths are reserved against accidental reciprocal explicit aliases.
The watcher now matches its instance path, not every same-named file.

The installation loader recognizes historical provider-only snapshots as
non-installation data, without rewriting the file during startup. Mixed
provider/install records, malformed containers and ambiguous legacy lists
fail with E_SCHEMA and require operator recovery. Existing installation
maps and identifiable legacy installation lists retain their contents and
pathname. This is containment, not a full installation schema migration.

Limitations: arbitrary independently configured custom paths, concurrent
cross-process writes, legacy model-entry compatibility consumers, the
provider cache's own persistence/rollback semantics, and prior overwrite
recovery still require audit and proof. Do not delete either tracked legacy
snapshot or perform a production registry migration in this slice. The
existing Model Download Durable Worker Gate executes the added regression
cases, including both compatibility writers and restart preservation. No
live production data or inference policy is modified. Exact-head CI and
independent review are required.

Follow-up: changed-file lint exposed the pre-existing missing E_DISK import in
model-library root updates. Restore the typed disk failure and test that denied
probe writes do not change the library or registry path. Apply installation
identity and nonempty install-path validation consistently to mapping and list
formats; conflicting identity or unidentified mapping records require recovery.
This validates metadata shape, not physical artifact presence or admission.


KROOT-01D.2B.3 extends the default containment to the persisted custom
installation path and existing symlink/hard-link aliases. The existing
model-download settings loader now lives in its configuration module and
is reused by both callers. The legacy registry checks its primary, temporary
and backup paths at construction and before persistence/rollback; the
installation writer rejects the default compatibility cache and its sidecars.
The check is not a cross-process filesystem lock, cannot protect arbitrary
independently passed constructor overrides that are not persisted, and
does not resolve races with concurrent path replacement. Recovery and
retirement of the legacy writer remain gated.

The configuration owner exposes a non-publishing snapshot read that reuses
its normalization and environment-override logic. Registry safety checks do
not create configuration files, notify configuration observers or acquire the
observer-publication lock. This avoids adding a registry/config lock inversion.


KROOT-01D.2B.4 — Governed shared-ledger publication fence. Distinct target
paths previously held different PostgreSQL advisory locks but published
the same registry document from per-instance snapshots. Extend the existing
publication_guard with an installation-wide transaction-scoped advisory
lock before its target and row locks; revalidate the lease after all locks.
The download and staging phases stay parallel. Publication, compensation
and interrupted recovery share that guard. Reload the durable registry in
snapshot_registry_entry and replace_registry_entry to preserve changes from
other canonical worker instances. Existing atomic replace/fsync and journal
contracts remain unchanged. New regression cases cover independent registry
instances and distinct-target PostgreSQL publication contention.

Scope: this fences governed worker/recovery writes within the same PostgreSQL
authority. Direct ModelOrchestratorService remove/download calls, direct
private persistence, non-cooperating processes, rolling mixed-version
workers, arbitrary path replacement and model-list freshness are not
certified by this change. Direct model removal currently bypasses the
publication guard; audit authorization, references and recovery before
changing that path. Do not treat the advisory lock as a filesystem security
boundary or claim all installation mutations are serialized.

KROOT-01D.2B.5A — Removal failure containment, not governed removal.
A recursive deletion failure now raises the existing typed disk error before
registry replacement. The retained installation receipt supports diagnosis;
it does not certify that partially deleted artifacts are usable. The existing
missing-artifact and metadata-only detach semantics remain unchanged.
A missing directory entry is distinguished from other lstat failures and
dangling symlinks. This is a narrow outcome-integrity correction. The direct
removal path still requires verified target ownership, active-use exclusion,
shared publication fencing, durable removal intent, recoverable quarantine,
crash/commit recovery and authorized terminal audit. Do not retire historical
registry evidence or claim removal is crash-atomic on this basis.

KROOT-01D.2B.5B — Administrative removal admission and coordination.
The runtime-admin route delegates to the existing download control service.
Validate the stored install alias against its channel namespace (not the
resolved remote revision), reject unresolved/symlink targets, re-read the
receipt after the shared registry and target locks, and deny outstanding
download work for the model or overlapping path. The orchestrator refuses
pinned, outside-root, registry-containing, hidden and overlapping registered
artifact paths. Cancellation waits for recursive deletion to stop before
unwinding the caller's fence. No synthetic download job grants removal.
This is not durable removal intent or recovery: process death, DB commit
failure, active inference admission, noncooperating writers and filesystem
TOCTOU remain outside proof. Direct low-level callers are not globally
fenced; retain historical evidence and do not certify irreversible removal.

KROOT-01D.2B.5C.1 — Removal admission race containment.
The shared registry fence now precedes target locks at job creation as well
as removal/publication. Legacy import also takes this fence before its own
import lock. Previously a removal could check for outstanding work and then
race insertion of a different revision alias or overlapping target, because
only its exact path lock was shared with new admissions. Real PostgreSQL
regressions exercise new-revision, nested-path/different-model and legacy
admission in both orderings. Downloads and staging remain parallel, but
admission waits for governed filesystem mutation. No new lock identity or
schema is introduced. This closes a transaction-window race only; it does
not preserve the fence across process death or transaction termination.

Durable removal design gate (not implemented): commit an authenticated,
operation-bound removal intent before filesystem mutation; persist the
exact target and prior installation receipt; deny overlapping admissions
and publications while an unresolved intent exists even after restart;
quarantine by validated same-filesystem rename with durable directory
metadata; resolve registry detachment and outcome from committed evidence;
restore only a proven matching quarantine when compensating; never purge
on ambiguous transaction outcomes. Explicitly qualify inference-reference
exclusion and tenant/actor authorization, recovery claim/replay, legacy
import, partial failures, process death and commit uncertainty. The existing
download publication journal is job/lease-bound and cannot be reused as
removal authorization. Do not represent this design gate as executable
recovery or retire prior registry assets on the strength of this change.

KROOT-01D.2B.5C.2 prerequisite repair — the C.1 PostgreSQL legacy
admission case exposed an existing asyncpg timestamp bind failure.
Legacy JSON timestamp strings now normalize to timezone-aware UTC
datetime objects before insertion. Explicit offsets and UTC-naive legacy
values preserve their instant; missing values retain the import-time
default. Malformed timestamps abort the entire import transaction, leaving
the source available for reconciliation. New PostgreSQL regressions cover
timestamp variants, completion timestamps, replay and batch rollback.
This is a prerequisite repair, not a durable removal-intent implementation.

KROOT-01D.2B.5C.3 — Persistent prepared-removal reservation.
A new server-owned PostgreSQL relation in the canonical migration chain
binds operation UUID, verified actor/tenant identity supplied by the trusted
caller, model/target, deletion mode and exact prior installation receipt.
It supports only immutable prepared state in this slice; identical replay
returns the same record and mismatched replay is denied. Admission checks
and inserts share the existing registry/target lock order. New jobs,
nonterminal legacy imports, publication/recovery and direct administrative
removal guard reject conflicting prepared intents across transaction release
and independent repository instances. No download cleanup expires intents.
RLS and explicit ACL revoke client access; no public API or filesystem
mutation creates a reservation yet. Authentication, namespace/reference
validation and proof of recovery are still service-layer prerequisites.
No automatic clearing, destructive activation, quarantine, terminal outcome
or process-crash recovery is claimed. Future migrations may introduce only
evidence-backed transitions once that lifecycle is wired and qualified.

KROOT-01D.2B.5C.4 review correction — the prepared-intent replay comparison
uses PostgreSQL jsonb equality, not Python mapping equality (which equates
JSON booleans and numbers). The shared registry fence already serializes
preparation, so immutable replay requires no writable row lock or expanded
service-role privileges. Metadata-only removal preserves historical receipts
after a library-root change: the stored path stays fenced, exact JSON
receipt comparison is required, and namespace validation remains mandatory
for destructive removal. Tests exercise real JSON type substitution,
root-change detach, destructive denial, contention and receipt changes.

KROOT-01D.2B.5C.4 — Reversible removal filesystem primitive.
The existing publication recovery store now owns operation-bound removal
quarantine and restoration helpers. Given a trusted prepared receipt and
validated library root, derive a private sibling directory from the
operation UUID; persist a receipt binding the operation, model, path, prior
registry digest and source directory device/inode before rename. Use
same-filesystem directory rename, never recursive deletion, then strictly
fsync both affected directories. Retry revalidates the evidence and
directory identity; restoration never overwrites a recreated installation,
accepts only the matching directory, and retains the receipt. Ambiguous
locations, unverified targets, missing/tampered receipts and filesystem
durability failures require reconciliation. The primitive assumes a trusted
local filesystem and a caller holding the canonical lifecycle fence;
directory identity is evidence, not content authentication, and hostile
noncooperating filesystem races or unstable inode identity across storage
migration are not certified. A crash before local receipt creation can
leave an empty quarantine directory; fail closed without moving artifacts.
No registry detachment, execution admission, database terminal transition,
automatic compensation, API activation or purge is introduced here.
The existing direct removal path is not upgraded to durable removal by
this primitive. Recovery must choose the authorized direction from durable
state before calling either helper, and must prove inference-reference
exclusion. New filesystem regressions cover rename/fsync interruption,
replay, restoration, conflicting artifacts and invalid targets.

KROOT-01D.2B.5C.5 — Recovery milestones and registry compensation.
Migration 86 permits only prepared -> quarantined -> restore_requested ->
restored, preserves immutable receipt identity and grants the service role
UPDATE on state only. All states still exclude conflicting lifecycle work.
An internal, non-API reconciliation method reads the committed operation
under existing global/target locks with original actor and tenant binding.
Forward reconciliation quarantines verified artifacts and durably detaches
the registry before recording quarantined. If the registry was already
detached, verify existing quarantine rather than moving a new source.
A restoration request persists its direction in a separate transaction;
later reconciliation restores matching artifacts and original registry
evidence before recording restored. Completed milestone replay verifies
both locations without guessing or moving artifacts. Failure or ambiguous
commit leaves durable exclusion; re-read committed state before acting.
Shared path protection is reused by both removal paths, and cancellation
waits for filesystem I/O before unwinding the fence. No operation is
released, purged, automatically scheduled or exposed through an API.
The trusted internal caller still requires authenticated reference
admission before production activation. Tests cover actual database plus
filesystem replay and compensation, illegal transitions and actor binding.
Real process-kill, connection-loss/commit-uncertainty, storage migration,
active inference and noncooperating writer proofs remain outstanding.

KROOT-01D.2B.5C.6 — Process-death qualification and reference boundary.
The canonical native Transformers runtime owns loaded components and its
generation lock; borrow_generation_components enforces exact loaded path
and component identity. GovernedToolModelAdmission owns policy, execution
budget and deadline, and drains admitted native worker futures on
cancellation; neither contract establishes installation-wide artifact
reference exclusion. HTTP provider execution can target independently
managed local/LAN/remote endpoints: transport cancellation does not prove
remote retirement or filesystem ownership. Legacy ModelStore still contains
SQLite metadata and a deletion method; its caller reachability and
retirement remain separate audit gates. Local discovery scans configured
roots and skips dot-prefixed immediate children; this is not an admission
or persistent exclusion guarantee for aliases or other discovery paths.
Do not wire removal into inference via a process-local counter, request
deadline, provider/model name alone or an expiring lease that can outlive
actual native work. Bind exact validated installation identity at actual
load/borrow/dispatch ownership boundaries, account for retained components,
drain/retire before release, and deny destructive admission when external
ownership or active references cannot be proven. No inference exclusion
implementation is certified here.

Six new real PostgreSQL/subprocess integration cases kill a separate
reconciliation process with SIGKILL after the actual milestone UPDATE but
before transaction commit, or after the reconciliation transaction commits
but before any caller receives its result. Exercise quarantine, separate
restoration decision and restoration. Verify surviving artifact bytes,
registry evidence including unrelated entries, committed database state,
persistent admission denial and replay in the authorized direction.
Before-commit connection termination must roll back SQL; after-commit
response loss must preserve the milestone. These are bounded process-death
and lost-acknowledgement cases, not arbitrary network partition, database
crash/power loss or uncertain device retirement proof. No production
activation, release or purge is introduced.

KROOT-01D.2B.5C.7 — Local native retirement prerequisite.
ModelManager.resolve_runtime owns endpoint-selected runtime caching;
_execute_admitted_native resolves the concrete native target, reserves
policy/budget, and runs generate_text_with_model under the owned worker
deadline. TransformersRuntime.warm owns model/tokenizer load and
placement under loader then generation lock. The existing component
borrow binds the exact path and object identities. Previously shutdown
only logged and did not retire the pipeline. Shutdown now drains loader
and generation locks in the existing order, verifies actual device
cessation, and detaches the local pipeline only on success. The exact
component retirement operation additionally rejects a changed path/model/
tokenizer. It shares the existing process-wide retirement hold and device
fence; failed synchronization preserves the pipeline and blocks subsequent
native work. Runtime construction and later authorized warming remain
unchanged. The existing focused workflow now runs nine native retirement
regressions covering stale identity, device order, failure and concurrent
load/borrow exclusion. These are local ownership contracts, not proof
of GPU memory release, cross-process reference retirement or artifact
deletion eligibility. ModelManager cache replacement does not yet
explicitly retire old instances. generation_components can expose raw
objects outside its lock; embedding manager and core helper runtime
independently load SentenceTransformer artifacts. Trace and govern
these consumers before a durable reference-release contract. No new
reference authority, removal activation or purge in this slice.

KROOT-01D.2B.5C.8 — Native cache replacement containment.
ModelManager owns a nonblocking per-manager cache lock and revalidates
registry selection under it. Before replacing a cached native instance,
the existing TransformersRuntime must retire under nonblocking loader and
generation locks, synchronize the device, and permanently deny subsequent
warm, borrow and generation on the retired instance. Failure leaves the
old cache entry authoritative. CUDA retirement is denied on the event loop;
governed native generation resolves the runtime on its existing admitted
preparation worker. Credential-backed HTTP runtime behavior is preserved.
Governed Soft Reasoning composition already uses a preparation worker and
exact borrow scopes; generation_components records unscoped compatibility
exposure, and cache eviction fails closed if such a reference may remain.
Scoped borrows are still a trusted caller contract, not proof that no raw
object escaped; the specialist composition retains pinned identities
between scopes and must reborrow before use. Disabled/missing provider
cleanup and raw-object lifetime, independent embedding consumers, runtime
instances outside this manager and cross-process artifact admission remain
unqualified. No database reference grant or removal activation is added.
Six new regression cases cover superseded runtime denial, unscoped escape,
failed device retirement, event-loop protection and lock contention; the
existing focused gate also retains cache refresh and credential regressions.

KROOT-01D.2B.5C.9 — Retained installation reference foundation.
The preceding focused cache gate passed 249 tests, but broader Chat System
Burn and Cognitive Proof failed because fixtures bypassed the native
constructor. Use actual initialized runtimes in affected fixtures without
relaxing production fail-closed state or existing assertions.
EmbeddingManager owns a retained encoder; it can resolve a cache directory
or a model identifier, and its legacy load probes encode before returning.
CoreHelpersRuntime independently constructs a text pipeline,
SentenceTransformer and spaCy, including a fallback spaCy download.
These are not proven consumers of the canonical installation receipt.
Do not infer exact artifact identity or lifetime from their configured name,
request completion, or cache eviction.

Migration 87 introduces an immutable, nonexpiring installation-reference
reservation in the same PostgreSQL lifecycle authority. Bind reference UUID,
runtime owner UUID, canonical POSIX installation path, model identity and
JSONB receipt. Identical replay is allowed; altered identity/evidence and
overlapping inconsistent references are denied. Multiple owners may retain
the same exact receipt. Shared registry/target locks serialize reservation
against removal and outstanding download admission. New downloads, legacy
nonterminal import, publication, administrative removal and recovery deny
conflicting references. No expiry or release is granted, including on
download cleanup or connection loss. RLS and explicit ACL prevent consumer
access. The repository primitive binds supplied evidence but does not validate
current registry state or authorize inference. Future activation must
integrate current receipt/path validation into this same transaction,
not nest an independently locked transaction. No production loader
calls it yet. Exact native/embedding/helper loader binding, cross-process
retirement evidence, release and API activation remain prerequisites.
Nine PostgreSQL cases cover replay, distinct owners, conflicts,
cleanup/publication protection and concurrent admission. One architecture
case verifies shared lifecycle fencing and absence of release/activation. No live database migration or inference
activation in this slice.

KROOT-01D.2B.5C.10 — Current installation receipt binding.
The qualified migration 87 worker gate passed 259 tests, and broader Chat
System Burn and Cognitive Proof recovered. The reference repository now
requires a trusted current-receipt reader and invokes it after acquiring
the existing global/target locks. It verifies JSONB equality before
insertion or replay. The internal ModelDownloadControlService native
binding selects the existing canonical installation entry, requires the
Transformers storage channel and exact absolute selected path, verifies
the current model namespace, real directory and registry overlap, then
reads and validates the entry again within the repository transaction.
No additional lifecycle transaction is acquired by the reader. This is
a service admission prerequisite, not a production loader invocation or
execution authorization. Ten integration cases cover actual registry and
filesystem binding, missing/changed/type-substituted receipts, wrong
channel, path aliases, missing directories, symlinks, contention and
changed-evidence replay. The existing repository synthetic-reader tests
remain focused on PostgreSQL conflict semantics. No release API or new
migration. Library-root changes are currently not serialized by this
fence; legacy/direct writers and retained scoped/raw objects remain
unqualified. Do not activate loading or grant release based solely on
local pipeline detachment. All writers, exact loader ownership and durable
retirement evidence must be qualified first.

KROOT-01D.2B.5C.11 — Library configuration fencing.
The preceding exact-head gate passed 269 tests; 12/13 workflows and
independent review were green, live Ollama failed. Replace the bounded
200-job root eligibility scan with the existing PostgreSQL global
publication lock and unbounded EXISTS checks for outstanding jobs,
all removal milestones and retained installation references. Persist
existing config-manager settings before projecting the new local root;
preserve other model_download fields. Use a unique exclusive writable
probe, not a shared fixed filename. Revalidate the planned download path
after acquiring the lifecycle/target locks; default-service admissions
compare the live persisted configuration snapshot to their local root,
and native reference validation uses the same root check. Trusted
explicit constructor root overrides retain their separate precedence.
Five PostgreSQL cases, one unit case and one architecture case cover
old jobs outside the prior history window, references, removals,
waiting admissions, stale persisted configuration and settings-write
failure. No new configuration store, migration, loader activation or
reference release. Configuration persistence remains file-backed;
post-replace I/O failure, concurrent noncooperating settings writers,
independent explicit-root deployments, discovery projection failures and
cross-process reload/boot recovery are not fully qualified. Do not
activate destructive recovery or reference release on this evidence.

KROOT-01D.2B.5C.12 — Native retention prerequisites.
Previous library configuration gate passed 276 tests. Governed Soft
Reasoning composition retained a strong model/tokenizer pair across
preparation and exploration. NativeGenerationIdentity now captures
weak component references only within an active exact borrow. Governed
composition retains this non-owning identity, and later scopes reborrow
under the same canonical generation lock. Dead or changed components
(including replacements at the same path) cannot be admitted. This
does not establish that external callers did not retain raw objects.
Warm retargeting previously overwrote a live pipeline after loading the
next model. It now drains existing loader/generation ownership, refuses
unscoped exposures, verifies device cessation, and detaches the previous
pipeline before loading a different target. A failed subsequent load can
leave the instance unloaded; it must not certify stale generation.
Warm, shutdown and targeted retirement reject calls within an active
borrow rather than invert lock order. Ten new focused regressions cover
non-owning exact identity, dead/replaced components, retarget order,
failure/exposure denial and borrow lock-order protection.
No durable release transition or production loader activation is granted.
Weak references are not proof that tensor/storage/subobjects, external
processes or independent embedding/helper owners have ceased. A future
release must bind an actual admitted owner and qualified retirement
evidence; never infer it from a detached pipeline, GC, lost connection
or time. The existing logical quarantine also remains distinct from
verified global retirement. Live Ollama acceptance is a separate gate.


## KAPI-01B.1A — Explicit disabled endpoint transport precondition

Source baseline `56ece3a3694c7a1733efb7e181d574e74d22d0c5`: ordinary text and JSON-schema generation did not check the endpoint snapshot enablement before transport; structured tools and SSE had mode-specific checks. Reuse the canonical HTTP transport owner for a shared explicit-disabled rejection before destination, credentials, or HTTP client. Preserve existing structured and SSE denial codes. The common JSON wire boundary also refuses disabled snapshots. A local denial must not become a shared provider health failure.

Proof candidate: existing Main Quality Gate runs `tests/core/model_runtime/test_provider_execution.py`, which now exercises ordinary text, schema generation, structured tools, SSE, supplied personal grant sentinels, and direct JSON transport with fail-if-called credential/network probes. Authored regressions, not locally executed proof. No inference, policy, registry, or store is added.

Outstanding: explicit registration snapshots can remain enabled when persistent configuration changes. In particular the config owner uses `ollama` while the endpoint registry uses `ollama-local`; resolver and registry mappings differ. This slice does not reconcile that identity, re-read durable cross-worker state, change fallback eligibility, or cancel admitted in-flight work. Follow-on must trace config publication/endpoint projection and actual admission before declaring universal disable enforcement. Production HOLD unchanged.


## KPROV-01A/B/C.1 — Provider connection directory and authentication truth

Pinned source: `53205cc4bd665bbe4ebfef7c64b69716327be0c2`. The existing settings response collapsed configured
OAuth/custom authentication into requires_api_key=false, and ModelSettings
rendered that as Open. Project the configured AuthenticationType without
claiming an implemented authorization flow. Normalize the existing backend
doc_url into the consumer docs_url field. Add searchable inspection of the
registered inventory, retain the compact selector for compatibility, display
fixed endpoints and configured header/prefix, and expose existing custom
registration description/prefix fields. Preserve existing save, verification,
discovery, eligibility and authorization paths. No new OAuth endpoints,
credentials authority or inference grants.

The existing personal-key ingress is tenant/owner scoped through Identity Vault,
with a provisioning prerequisite, provider verification, separate chat consent,
local revoke and delete. Do not duplicate that owner. Before exposing personal
management, audit purpose filtering of list/revoke/delete, tenant provisioning
projection, chat admission and credential destination binding. OAuth enum presence
is not evidence of callback, token exchange, refresh or runtime support.
Official adapter and live authorization proof are outstanding. No consumer
subscription or arbitrary browser credential reuse. Shared credential name
normalization and custom provider key read/write agreement require separate
audit. Production HOLD remains in force.

Tests: added payload serialization and frontend directory/authentication state
regressions. Exact-head CI and browser validation pending; no live provider
or OAuth test claimed. No migrations or runtime-policy changes.

## KPROV-02A — Personal model credential consent at release

Baseline: `3686a13c42f0038bb1392235a97f5fcf3dff941a`. Production HOLD.

Personal model settings currently route shared connection edits through the
deployment-wide provider mutation gate. Keep that gate. The existing owner
credential methods already fence model_api_key purpose in
`_credential_owner_clauses`; do not duplicate that ownership. Personal model
preferences have an existing authenticated model-selection API. Personal
credential storage, tenant provisioning, registry candidate and transport
foundations exist, but normal chat cannot yet issue the trusted personal grant.

The missing release-time invariant: the Vault resolver validated the plan,
credential and provider but not the current persisted exact-model opt-in.
Reuse the existing consent predicate for candidate selection and locked
secret release, reject automatic model identifiers, and validate returned
credential identity. Opt-out, rotation-cleared consent and changed model
selection must deny decryption even with a previously constructed grant.
Existing audit-before-release and locking remain. Tests cover invalid consent
and preserve successful audited release with explicit consent.

No new registry, credential store, API, role change, tenant deletion,
personal grant issuance, secret migration or deployment. Mocked contract
regressions are not live concurrency or inference proof. Full CI and review
required. Next: trusted runtime admission and credential-scoped model
discovery, followed by consumer connection/preferences UX and real two-user
execution, rotation, revocation and fallback proof. Do not advertise BYOK
execution as available until verified.

## KPROV-02D.1 — Personal credential storage controls (source candidate)

The existing Models & Providers screen now mounts a separate owner-scoped
credential panel for authenticated users, without an admin-role requirement.
Use the already-mounted personal model credential API for list/create/revoke/delete;
no new backend routes, persistence, registry or secret store. Render only masked
hints, fence API calls to the original authenticated browser principal, clear
submitted secrets, suppress raw mutation errors, and require confirmed local
mutation receipts. Refresh after uncertain outcomes rather than auto-replaying
mutations. Existing tenant provisioning and server-side provider eligibility
remain authoritative; no implicit admin grant. Shared connection editor remains
separate. This is storage only: trusted personal-key chat admission, credential-
scoped inventory, actual inference and full signed-in acceptance remain open.
Focused component tests authored; full CI/review required. Production HOLD.

## KPROV-02D.3A — Durable model connection selection (source candidate)

The existing PostgreSQL run ledger records an optional exact provider/model/
connection-scope/credential locator on admission. This is not an execution
grant, secret, model discovery receipt or proof of inference. Migration 89
retains NULL for historical/unbound runs, validates the shape, and prevents
updates to the admitted binding. The existing coordinator and lease carry the
typed locator. Personal bindings require a text-only durable draft; no new
consumer caller is enabled. After the existing exact draft lock, admission
compares the selection with any causal prepared-retry predecessor in the
same principal/conversation. Changed or omitted bindings roll back admission;
historical NULL retries retain legacy unbound behavior and may not become a
bound retry. No extra run ledger or retry engine. Fresh draft edits remain
distinct submissions. Schema preflight, contract cases and disposable
PostgreSQL retry proof authored. RuntimePolicy must still resolve/recheck the
exact current owned credential/consent and bind this locator to the original
plan and meter before AG-UI activation; no client credential ID may grant
execution. Historical/shared automatic requests remain unbound, not certified
for exact provider replay. Production HOLD; local/CI proof pending.

KPROV-02D.3A acceptance repair: exact head f575cf6 failed the convergence
ledger guard and real stop/replay and communications PostgreSQL proofs due to
fixtures omitting migration 89 (jobs 152478044597 and 152478043524; independent
review corroborated). Both fixtures now apply canonical 79 then 89, with 45
as prerequisite in communications; cleanup removes the added trigger function.
No production DDL or assertion change. Fresh exact-head proof pending.

Acceptance follow-up: communications job 152483827564 at 965229c3d5590d281caaeb5dbc78262b87fe8d9b failed applying 79 because migration 44 was also missing. The disposable fixture now applies 44 before 45 and rolls back an aborted explicit migration transaction before cleanup. No production change. Fresh proof required.

## KPROV-02C.1 — Personal chat eligibility at candidate and release boundaries

Baseline: `bc95d71e6abc8c889e96306f5704125f299f0825`. Personal key execution is not yet enabled.
Existing personal vendor projection and final transport checked global provider
enablement and destination but omitted the current chat publication switch.
The final shared personal-key resolver also omitted exact model visibility.
Require explicit chat enablement for the non-shared candidate only, and
re-read current chat enablement/model visibility at the existing common
personal transport boundary before Vault access and network handoff.
Ordinary, structured and SSE personal paths share that boundary. No change
to general workspace registry projection, shared credentials or generic
RuntimePolicy denial of untrusted personal grants.

Existing provider registry and personal transport regressions expanded
(disable/re-enable without shared bearer, exact-model exclusion, malformed
visibility). These are source candidates; no real provider execution or
concurrent reconfiguration proof. The original runtime issuer and meter
witness still need to be carried through the personal transport; do not
enable personal inference using the older descriptor alone. Production HOLD.


## KPROV-02C.2 — Issuer-bound personal model admission (source candidate)

Baseline `bc95d71e6abc8c889e96306f5704125f299f0825`. The existing RuntimePolicyEnforcer now has a host-only,
first-admission contract for explicitly selected, low-risk ordinary direct chat.
It checks the original authenticated durable session, existing owner-consented
unambiguous credential candidate, current provider/model publication and
deployment external inference policy. It never accepts a caller credential ID
or creates a second decision for an already-bound context. The selected normal
policy evaluator is reused, with one model call, zero tool/reasoning calls and
an exact provider/model/credential commitment in its existing frozen issuer
record. Initial canonical plan binding verifies the full commitment and
rejects substituted or widened claims; generic policy evaluation continues
to deny the reserved namespace. No secrets are read or sent.

This initial contract preserves the current operator policy: local-only,
external disabled, or admin-only external configurations deny personal
admission. A distinct explicitly governed personal-vs-shared external
execution policy is still required for the complete consumer design. Do not
change global defaults to work around this. No ordinary or streaming chat
caller is wired yet, and the older Vault/transport descriptor still needs
original plan/meter verification and single reservation before release.
Do not activate this issuer or claim live inference until those boundaries,
fallback and actual consumer proof are complete. Controlled policy regressions
authored; exact-head CI and independent review pending. Production HOLD.

### KPROV-02C.2 — Original meter and session at Vault/transport boundary

Extend the same issuer PR. The personal descriptor requires the original
meter. Vault verifies exact root-plan provenance, current external policy
and durable session in the same transaction before credential locking.
Reserve the external attempt and output cap on the original meter before
decryption; recheck authority/deadline after committed audit. No refund
or second release after the reservation. Common transport passes actual
max_tokens, bounds key resolution and HTTP/SSE deadline to remaining
original time, and denies private-local-only or tool-definition use for
this direct slice. No caller is activated. Tests use real issuer/meter
with controlled session/candidate IO; transport tests mock Vault/HTTP.
Reconcile #1589 publication changes before merge. Exact-head CI/review
and real concurrency/session proof required. Production HOLD.

### KPROV-02C.3 — Canonical expression dispatch for a preauthorized personal plan

The existing governed admission projects the exact root personal claim into
the existing transport descriptor, with no second grant or reservation.
Generic shared/native/embedding reservations reject personal claims. The
existing ExpressionGateway selects only the configured cloud engine for this
claim, and its canonical OpenAI-compatible adapter selects the personal
registry projection rather than shared credentials or discovery. Vault owns
the attempt charge for both text and SSE; ordinary shared behavior is unchanged.
The issuer fixes degraded_allowed=false, and the gateway verifies the exact
provider/model receipt, without writing personal failures into shared engine
circuit state. The disabled cloud engine cannot produce a local fallback.
Controlled gateway/engine tests exercise the real issuer/meter and a mock
transport; they are not live vendor or signed-in acceptance. ChatRuntime
still deliberately strips untrusted personal capability requests, and no
consumer call site selects this issuer yet. Explicit personal connection
selection, scoped discovery/consent, operator policy separation and actual
signed-in activation/proof remain required. Production HOLD.

### KPROV-02C.4 — Explicit personal connection selection (local qualification source)

The canonical direct HTTP and SSE requests accept a typed
`model_connection_scope: "shared" | "personal"` (default shared). A personal
request must name an exact provider/model; no defaults, aliases, metadata
grants or inferred credential choice. The canonical decision pipeline
selects the original personal issuer only for eligible low-risk direct
chat; denial produces a bounded error without approval or shared fallback.
ChatRuntime consumes that issuer's exact plan; original meter/Vault and
transport fences remain. Attachment, explicit memory-save, tool/workflow
and search selection are outside this initial slice.

Operator policy now distinguishes owner-key external inference from shared
external inference. Canonical expression config `policies.allow_personal_external`
defaults false, requires literal true, the existing master `allow_external`
and local/development (not production or local-only mode). This does not
change `require_admin_for_external` for shared credentials or authorize
infrastructure changes. No deployment/default configuration was changed.
AG-UI and consumer controls deliberately remain unavailable until scope
selection is bound to the durable submission/replay contract and credential
inventory/consent. Controlled request, issuer and rejection tests authored;
not signed-in vendor acceptance. Production HOLD.

### KPROV-02D.3B.1 — Exact credential locator at the original issuer (source candidate)

The existing Vault candidate lookup and original RuntimePolicy issuer accept
an optional host-supplied exact UUID locator. The Vault narrows its existing
principal/provider/lifecycle query and requires current exact model consent;
it never decrypts or falls back to another credential. The issuer independently
compares returned identity before freezing the original grant. Omitted locator
retains the sole-active-key rule for existing direct qualification callers.
No ingress or generic metadata adopts the parameter, no new registry, policy
issuer, store, secret release or consumer activation. Seven controlled cases
(two Vault tests and five issuer cases) authored; fresh exact-head CI/review
required. AG-UI binding still depends on #1593 and combined integration.
Production HOLD.

## KPROV-02D.3A — Durable model connection selection (source candidate)

The existing PostgreSQL run ledger records an optional exact provider/model/
connection-scope/credential locator on admission. This is not an execution
grant, secret, model discovery receipt or proof of inference. Migration 89
retains NULL for historical/unbound runs, validates the shape, and prevents
updates to the admitted binding. The existing coordinator and lease carry the
typed locator. Personal bindings require a text-only durable draft; no new
consumer caller is enabled. After the existing exact draft lock, admission
compares the selection with any causal prepared-retry predecessor in the
same principal/conversation. Changed or omitted bindings roll back admission;
historical NULL retries retain legacy unbound behavior and may not become a
bound retry. No extra run ledger or retry engine. Fresh draft edits remain
distinct submissions. Schema preflight, contract cases and disposable
PostgreSQL retry proof authored. RuntimePolicy must still resolve/recheck the
exact current owned credential/consent and bind this locator to the original
plan and meter before AG-UI activation; no client credential ID may grant
execution. Historical/shared automatic requests remain unbound, not certified
for exact provider replay. Production HOLD; local/CI proof pending.

KPROV-02D.3A acceptance repair: exact head f575cf6 failed the convergence
ledger guard and real stop/replay and communications PostgreSQL proofs due to
fixtures omitting migration 89 (jobs 152478044597 and 152478043524; independent
review corroborated). Both fixtures now apply canonical 79 then 89, with 45
as prerequisite in communications; cleanup removes the added trigger function.
No production DDL or assertion change. Fresh exact-head proof pending.

Acceptance follow-up: communications job 152483827564 at 965229c3d5590d281caaeb5dbc78262b87fe8d9b failed applying 79 because migration 44 was also missing. The disposable fixture now applies 44 before 45 and rolls back an aborted explicit migration transaction before cleanup. No production change. Fresh proof required.

### KPROV-02D.3B.2 — Durable AG-UI issuer binding (combined source candidate)

Reconcile pinned #1591 7d2dbfb and #1593 bff6a05 without copying runtimes;
retain both canonical ledger append histories. AG-UI accepts a bounded explicit
connection scope and, for personal selection, canonical UUID locator only on
owned text-only durable draft admissions. Existing local qualification policy
is required; workspace, attachment, opaque or non-durable personal requests
are denied. The coordinator verifies session/current owned model consent via
existing Vault metadata query before durable admission, never reads secrets.
The lease selection is checked against exact request/owner scope before CORTEX
and again before policy and plan construction. The original issuer receives
its exact locator, independently rechecks current consent, and transport
retains its existing secret-release/one-call meter checks. The run ledger
rejects omitted/changed bindings on prepared retries. Explicit shared scope
can persist requested provider/model without claiming exact shared execution
or disabling ordinary shared fallback. Existing unscoped shared and direct
qualification callers retain their current paths. No production setting,
frontend proxy/composer activation, provider secret or deployment change.
Controlled lifecycle/ingress/issuer regressions authored; combined CI,
independent review, live multi-user/provider and signed-in browser proof
required. Production HOLD.

### KPROV-02D.4A — Consumer transport capability (source candidate)

Authenticated AG-UI capabilities now project personal model submission support only when bridge and durable runs are enabled and the existing local qualification external policy permits it. This is not per-credential eligibility, vendor health or an execution grant. The existing CopilotKit gateway rejects explicit personal requests when support is absent, false or inconsistent; it never changes them to shared requests. The existing real SDK/HttpAgent contract test covers forwarding exact scope/locator with verified session headers and denial before agent invocation. No composer selector, persisted retry selection readback, or live provider activation yet. Fresh combined proof required. Production HOLD.

### KPROV-02D.4B — Owner-scoped connection recovery (source candidate)

The existing submission status route gains an explicit connection view. A single principal-scoped PostgreSQL snapshot observes the exact admitted selection or causal prepared retry predecessor; historical null stays null and ambiguous or malformed evidence fails closed. The existing coordinator requires ownership and fresh session read permission, and checks personal consent through the existing Vault metadata lookup and local external policy. Current consent is not provider readiness or an execution grant. The existing CopilotKit status relay validates the bounded receipt and projects only locator metadata, never keys, leases or raw errors. No mutation, new store, migration, or selector activation. Controlled SQL/ingress/relay tests authored; combined CI and real PostgreSQL/browser proof pending. Production HOLD.

### KPROV-02D.4B.1 — Recovery acceptance and session-witness repair

Exact-head Main Quality 49534408850 backend mypy rejected four optional lease selection member accesses; explicitly narrow the existing exact type before reading it, without relaxing any denial. Audit also found connection view used ordinary auth without a fresh runtime witness; preserve existing ordinary status dependency and obtain original witness-bearing principal through canonical chat auth only for private connection view, deny identity mismatch, pass original object into context. Controlled auth and current consent/substitution/disabled/revoked/unbound lifecycle tests authored. No new selector, store, authority or configuration; no production activation. Fresh full CI/review required. Production HOLD.

### KPROV-02D.4C.1 — Governed personal conversation admission (source candidate)

Independent P1 review of 1f52efc7 identified ordinary governed conversation.read denial in the personal issuer. Full pipeline audit also found automatic memory formation made ordinary personal turns inadmissible. Preserve canonical context authorization and require a successfully loaded/empty owned durable conversation, recheck owner in original issuer, allow only conversation.read plus network_access, avoid automatic memory formation for personal qualification and deny explicit memory access before resolution. Extract existing target eligibility predicate under RuntimePolicy unchanged for later catalog reuse. Full decision-pipeline controlled regressions and target predicate cases authored; no live provider, composer activation or weakened gates. Production HOLD.

### KPROV-02D.4C.2 — Owner-scoped personal connection catalog (source candidate)

365376ce Main Quality run 49538330557 failed four new full-decision cases at shared-local adaptive timeout projection (incomplete fixture exposed missing connection scope guard). Restrict that projection to shared requests before reading adaptive settings; no budget or gate change. Ollama 49538330767 separate semantic calibration failure remains. Add existing Vault owner/provider/lifecycle query reuse for bounded UUID-keyset pages of consented locator metadata only; no secret columns, no N+1 probes. RuntimePolicy filters using its extracted target predicate and current local external policy, fresh session/RBAC, strict durable locator contract; no execution grant or availability assertion. Existing settings ingress GET /credentials/chat-connections projects private no-store receipt via original session principal; existing settings relay unchanged. Pagination follows scanned rows, not filtered candidates. Controlled SQL/policy/API tests authored. No composer activation, new store, provider probe, or production config. Fresh CI/review and live proof pending. Production HOLD.

### KPROV-02D.4D.1 — Recovery-aware per-run composer (source candidate)

3a258739 exact head 24/25 workflows passed; Main Quality and First-Boot green, Ollama 49541345547 failed; P1 review thread outdated, not resolved. Reuse canonical settings catalog with owner-scoped authenticated page reads; keep personal selection distinct, stable locator and user-visible suffix, no automatic clearing. Move provider preferences from SDK global properties to explicit per-run hints. All governed submissions check existing admission receipt then connection observation before SDK queue; prepared retry requires explicit matching original binding (including null), current personal consent, no silent credential or shared substitution; non-durable/attached personal blocked. Shared strict projection parser for relay/consumer rejects malformed source and extra fields. Existing backend CAS/issuer remains authority. Controlled tests authored, no browser/live proof or activation; production HOLD.

### KPROV-02D.4D.2 — Consumer regression reconciliation (source candidate)

Exact head `87bdf0333ec4652f25919d76e76977a16f0597bc`: DEV_FAST workflow 49546240710 frontend-fast failed (1,949 passed, 12 failed in four files). Existing isolated catalog fixtures lacked auth context; old source contracts required global model hints. Preserve their assertions at the explicit per-run SDK boundary, preserve unrelated shared selection and mobile checks, and add controlled authenticated personal catalog cases for on-demand selection, cursor reset across accounts, late response rejection, same-account auth revision changes, and forged runtime grants. Scope pages, cursors, click evidence and consumer model selection to original authentication revision; no changes to backend authorization or gates. New tests authored, not yet run; real PostgreSQL admission, authenticated browser/reload/revocation and live personal-provider inference remain unproven. Parent reconciliation, unresolved P1 review and exact-head Ollama remain mandatory. PRODUCTION HOLD.

### KPROV-02D.4D.3 — Workspace compatibility recovery and durable readback (source candidate)

Exact head `89592f34c76bd5207acc66c3679221f0d8c88f37`: DEV_FAST 49547297975 frontend 1,965/1,965 tests (157 files), catalog 13/13; Chat System Burn 49547297606 real disposable PostgreSQL migration 89 binding/retry/substitution test passed (1 passed, optional live Storage skipped). Main Quality and First-Boot passed. Independent P2 on 87bdf033 identified incompatible personal selection unmounting the workspace composer. Gate discovery and selection when workspace context is active, preserve original selection and native composer on context transition, block incompatible explicit send before draft preparation; fence revision-bound sends across connection/workspace changes. No auto-substitution or backend authorization changes. Extend controlled catalog, shell, submission and actual PostgreSQL observation regressions (exact admitted/causal predecessor, foreign scope, mismatch preservation, successor precedence). New revision requires fresh CI; browser/reload/revocation, live personal provider and unresolved P1/P2 review, parent reconciliation and Ollama still outstanding. PRODUCTION HOLD.

### KPROV-02D.4D.4 — Restricted-role Vault lifecycle qualification (source candidate)

Exact head `3c1bcd05b2d245c55ac8c56a7cd50559027dc5b9`: DEV_FAST 49549528088 frontend 1,970/1,970 tests (157 files); Chat System Burn 49549528342 actual disposable PostgreSQL recovery readback passed (1 passed; optional live Storage skipped); Main Quality passed. Extend existing Plugin Ecosystem restricted-role Identity Vault PostgreSQL test, not another harness: real locator-only catalog empty scanned page/cursor, tenant and owner exclusion, exact selection under ambiguity, original RuntimePolicy issuer/meter with real Vault SQL and synthetic key, opt-out/rotation/revocation after issuance, no alternate credential, audited positive release and replay denial. Only local qualification config, registry eligibility and session verification are controlled; no external inference, live session or browser proof claimed. New assertions unexecuted until fresh CI. Both review threads, Ollama and parent reconciliation remain open; PRODUCTION HOLD.

### KPROV-02D.4D.5 — Credential revision fencing (source candidate)

Source audit of 524b0258: original personal plan binds locator/provider/model but previously had no mutation revision; renewed consent after opt-out or rotation could revive an unused original grant. Reuse existing Vault updated_at as a normalized host-only revision from the same consented row query; monotonically advance it on locked personal mutations and consent writes, freeze revision in original policy decision/plan and compare under the credential lock before decryption or budget reservation. Locator-only catalog/recovery contracts remain unchanged. Deny generic creation with injected consent. No migration, external call, deployment or new registry. Extend issuer substitution, Vault row integrity and restricted PostgreSQL opt-out/re-consent and rotate/re-consent regressions. New source requires exact-head CI; live authentication/browser/provider and independent reviews remain unproven. PRODUCTION HOLD.

### KPROV-02D.4D.6 — Exact-head gate remediation (source candidate)

2cc323370096975edd1158afc378b6b6a4bca780 completed 24/26 workflows. Plugin Ecosystem 49551548697 job 152567657296 failed at real PostgreSQL first catalog page with Invalid personal model catalog row; strict type identity rejected a database UUID representation (suspected driver UUID subclass). Normalize only validated UUID instances at Vault database output boundary to stdlib UUID, including cursor and exact candidate. Preserve strict incoming locator validation, scope, ordering, nonzero checks, no secret reads. Extend driver-subclass and invalid-row tests and real cursor round-trip. Fresh CI required to confirm diagnosis. Ollama 49551548745 job 152566988868 failed semantic_calibration/direct_support at 30008.04ms, ExecutionDeadlineExceeded, one model call; no change to deadline, model, or semantic gate. Both review threads and parent reconciliation remain open. Prior Vault proof stopped before release lifecycle; no live personal inference or browser proof. PRODUCTION HOLD.


## KPROV-02D.2 — Save-time personal model listing and explicit consent (source candidate)

Reuse the submitted-key authentication probe's existing fixed-vendor
`/models` response, not shared provider discovery or a new secret-release
path. A bounded, sanitized, deduplicated sample of reported model IDs for
supported OpenAI-compatible fixed external vendors is returned only in the
successful owner credential-creation receipt. Current configured model
visibility filters the sample; no key material, raw provider payload or
list evidence is stored or added to the shared registry. A reported model
ID is not verified chat compatibility, current health or inference access.

The existing personal credential panel uses that one-time receipt for an
explicit model selection and calls the existing owner-scoped consent API.
No auto-consent, selection of a shared model, runtime grant or provider
provisioning bypass. Consent status comes from the durable list/readback;
withdrawal is available even with provider chat disabled. Listing is
ephemeral and cleared on explicit refresh, owner/provider change or
credential lifecycle mutations. Existing saved keys require a separate
governed discovery/refresh path; no stored key is released by this slice.
No activation in AG-UI or production. Focused backend and frontend
regressions authored; exact-head CI/review and live acceptance required.
Production HOLD.

Review repair: exact owner-scoped credential metadata readback keeps the new
credential reachable outside the first list page. Pagination retains the
one-time discovery evidence only within the same authenticated scope; an
explicit refresh, owner/provider/session change, or credential lifecycle
mutation clears it. The pinned row is not counted as part of the paged list.
No creation receipt is substituted for current owner metadata.

### KPROV-02D.4D.11 — Consumer configuration convergence (source candidate)

Reconcile #1592 (985f484dad9036f6bc2d9bb105d898c85225ad4a) with the governed AG-UI connection integration at 59e2bd1a42359052b72ef6031d82800baae7a6bb and current main f41b0935bfa772ef4303c7d14d95850470eef81c. Preserve both source histories, including the static session-witness chat-connections catalog ahead of the new dynamic exact owned credential metadata route. Reuse the original submitted-key verification, bounded ephemeral model sample, explicit durable consent and existing revision-fenced RuntimePolicy/Vault admission; no new registry, secret release, or runtime grant. Retain all existing regressions and add a router matching regression for static versus UUID GET dispatch. Previous separate branch results 25/26 and 4/5 are not combined acceptance. Full exact-head CI, independent review, live personal-provider/browser proof and shared Ollama semantic qualification remain required. #1588 account preference precedence is separate, not incorporated here. PRODUCTION HOLD.

### KPROV-02D.4D.14 — Consumer receipt truthfulness and native envelope evidence (source candidate)

Integrated head 2be553c9d94d217bc1e6301b321b99d83fec1ffb completed 25/26 workflows; exact-head Codex receipt 7762229941. Run 49739552732 native comparison job 153224729517: canonical schema A1/A2 deadline-exceeded 30001.584/30001.827 ms; compact B1/B2 observed 26263.597/26735.894 ms, valid synthetic projections and expected label, prompt evaluation 23275.601/23566.287 ms. Same reference manifest, 30 s and 512-token cap. Diagnostic only, not isolated schema cost or governed semantic qualification. Mandatory job 153224729872 still failed direct_support 30016.41 ms after ordinary authenticated chat passed. Preserve binding, policy and acceptance thresholds. Next existing semantic-compact diagnostic covers historical false-support cases and positive control. Correct Settings blanket unavailability wording to distinguish storage, consent, catalog eligibility and execution. Explicit private/no-store response dependency for successful personal credential list/exact/create/consent receipts; existing static catalog and browser proxy retain their no-store path. Add actual ASGI receipt header regression with controlled Vault/auth and update component expectation. Fresh exact-head CI required. Reconcile current main 1e58cb63dc74af07296ec5b04521cdc33f204d0c handoff only. No production activation. PRODUCTION HOLD.



### KEXPR-01A — Shared Expression configuration authority (source candidate)

Base audited: `204e2d8de5789e66d45fd7ac70d5bc70c0fc7569`. Reuse Models Settings ingress, the existing deployment-wide provider mutation guard, active tenant validation, ExpressionSettings configuration owner, and the existing Expression settings page. Tenant administrators do not inherit shared infrastructure write authority. Return an explicit server-derived management affordance and a whitelisted expression configuration projection; reject unknown patch fields, unsupported engine IDs, malformed provider/model pairs, and duplicate fallbacks before persistence. Explicit empty fallback is valid. Separate engine editing from primary selection, retain persisted unrelated configuration, and remove retired or misleading static-engine controls. No new registry, provider, model, inference path, plugin runtime, authorization grant, or consumer credential release.

Proof at candidate stage: isolated ASGI boundary probe with controlled tenant/config dependencies passed 16 HTTP assertions; modified Python sources compile. Focused repository backend regression cases and frontend ownership source guards authored; full repository suite, exact-head CI, independent review and signed-in browser acceptance outstanding. Configuration readback is not proof of live gateway activation. Next: trace and verify gateway configuration refresh and request-boundary policy/authorization, then role-aware Expression routing through the existing model runtime and qualified providers. Do not treat decision-model experiments, media profiles, or plugins as qualified or delivered by this slice. PRODUCTION HOLD.


### KEXPR-01A continuation — published configuration and generation coherence (source candidate)

PR #1602 first candidate `4f89460a1aa6e8ae2c1d6af18f69b6fa2ba0f43f` on main `204e2d8de5789e66d45fd7ac70d5bc70c0fc7569`: independent Codex receipt no findings, Main Quality Gate and Production First-Boot accepted on that head. Real Ollama Settings discovery, save/reload, shared infrastructure denial and authenticated unforced chat passed in run 50132696368/job 154584032198 (actual `ollama-local`/`qwen3:4b-instruct`, HTTP 14707.76 ms); the later required semantic calibration case `direct_support` failed at 30017.05 ms. Baseline main run 50053334973/job 154305300913 passed the same ordinary chat journey and failed the same semantic calibration case at 30005.63 ms. This is a reproduced pre-existing acceptance failure, NOT a passed job or grounds to waive the gate. No timeout, model, schema, qualification threshold or CI condition changed.

Reuse `config_manager.read_config_snapshot` (atomic read, no config write/observer notification) and the existing ExpressionSettings normalizer; retire the process-local settings singleton, not the process-wide runtime composition. Strict settings readback reports errors; runtime unreadable/malformed configuration denies generation and external authorization instead of reviving defaults. Capture one routing snapshot per gateway generation; keep existing shared circuit state. Recheck published external permission/admin requirement before a late cloud attempt, and let existing GovernedToolModelAdmission/RuntimePolicy and Vault paths consult the current canonical getter. No new permission, budget, runtime, credential release or registry. Explicit primary provider/model selection remains intact; automatic selection and each logical fallback use their own pair, provider-named legacy engine metadata resolves as that engine's own pair, and concrete provider fallback uses the selected endpoint default rather than another provider's model. Actual observed model is unchanged in receipts; do not recycle a stale requested model as fallback attempt evidence.

Candidate-local evidence: Python compile of changed files; 14 isolated gateway/config cases using actual source and atomic temp-file replacement, controlled engine/admission dependencies; 16 isolated real ASGI request checks with controlled tenant/config stores. Added repository regressions for same-gateway next-request activation, concurrent snapshot isolation, malformed config deny, disallowing a late cloud attempt, paired defaults and same existing governed scope transport revocation, and updated the existing settings route fixtures. Development iterations use focused source checks; heavy merge-gate acceptance is requested only on the reviewed final candidate, and existing automatic path-triggered workflows retain their behavior. Full exact-head CI, independent review, actual authenticated settings-to-runtime/browser proof and semantic calibration remain required. No production activation; no new role schema, decision model, creative backend or Transformers plugin. PRODUCTION HOLD.


### KEXPR-01B — Expression boundary (owner approved, 2026-12-18)

An Expression is a discoverable, configurable declaration of how Karen applies
available intelligence and capabilities to a class of work, within authorized
runtime policy. It is not a persona, skill, agent, tool, workflow, provider,
model, memory owner or permission grant. Conversation is foundational and
retains existing model selection; specialized Expressions are optional.
First-party and custom definitions share a versioned contract. Identifiers
are extensible, not a closed enum. Authenticated catalog ownership and scope
must be established independently of identifiers. Capability references
must resolve through the existing capability registry; registration is not
availability, qualification or authorization. CORTEX consumes scoped
advisory awareness; RuntimePolicy and existing execution owners retain authority.
Definitions cannot install dependencies or enable execution.

Development checkpoint: definition contract and reference validation added;
catalog persistence, scoped discovery, foundational lifecycle enforcement,
runtime consumption and consumer acceptance remain open. Focused tests authored,
not yet executed. No production activation.

## KEXPR-01B — Scoped durable Expression definitions (development candidate)

Baseline PR #1602 head `a9254325ef7658e3730bd99987f2b5d74dc9a067`; main
`204e2d8de5789e66d45fd7ac70d5bc70c0fc7569`. Reuse canonical PostgreSQL
transactions, original signed-session witness, current locked account scope, and
central RBAC. Migration 90 stores only current custom personal/workspace
definition metadata, scoped by tenant and owner. Separate permissions authorize
personal edits and workspace edits; the system Conversation definition is
host-owned and Automatic is a selection mode. New definitions start at version
1, updates compare-and-swap the observed version; disabling updates metadata
rather than deleting or resetting the version. Limit 100 per scope. No direct
Supabase client access, no second engine registry or model selection store,
no credential/URL/permission payload. Canonical lifespan registers existing
capability definitions before requests; registration is not readiness.

GET /api/settings/model/expression/definitions and PUT
/api/settings/model/expression/definitions/{scope}/{expression_id} return
inert metadata with runtime_authorized=false. No composer activation, custom
prompt instruction execution, role model preference, extension lifecycle,
model download, or inference change. Only current revisions are retained;
there is no historical-version or idempotent replay API. A lost successful
response must be reconciled via GET, not blindly retried. Disabled metadata
remains visible to the authorized settings catalog.

Development evidence: Python compilation and permissions JSON validation;
25 controlled ASGI checks using actual catalog service, repository and transport
with a controlled session/SQL boundary. No real PostgreSQL or signed session
proof claimed. Auth/RBAC, API and disposable PostgreSQL migration/RLS/CAS
regressions authored; execute full applicable CI and independent review at
merge readiness. Run the PostgreSQL proof on a fresh named
`karen_expression_test` database only with
`KAREN_TEST_DISPOSABLE_DATABASE=1` and
`KAREN_TEST_EXPRESSION_DATABASE_URL` set to the local postgres DSN:
`pytest tests/integration/test_expression_definitions_postgres.py -q`.
Real browser and runtime availability proof pending. PRODUCTION HOLD.


## KEXPR-01C1 — Conversation account preference authority (development candidate)

Baseline draft PR #1602 head `6afdcc3a90ffb03c32cf98c98c84c344610d55d8`.
Continue the existing authenticated account preference endpoint and
`auth_users.preferences.model_selection`: no second preference table,
migration, registry or model runtime. A saved pair is a desired routing hint,
not a provider admission, grant, installed-model assertion or effective runtime
result. Conversation clearing means inherit (workspace then application
defaults); the legacy GET state label "automatic" remains for compatibility.

GET /api/settings/model-selection returns role=conversation, revision,
mode (custom/inherit/invalid) and runtime_authorized=false. Legacy rows
without the revision start at 0; malformed revisions fail closed rather than
silently rolling back. PUT requires an observed strict integral
expected_revision and the existing complete pair or explicit clear. Every
successful mutation advances the revision, including clear and same-pair
writes. Stale/replayed writes return 409. Old PUT clients without the revision
now receive 422; deploy backend and updated frontend together.

Canonical AuthService merges each patch into the freshly row-locked account,
not an unlocked snapshot. Generic update/profile/compatibility writers cannot
modify the two reserved model-selection fields; the historic generic
merge=False patch behavior is retained, not converted to a destructive
replacement. The model-preference PUT requires the original verified session
witness; revalidate under the same account/session transaction and verify
active tenant before the CAS. The chat selector captures the current
authenticated request scope, reads a revision immediately before the save,
and validates the persisted receipt before updating local state. This
protects races after the revision read, not an editor's entire open duration.
Failed or lost receipts are not automatically retried or treated as success.

Development evidence: changed Python files compiled; 5 pure preference unit
tests passed; 23 controlled API cases (including actual ASGI transport and
the existing route regressions) passed with test auth/provider dependencies;
7 controlled actual AuthService method cases passed with controlled SQL and
session-fence boundaries. These are not full pytest, frontend, PostgreSQL,
or real signed-session acceptance. TypeScript component regressions and a
real PostgreSQL concurrent CAS/generic-patch/revocation regression are authored
but unexecuted here. Execute
`pytest tests/integration/test_account_model_preferences_postgres.py -q`
against an already migrated local disposable database named
`karen_account_preferences_test` with
`KAREN_TEST_DISPOSABLE_DATABASE=1` and
`KAREN_TEST_ACCOUNT_PREFERENCES_DATABASE_URL`; never point it at production.
Full applicable exact-head checks, independent review, caller/API
compatibility census, real signed-in browser and runtime verification remain
merge/acceptance gates. No unrelated provider qualification requested in this
development slice. Next: canonical workspace preference owner and its
revision/scoped inheritance projection, followed by specialized Expression
role mappings. No specialized model binding, inference, plugin, provider,
or production activation in this slice. PRODUCTION HOLD.


## KEXPR-01C2 — Versioned workspace Conversation preference and inheritance (development candidate)

Baseline draft PR #1602 head `d6d0680423a90bb80b0daa4a2d13f143a06dda5f`.
The existing PostgreSQL `public.tenants.settings.workspace_model_settings`
block remains the sole workspace preference owner. Its new revision starts
at zero for legacy records; every workspace mutation, including an explicit
inherit reset or response-mode save, increments it under the existing tenant
row lock. Invalid revisions fail closed; incomplete or mismatched saved
provider/model pairs project as invalid, with neither half exposed to the
runtime. Valid legacy selections must still agree with the per-provider map.
The per-provider map is preserved as browsing history when the default is
cleared; clearing removes the active pair and its last-selected alias.
No migration, second preference store, or ChatRuntime execution change.

GET /api/settings/model adds a bounded `workspace_preference` receipt:
role=conversation, revision, mode=custom/inherit/invalid, complete pair or
null pair, runtime_authorized=false. The retained selected/active display
projection falls back to the application pair without blending sources and
is not execution evidence. PUT on that same existing route requires
expected_workspace_revision for tenant preference mutations. A custom
selection requires a complete provider/model pair; workspace_mode=inherit
clears both. A response-mode-only update leaves the model choice untouched.
Shared provider connection operations must be submitted separately and
cannot carry a workspace revision or preference. Unauthorized mixed
infrastructure requests retain the existing 403 boundary; even authorized
mixed requests are rejected before persistence rather than partially
committing across owners. Unknown request fields are rejected. Deploy the
updated backend and clients together.

Reuses the original authenticated session witness, tenant/user-scoped
transaction, current workspace management permission, fresh account lock,
active tenant row lock and canonical RBAC. Generic platform tenant metadata
replacement cannot inject or erase the reserved block, and tenant creation
cannot seed it through the generic settings payload. Existing model runtime
admission, capability/health/license checks and fallback remain authoritative.
The canonical settings component binds saves to its loaded principal and
revision, distinguishes saved workspace selection from inherited application
settings, confirms receipts and offers explicit inherit and response-mode
actions. The mounted duplicate Fallback Models admin tab had submitted
unsupported timeout/auto-download fields and mixed writes; its verified
admin settings reference is removed in favor of the existing canonical
Models & Runtime tab. Broader final reference/CI verification remains
required. A stored response-mode preference is not proof that chat transport
honors it.

Development evidence: Python compile; 6 pure workspace preference unit tests;
14 controlled real ASGI requests through the actual route definitions with
controlled auth/provider/data dependencies; 7 controlled tenant writer cases
with actual writer code and fake transaction/session fence. Updated the
existing Ollama switching smoke contract for versioned workspace receipts
and exercised its 17 mocked cases (no provider requests or actual inference).
Added real database concurrency/role/session revocation and metadata
preservation regression; unexecuted here. Execute
`pytest tests/integration/test_workspace_model_preferences_postgres.py -q`
against an already migrated local disposable database named
`karen_workspace_preferences_test`, with
`KAREN_TEST_DISPOSABLE_DATABASE=1` and
`KAREN_TEST_WORKSPACE_PREFERENCES_DATABASE_URL`.
Full applicable exact-head CI, independent review, TypeScript/Vitest,
real signed-in browser/DB and provider qualification remain merge-stage
gates. Next: specialized Expression-to-model role assignments with
personal/workspace precedence and no runtime grants. PRODUCTION HOLD.


## KEXPR-01D1 — Scoped, revision-bound specialized Expression preferences (development candidate)

Baseline PR #1602 draft head `f77a4eddd14eb47663ee8a05cd8039ae8530a420`
on main `204e2d8de5789e66d45fd7ac70d5bc70c0fc7569`. Expand the existing
host-owned catalog with Coding, Reasoning, Decision support, Research and
Image analysis. These are applications of registered capabilities, not new
capabilities, qualified providers, personas, workflow plans or execution
grants. Decision support is advisory chat generation, not TEv1 integration
or permission to take an action. Research references registered chat,
summarization and evidence reranking contracts, not proof of live web access.
Image analysis references vision analysis, not image generation. The
currently unregistered image-generation/video/music contracts are NOT
invented or presented as supported; internal intent/embedding/other cognitive
functions remain Core-owned. The catalog fails closed if system capability
registration is missing. Custom definitions keep their exact scope identities;
same-named system/workspace/personal definitions do not shadow each other.

Extend the existing authenticated catalog router with GET
`/api/settings/model/expression/definitions/{definition_scope}/{expression_id}/preferences`
and PUT on that path plus `/{preference_scope}`. The request has the observed
definition version, observed preference revision and inherit/disabled/
automatic/custom mode. Custom mode requires a complete concrete model pair,
and this slice accepts only configured enabled shared-provider IDs, not
unverified personal Vault connection identifiers, credentials, aliases,
URLs, install directives or runtime grants. Saved model IDs are desired,
not proven installed, compatible, healthy or qualified. No model inference,
download, promotion or new provider integration is initiated.

Reuse the existing `auth_users.preferences` and `tenants.settings` durable
owners: a reserved `expression_model_preferences` block with exact
definition-scope + ID keys, tenant and preference-owner IDs, definition
version, monotonic preference revision, and typed choice. The catalog
repository exclusively writes this specialized block under the existing
session/account and active tenant row locks, with an exact custom-definition
FOR SHARE lock through commit. Workspace writers acquire the exclusive
tenant lock directly, avoiding a shared-lock upgrade. The PostgreSQL
transaction is scoped to original authenticated actor and tenant; permission
is checked against both the original and current locked roles. The
account/profile and tenant-management generic writers cannot inject or erase
the reserved block, and Conversation remains in its existing settings
contract. No new table, migration, settings store, registry or runtime.
Per-owner cap 256; revisions start at zero, successful writes advance the
revision including inherit, and stale/replayed edits conflict. Disabled
definitions cannot receive active assignments. Workspace preferences cannot
target personal definitions. Workspace disabled is a hard desired-state
ceiling; absent or inherited specialized preferences default disabled.
Any stale binding after a definition edit fails closed until an explicit
version-bound rebind. Corrupt durable state is unavailable, not reset.
Receipts expose both scope revisions and source of desired selection, with
`runtime_authorized=false`. No effective runtime result is asserted.

Development evidence: changed Python sources and regression files compiled;
10 pure binding/ownership/registry/guard tests passed, and 52 controlled
ASGI request checks across the definition and new role-preference routes
passed using actual route, service and repository code with controlled
signed-session, config and SQL dependencies. No real PostgreSQL or model
execution is asserted. Added focused contract tests and real scoped
PostgreSQL two-actor workspace CAS/current-role/session revocation and
custom-version lifecycle regression. Execute the latter against an already
migrated disposable local database named
`karen_expression_role_preferences_test` with
`KAREN_TEST_DISPOSABLE_DATABASE=1` and
`KAREN_TEST_EXPRESSION_ROLE_PREFERENCES_DATABASE_URL`:
`pytest tests/integration/test_expression_role_preferences_postgres.py -q`.
Full applicable exact-head CI, independent review, actual DB/consumer proof,
and existing qualification remain merge-stage gates. Next: expose the scoped
catalog and editable preferences in canonical Models & Runtime UI, integrate
private connection catalog and capability-specific eligibility with existing
runtime/policy owners, then prove authenticated selection/execution. Do not
present these definitions on a live composer or claim consumer readiness
before that evidence. PRODUCTION HOLD.


## KEXPR-01D2 — Scoped Expression preference settings UI (development candidate)

Verified baseline draft PR #1602 head
`19cdf0255b92ec074c2fe8f8b7f2936e006fb136`, base main
`204e2d8de5789e66d45fd7ac70d5bc70c0fc7569`. Extend the existing
Models & Runtime / Expression settings page rather than add a composer,
router, parallel settings authority or navigation owner. The page is keyed
to the authenticated tenant/user/session revision; both shared engine and
specialized requests use the existing scoped API client. Verified the
existing Next catch-all uses the canonical backend proxy, whose retries
are restricted to safe reads. No new proxy route. Shared engine configuration
and the role editor share one normalized provider inventory. An engine or
inventory error does not erase the independent definition catalog; shared
engine writes use principal-scoped transport and confirm their readback.

The catalog presents exact system/workspace/personal identity, definition
lifecycle and registered capability references, excludes Conversation
from specialized edits, and never implies provider qualification. The
selected role reads its exact current preference receipt, displays
personal/workspace saved choices and backend-resolved desired preference
(with source-specific stale/disabled explanations), and edits one scope
using its observed definition version and preference revision. Inherit,
disabled, automatic and custom are supported; stale bindings can be explicitly
rebound. The backend now returns `can_manage_personal` and
`can_manage_workspace` on preference receipts, calculated from the
intersection of original and current locked account RBAC claims; workspace
management is false for a personal definition. These booleans are
configuration affordances only; mutation revalidates authorization and no
runtime grant is conveyed. Client rejects missing, contradictory, wrong-scope,
wrong-version or unconfirmed receipts; no localStorage, browser preference
authority, blind write retry or duplicate mutation. An ambiguous save
requires explicit catalog reload. Old principal/role/provider responses
cannot alter a newly selected context.

Custom choices reuse the existing enabled shared-provider inventory and
the canonical selected-provider model-discovery endpoint, with Ollama's
installed-inventory filter and catalog-only notices; discovery runs only
on explicit refresh. No arbitrary endpoint or credential input, model
download or inference. Manual model ID entry requires the existing provider
manual-entry affordance. Unknown saved IDs remain visible as unverified but
are not treated as discovered models. Policy/qualification/operational
readiness are separate; saved preference is not the running model.
Personal Vault connection binding, custom definition creation/edit UI,
composer activation, qualified role-specific runtime dispatch, decision
model integration, image/video/music generation and Transformers plugin
are not delivered by this checkpoint. This remains a settings-only
development surface under PRODUCTION HOLD.

Focused development proof: modified Python code and regressions compile;
53 controlled ASGI definition/preference requests pass through actual
backend routes/service/repository with controlled SQL/auth/config dependencies,
including original/current-role management projections, personal-target
workspace denial, and all previous scoped binding cases. Six authored
frontend transport-contract cases pass using Node's TypeScript type-strip
execution and an assertion adapter (not TypeScript compiler or Vitest).
Added React component regressions for scoped exact save, read-only workspace,
unknown receipt/reload, provider request races and changed principal;
updated existing source ownership tests and backend service/API/real database
tests. Frontend dependency installation/typecheck, Vitest jsdom, real
PostgreSQL and signed-in browser checks are unexecuted in this cloud checkout,
not passed. No unrelated real provider/Ollama test requested. Full applicable
exact-head CI, independent review, actual DB/browser and qualification remain
merge/acceptance gates. Next: integrate only governed personal-connection
bindings and existing model capability qualification resolution; implement
custom definition editing through the existing versioned catalog, then route
qualified specialized selections through canonical CORTEX/RuntimePolicy/
Model Runtime without granting execution from a preference. PRODUCTION HOLD.


### KEXPR-01D2 continuation — desired-state receipt consistency (source candidate)

Pinned main `862688194a77b573d097a84aee23fa41879aaee8`. The specialized Expression UI validated individual binding shapes and a selected source's choice but accepted impossible backend projections, including personal active desired values despite a workspace disabled ceiling or stale binding, and false default/disabled/stale source labels. Validate the existing authenticated receipt against the documented backend projection invariants: definition disabled before stale, stale before owner sources, workspace disabled ceiling, explicit non-inherited source and matching choice, and default only for inherited/absent bindings. Reject the entire contradictory receipt on GET or PUT confirmation, retaining the established reload/recovery behavior. Do not resolve, update or choose a desired value in the browser; no permission, runtime eligibility, provider probe, qualification or execution change. Legitimate saved personal intent under a workspace ceiling remains editable and its committed revision can be confirmed.

Local evidence: version-pinned actual TypeScript contract tests under Node 24.24.0 and a bounded node:assert/strict adapter: baseline 8/10 passed, corrected 10/10 passed with 112 assertions. Cross-check of 506 legitimate projections generated from the actual backend binding reader and resolver (controlled visible definition/owner inputs; no DB) and 9,614 alternate source/choice substitutions: corrected parser accepts all legitimate and rejects all contradictory cases, original parser accepted 1,372 contradictory substitutions. Two React regression cases authored for GET and PUT, not locally executed. Full TypeScript/Vitest, CI, review, and signed-in consumer proof pending. Existing #1605 qualification and #1606 live diagnostic candidates are orthogonal; #1606 reported exact incomplete coverage on required live deadline, not a successful calibration. PRODUCTION_HOLD=true.

### KEXPR-01D3 — Discovery isolation

Catalog discovery is metadata-only, even when capability registration is
incomplete. Remove the all-or-nothing system capability check from the
authenticated list path. Definition mutation validation, preference mutation
validation, original session fencing and runtime admission remain unchanged.
This does not establish availability or qualify any model. Regression authored
for an empty registry and unchanged mutation denial; execution pending.


KEXPR-01D3 registration assessment: per-definition snapshot of enabled capability IDs, with separate required and optional gaps and definition-disabled precedence. Disabled/deprecated registry entries do not satisfy references. This pure projection is not provider health, model qualification, authorization or runtime wiring. Six regression cases authored; execution pending.

KEXPR-01D3: authenticated definition receipts now include capability_registration (state, required and optional gaps), additive schema v1 metadata only. Existing runtime_authorized remains false. HTTP regression authored; not executed. Consumer rendering and model qualification remain open.

### KEXPR-01D3 — Scoped capability-registration consumer receipt (source candidate)

Source baseline `06fbebad384e5b5f5a3964a59ec2602bc30151c9`. The existing Settings Expression editor was not consuming the authenticated definition's `capability_registration` receipt, so a definition with missing required capabilities looked identical to a completely registered one. Require the existing schema-v1 receipt, validate its state against the reported required/optional gaps and the enabled lifecycle, and reject duplicate, undeclared, wrong-category or malformed gap IDs. Display registered, missing required, missing optional or definition-disabled status, plus reported gap IDs. This is only a registry observation: no qualification, health, execution, provider probe or permission grant. Keep desired preference editing and its existing revision, scope, disabled-definition and authorization controls unchanged; do not convert a missing registration into a new client-side runtime policy. No new endpoint, store, registry or composer integration.

Local evidence: original parser accepts the missing registration regression (7/8 transport test cases with the bounded Node assertion adapter); corrected parser 8/8 cases, 45 assertions, including 16 malformed/grant cases. Three additional React component regression cases authored but not locally executed; exact-head DEV_FAST (actual TypeScript/Vitest), review, full merge acceptance and authenticated consumer journey remain required. PR #1603 remains the separate postmerge Settings ownership correction. Mandatory Ollama semantic calibration still fails at direct_support on main (run 50253702656); no changes to model, deadline, schema or gate. PRODUCTION_HOLD=true.

### KEXPR-QUAL-02 — Live calibration diagnostic integrity (source candidate)

Pinned base `862688194a77b573d097a84aee23fa41879aaee8`. The existing isolated CI semantic calibration gate correctly rejects exhausted meters, non-integer call counts and missing cases, but per-case diagnostics previously used weaker label/call checks and could report a match with an exhausted meter. A deadline during a calibration case also aborted before the aggregate coverage report. Share the exact verdict/budget predicate across per-case reporting, aggregate scoring and the existing gate; include meter exhaustion in case diagnostics. On an inference deadline only, emit bounded coverage of completed cases and the known interrupted case ID, without crediting the interrupted case, and preserve the original deadline failure. Separate provider and effective results; installed/loaded manifest remains corroboration, not executed-revision attestation. No change to inference, time limits, thresholds, model, capability grant, workflow conditions or qualifier issuance.

Local evidence: compiled both changed Python files; reproduced the original exhausted-meter match and rejected it with the candidate; 39 extracted regression cases ran against actual source functions and the actual versioned inventory using a Python standard-library adapter (not repository pytest). Full CI and independent review pending. The repeated mandatory live calibration deadline remains a release blocker; this change only makes partial evidence interpretable. No production activation. PRODUCTION_HOLD=true.
