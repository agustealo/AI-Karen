# Cognitive Contract Ledger

Audit date: 2026-08-24
Scope: `core/memory/`, `core/neuro_recall/`, `core/personalization/`, `core/reasoning/`, `core/context/`, `core/adaptive/`, `core/cortex/`

## Public Contract Inventory

| Concept                  | Canonical owner        | Definition location | Consumers                              | Duplicate?             | Action       |
| ------------------------ | ---------------------- | ------------------- | -------------------------------------- | ---------------------- | ------------ |
| ReasoningDepth           | reasoning/meta         | reasoning/meta/contracts.py:51 | meta, cortex, KIRE                      | yes (cortex/contracts.py:24) | converge     |
| ClaimStatus              | memory                 | memory/contracts.py:27 | memory, belief, cortex                  | yes (reasoning/belief/contracts.py:32) | canonicalize |
| EvidenceType             | reasoning/belief       | reasoning/belief/contracts.py:68 | belief, goals                           | yes (personalization/goals/contracts.py:173) | converge     |
| GoalState                | personalization/goals  | personalization/goals/contracts.py:57 | cortex, goals                           | yes (personalization/contracts.py UserGoalStatus) | converge     |
| VerificationDepth        | cortex/behavior        | cortex/behavior/contracts.py:65 | behavior, KIRE                          | yes (reasoning/meta/contracts.py ReasoningDepth used) | canonicalize |
| Confidence               | belief                 | reasoning/belief/contracts.py: ConfidenceMetrics | meta, cortex, adaptive                  | overloaded (30+ float fields) | split        |
| Salience                 | adaptive/salience      | adaptive/salience/contracts.py:9 | context, memory, goals, cortex          | no                     | keep         |
| GoalSnapshot             | personalization/goals  | personalization/goals/contracts.py:373 | cortex, adaptive                        | no (exists as GoalSnapshot) | keep         |
| MemoryStatus             | memory/types           | memory/types/base.py:94 | memory, cortex                          | no                     | keep         |
| PreferenceState          | personalization        | personalization/contracts.py:45 | personalization, adaptive               | no                     | keep         |
| BehaviorType             | cortex/behavior        | cortex/behavior/contracts.py:9 | cortex, adaptive                        | no                     | keep         |
| SuggestionFeedbackType   | adaptive               | adaptive/contracts.py:61 | adaptive, suggestions                   | yes (adaptive/suggestions/contracts.py:14) | converge     |
| LearningScope            | adaptive/learning      | adaptive/learning/experience/contracts.py:32 | adaptive learning                       | no                     | keep         |
| OutcomeStatus            | adaptive/learning      | adaptive/learning/experience/contracts.py:44 | adaptive learning                       | no                     | keep         |
| RelationshipType         | personalization        | personalization/contracts.py:137 | personalization, cortex                 | no                     | keep         |
| EvidenceStrength         | reasoning/belief       | reasoning/belief/contracts.py:90 | belief, meta                            | no                     | keep         |
| MetaStatus               | reasoning/meta         | reasoning/meta/contracts.py:21 | meta, CORTEX                            | no                     | keep         |
| UserGoalStatus           | personalization        | personalization/contracts.py:86 | personalization, goals                  | yes (personalization/goals/contracts.py GoalState) | converge     |

## Duplicate Enum Classification

| Enum name                | Locations | Classification       | Canonical owner        | Action                          |
| ------------------------- | --------- | --------------------- | ---------------------- | ------------------------------- |
| ReasoningDepth            | reasoning/meta, cortex | IDENTICAL_DUPLICATE | reasoning contracts | Re-export from reasoning during COG-CLOSE-1 |
| ClaimStatus               | memory, reasoning/belief | SEMANTICALLY_DIFFERENT | memory | Canonicalize in memory; belief imports |
| EvidenceType              | reasoning/belief, personalization/goals | IDENTICAL_DUPLICATE | reasoning/belief | Re-export from belief during COG-CLOSE-1 |
| GoalState / UserGoalStatus | personalization/goals, personalization | SEMANTICALLY_DIFFERENT | personalization/goals | Converge during COG-CLOSE-1; GoalState is richer |
| SuggestionFeedbackType    | adaptive, adaptive/suggestions | IDENTICAL_DUPLICATE | adaptive | Remove duplicate from suggestions during COG-CLOSE-1 |
| DriftState / DriftStatus  | personalization, adaptive/drift | SEMANTICALLY_DIFFERENT | adaptive/drift | Keep separate; rename personalization DriftState to PreferenceDriftState |
| ContradictionSeverity     | reasoning, cortex/behavior | IDENTICAL_DUPLICATE (both have LOW/MEDIUM/HIGH/CRITICAL) | reasoning | Re-export from reasoning during COG-CLOSE-1 |

## Concept Boundaries

| Concept                  | Current boundary problem | Recommended fix |
| ------------------------- | ----------------------- | --------------- |
| reasoning depth           | Defined in meta, duplicated in cortex | Single source in reasoning contracts; cortex imports |
| confidence                | 30+ float fields named `confidence` across domains | Split into typed confidence dataclasses per domain |
| verification requirement  | Independent logic in meta and behavior | Meta recommends; behavior decides; single VerificationRequirement contract |
| salience                  | Clean boundary; adaptive owns it | Keep |
| goal snapshot             | GoalSnapshot exists in goals | Export through personalization contracts to cortex |

## KOSA-01B.2A.2C: Core capability ranking evidence (2026-11-30)

**Status: OBSERVED_DIAGNOSTIC; semantic fitness HOLD; no CORTEX activation.**
Owner: IntelligenceRuntime / MLRuntime / CapabilityPredictor; advisory ranking
of enabled core ML definitions only. Operational routes, plugins, health and
authorization remain owned by their existing runtime contracts.

[PR #1455](https://github.com/agustealo/AI-Karen/pull/1455),
exact candidate head `39e68ab07afa4b706ae815dc14e8230514154a1b`.
[Training Engine Proof run 46569266225](https://github.com/agustealo/AI-Karen/actions/runs/46569266225),
job 142376009801 succeeded; artifact 15450195175.
Observed run ID `17d9fa0f1860433ca3c1fb93622f7836`.
Dataset `core-capability-ranking-v1`, 16 synthetic curated cases, 13 with
nonempty relevant sets, 3 ambiguous/out-of-catalog cases. These are not an
independently reviewed holdout or proof of training disjointness.

- CPU DistilBERT, reported model `distilbert-base-uncased`, version `current`;
  fixture revision `12040accade4e8a0f71eabdb258fecc2e7e948be`.
- Registry-format observed artifact SHA-256
  `85a629bb563460819a19652b7a3d489218b2dc6f6ce64a612fec1b044ca75dab`
  matched the fixture baseline at start/end; same encoder instance and
  completion readiness observed. This is not loaded-weight attestation.
- Coverage 16/16; top-1 8/13 (0.6153846154); recall@3 0.8076923077;
  MRR 0.7481684982; unavailable rate 0/16; all 3 ambiguity/out-of-catalog
  cases ranked; mean top-two margin 0.0252236643.
- Analysis latency p50 609.163346 ms, p95 663.530417 ms on this runner.
  This is end-to-end analysis time, not isolated incremental ranking cost.
- Ordinary analysis reported ranking not requested. No authorization,
  promotion, calibrated confidence or immutable revision was claimed.
- Observed errors include summary and drafting ranked as safety
  classification, intent and read-aloud ranked as speech transcription,
  and timer request ranked as transcription despite being outside the core
  catalog. Raw similarity is insufficient for routing or abstention.

Next gate: preserve this baseline; evaluate semantic-specific alternatives
through the existing encoder/model registry, on separately reviewed calibration
and held-out cases, including negative/ambiguous requests, paraphrases and
multi-capability cases. Report coverage, selective error, ranking and latency
without tuning thresholds against this diagnostic and then calling it held-out
proof. Keep explicit internal demand, default OFF, and RuntimePolicy authority.
No promotion or production release until independent evidence and applicable
exact-head acceptance are complete.

## KOSA-01B.2A.2D: Comparative ranking and selective accuracy (2026-11-30)

**Status: OBSERVED_DIAGNOSTIC; operational routing HOLD.** Both CPU encoder
jobs and the existing spaCy/sklearn regression job completed successfully in
[Training Engine Proof 46570437977](https://github.com/agustealo/AI-Karen/actions/runs/46570437977)
at exact source head `b1a88f3081f2a2016387656e28e7c9bd4007273e`. No model promotion, runtime default change,
or independent oracle approval. The three provisional partitions contain 16
cases each; 13/12/12 have relevant sets, respectively. Each encoder executed
all 48 cases; coverage 100% and unavailable rate 0% across all six reports.
All 3/4/4 empty-oracle cases received rankings for each encoder.

| Encoder | Partition | Top-1 | Recall@3 | MRR | Mean margin | P50/P95 analysis ms |
|---|---|---:|---:|---:|---:|---:|
| DistilBERT | baseline | 8/13 | 0.807692 | 0.748168 | 0.025224 | 444.900 / 465.639 |
| DistilBERT | calibration | 7/12 | 0.750000 | 0.706944 | 0.021728 | 446.342 / 465.251 |
| DistilBERT | evaluation | 4/12 | 0.791667 | 0.590278 | 0.019162 | 447.421 / 459.042 |
| MiniLM | baseline | 7/13 | 1.000000 | 0.756410 | 0.095036 | 221.040 / 229.781 |
| MiniLM | calibration | 9/12 | 1.000000 | 0.861111 | 0.083534 | 181.646 / 185.893 |
| MiniLM | evaluation | 8/12 | 1.000000 | 0.805556 | 0.067661 | 182.383 / 194.755 |

Evidence: DistilBERT job 142379957502, artifact 15449637996, observed
SHA-256 `85a629bb563460819a19652b7a3d489218b2dc6f6ce64a612fec1b044ca75dab`;
MiniLM job 142379957341, artifact 15450282666, observed SHA-256
`fdd4fe8a3b820a87c647846109e66fe865f8b74b9e7017f660cccd19ff4dc6bc`.
Both digests matched the respective provisioned fixture baseline at start/end.
The comparison uses different hosted runners, not paired latency measurements;
the default mean pooling baseline and candidate masked mean are intentional
model-specific configurations. These are content observations, not loaded
weight attestation or signed benchmark evidence.

### Exploratory single-candidate abstention analysis

Offline analysis of the recorded case-level rankings (no new inference).
For each encoder separately, enumerate score floors from -1 and observed
calibration top scores, margin floors from 0 and observed calibration top-two
margins. Admit only score >= floor AND margin >= floor. Require at least one
admission and zero incorrect calibration admissions; maximize admitted count,
breaking ties by larger score floor then larger margin floor. A selection is
correct only if the oracle contains exactly one relevant ID and the top-ranked
ID matches it; multi-capability requests and empty oracles require abstention
for this single-selection experiment. Freeze these thresholds before computing
the separate evaluation counts; do not fit against evaluation rows. This
post-hoc exploratory procedure is not a preregistered independent test.

| Encoder | Score floor | Margin floor | Calibration accepted/correct | Evaluation accepted/correct | Evaluation coverage | Accepted error |
|---|---:|---:|---:|---:|---:|---:|
| DistilBERT | 0.7946776821613155 | 0.020073317438583094 | 4/4 | 4/2 | 25% | 50% |
| MiniLM | 0.44519098721490313 | 0.10762518715429248 | 5/5 | 1/1 | 6.25% | 0/1 |

Both rules abstained on all four empty-oracle and the one multi-capability
evaluation case. MiniLM's single correct evaluation admission was memory
scoring; DistilBERT's incorrect admissions were drafting and speech synthesis.
Zero errors on one accepted example cannot establish reliability. Unfiltered
single-candidate correct counts on evaluation were 4/16 and 7/16 respectively.
The top-1 relevance metrics above allow partial relevance on multi-capability
requests and therefore have different denominators and semantics.

Decision: retain MiniLM as a diagnostic shortlist candidate, not a promoted
model. Keep ranking demand disabled by default and CORTEX consumption blocked.
Do not encode the exploratory thresholds in runtime policy or retune them on
this now-observed evaluation partition. Next: executable selective evaluation
using the existing ranking evidence validation, explicit no-admission semantics,
case-group-aware independent review, and a new sealed evaluation partition.
Assess advisory shortlist utility separately from operational single-selection
accuracy and composed actions. Full exact-head acceptance and independent
review remain necessary; no production readiness claim.


## KOSA-01B.2A.2D.3: Executable provisional selective evaluation

**Status: IMPLEMENTATION CANDIDATE; real-encoder and independent acceptance
outstanding.** Existing BenchmarkRunner and ranking validation remain the
owners. The offline diagnostic selects score/margin floors exclusively from
calibration, reports the empirical minimum-error point for each observed
coverage, and replays only the chosen rule on the already-exposed evaluation
partition. No nonzero error-free calibration rule means abstain all; accepted
risk is undefined (JSON null), not zero. Selection is scored against an exact
singleton oracle; multi-capability and empty-oracle admissions are incorrect
for this diagnostic. Top-three shortlist completeness is separate, never a
composition or execution grant. Per-case reasons distinguish missing ranking,
missing margin, no rule, and threshold rejection. Report pairing verifies
canonical partition, exact case fingerprints, distinct IDs/text, run IDs and
encoder identity; this is not cryptographic provenance or independent review.

The existing real-encoder proof repeats calibration immediately before
evaluation in the same offline process and reports both run IDs and selective
results. This adds 16 probes per encoder, without changing historical
comparative evidence. Full observed ranking coverage is still required in
both runs; selective accuracy does not become a new release or promotion gate.
The current exposed partitions cannot be admitted as independent evidence.
A fresh sealed group-reviewed oracle and trustworthy provenance are still
required. No runtime selector, model default, authorization or promotion
changes. Existing gates remain mandatory. New tests are pending exact-head
execution; no test success or new real-encoder measurements claimed.


## KOSA-01B.2A.2D.4B: Local calibration freeze and cohort integrity

**Implementation candidate; no independent admission.** At previous head
394038501e3c2172022d57d015bd6b4c09fcebe4 Training Engine Proof
46573588891 completed 3/3 jobs (139 regression passes, 3 skips; 128 encoder
probes). DistilBERT reproduced 2/4 correct admissions on evaluation, MiniLM
1/1. Existing evidence and qualification prerequisites are recorded in
PR #1455 comment 7300488935. The previous head's Cognitive Proof failed in
shared reasoning fixtures; repair remains with #1459.

The canonical runner now freezes the calibration-only threshold, exact case
fingerprints, ranking scores digest, catalog digest, observed artifact and
config fingerprints, checkout revision, run ID and local time BEFORE evaluation
inference. Replay consumes the immutable projection and original seal; it does
not invoke threshold fitting. It checks evaluation identity and ordering,
calibration corpus drift and catalog consistency. The existing offline script
rechecks encoder readiness/artifact/config at the freeze boundary and completion,
emits the local seal before evaluation, and retains the full freeze in the JSON
artifact. Local timestamps, checkout claims and SHA-256 are not external
attestation, loaded-weight proof or independent custody.

A bounded structural grouped-corpus validator checks exact ordered commitments,
nonempty declared groups, normalized ID/text overlap, group overlap, distinct
holdout version and core capability oracle IDs. It is a pure preflight, not a
holdout executor or reviewer authority. The caller must supply the complete
exposed development inventory and externally controlled commitments; this
function cannot prove completeness of that inventory or semantic independence.
Existing exposed probes are not independently reviewed and cannot be promoted.
No new store, registry, runtime selection or approval path. Independent
custodian, genuinely unseen cases, reviewer and preregistered statistical
targets remain outstanding. New exact-head tests/CI pending.


## KOSA-01B.2A.2D.4C: Conditional grouped statistical qualification

**Implementation candidate; independent qualification HOLD.** Previous head
c5c3254bc3f3a9d08a50c91ea0ea64236a320e8b passed all three Training Engine
Proof 46574427648 jobs (140 regression passes, 3 skips). Both real encoders
emitted a calibration freeze before evaluation inference, with matching
configuration and artifact observations. MiniLM seal
da85935582f1f29c6e3743c945f2efd8c6d0c8fe4b193d735855c528b6873c08;
DistilBERT seal
c3d0d5341682298accebc7f91ce75e146a987d4b00bc793ea0b23c7e22e38d43.
Artifacts 15451708603 and 15452427514, respectively. Selective correct
admissions remained 1/1 and 2/4. No independent review.

Explicit proposed criteria and local plan digest bind the existing calibration
freeze, ordered development/holdout commitments, endpoint ceilings, minimum
eligible group counts, family alpha and method version before evaluation.
No default production thresholds or automatic approval. The canonical runner
can assess supplied exact case-bound observations, without opening a new
holdout execution path. Separate group-level endpoints count any failure in a
declared group: accepted selection error, singleton coverage failure, negative
admissions, multi-capability single-selection admissions, complete shortlist
failure, multi-capability shortlist failure and each canonical capability's
shortlist omission. All declared endpoints share a Bonferroni error budget;
one-sided exact binomial upper bounds are conditional on independent,
representative group trials. Missing denominators yield null, missing rankings
block both numerical target summaries, and duplicated paraphrases within a
group do not increase its statistical count. Shortlist and selection numerical
targets are separate, not execution permission or promotion.

The local plan cannot prove independent custody, complete development inventory,
reviewer truth, representative sampling or training disjointness. The supplied
report is not a trusted external receipt. All independent/admission/promotion
flags remain false regardless of numerical targets. Independently agreed
criteria, reviewed groups, trusted pre-exposure commitments, a governed holdout
execution path and actual independent evidence remain outstanding. No change to
runtime routing or release gates. New exact-head regression execution pending.

Read-back hardening: grouped assessment additionally requires all 48 known
exposed semantic probes in the committed development inventory, permitting
only group annotations to differ from the canonical case fingerprints. It
rechecks the exact calibration corpus against the freeze. Unknown external
exposures remain unproven. Synthetic positive and negative statistical tests
exercise numerical target satisfaction without granting independent admission.


## KOSA-01B.2A.2D.4E: Owner-scoped semantic corpus source preflight

Previous head ebad55be2325b6861145dc38c338358ec89b0509 Training Engine Proof
46575927995 completed 3/3 jobs (144 regression passes, 3 skips).
The independent review and merge gates remain outstanding.

Reuse the canonical ArtifactStore.read_owner_active_text_bounded contract
(Supabase implementation verifies owner, active file row, expected digest,
bounded streamed bytes and actual digest). KCM dataset manifests and
TrainingEvidenceResolver are training-specific; do not repurpose training
consent/verification or classifier/OPE receipts as semantic custody. No new
storage backend, dataset registry, file API or promotion authority.

The internal semantic custody preflight resolves ordered existing text artifact
references as the authenticated custodian, requires a distinct same-tenant
session-bound evaluator, rechecks both principal snapshots across each await,
validates actual byte digests, strict versioned inert JSON shard envelopes,
canonical case fields, exact committed ordered cohort fingerprints, known
exposed development inventory and group/identity/text separation. Up to 32
bounded 64 KiB shards and 1000 cases per cohort; never bypass the existing
bounded text reader. Returns only a redacted immutable observation and
fingerprints, not prompts, labels, source bytes or execution permission.
The canonical development inventory check is shared with qualification.

This is a non-atomic current source observation, NOT a trusted sealed corpus
registration, proof of authorship, source exclusivity, prior non-exposure,
reviewer independence or training disjointness. No caller-supplied principal
may bypass the trusted authentication boundary. A real custodian, independent
reviewer, durable preregistration/withdrawal and atomic execution claim remain
prerequisites. Existing owner artifact APIs are not a sealed-vault access
policy. No new public ingress or executor wired; actual PostgreSQL/Storage
integration and new exact-head CI still required. Tests use synthetic scoped
artifact readbacks only.


## KOSA-01B.2A.2D.4F: Durable non-authorizing custody proposal

The canonical OutcomeStore now admits a narrow redacted
semantic_custody_proposal_v1 envelope, with strict UUID actor scope,
deterministic tenant/custodian/exact holdout identity, SHA-256 commitments,
and chronological timestamps. No authority booleans or arbitrary payload
fields are accepted. The adapter checks the existing calibration freeze and
plan, resolves live custodian artifacts again rather than trusting supplied
observations, rechecks principals, appends uniquely and verifies exact scoped
read-back. Stable source commitment excludes the observation time and binds
ordered artifact references plus structural inventory evidence. No raw cases
or reviewer labels are persisted. Repeated or retargeted exact holdout within
the same custodian scope conflicts; this is not global non-exposure proof.

The only record is a historical proposal, not reviewer approval, execution
claim or proof of external preregistration time. A committed proposal can
remain after an uncertain response/expired session; it cannot be consumed as
approval. Multi-artifact snapshots remain non-atomic. No new table, registry,
API, provider execution or activation. Actual independent author/reviewer
verification, confirmation/withdrawal and atomic claim are not implemented.
Synthetic unit tests verify redaction, scoped readback, strict store schema,
replay/retargeting, missing source and lost write. Real PostgreSQL and Storage
integration for this schema and fresh exact-head CI remain required.

The existing Cognitive Review PostgreSQL Proof runs
test_kcm_curated_oracle_postgres.py against its dedicated disposable database.
That test now exercises the semantic proposal schema with synthetic redacted
payloads: strict append, exact read-back, replay and forged approval denial,
tenant RLS, same-tenant wrong-user scoped lookup, and numeric evidence isolation.
This is pending execution and does not prove the real corpus Storage path.


## KOSA-01B.2A.2D.4G: Scoped semantic proposal acknowledgment and withdrawal

Previous head c58299fdb23e0741133b05432fff231c3e7c399a passed Training
Engine Proof 46577479523 (147 regression passes, 3 skips) and Cognitive
Review PostgreSQL Proof 46577479542 including the actual oracle integration
test and synthetic proposal schema. Cognitive Proof still fails the shared
reasoning paths, repaired separately on #1459. No merge or independent review.

The internal GovernedSemanticCustodyReview adapter uses existing benchmark
oracle-review permission, same-tenant three-distinct session-bound actors,
exact scoped proposal reads, fresh live artifact observation and frozen
calibration/plan checks. Redacted semantic_custody_review_v1 events bind
the exact proposal digest, original reviewer, evaluator, holdout commitment
and deterministic confirmation/withdrawal identities. Confirmation is strict
append and exact read-back. Consumption rechecks live sources and the final
ledger snapshot; withdrawal is restrictive and does not require a readable
artifact. No favorable authority fields are accepted. The original authorized
reviewer can append one withdrawal; malformed/foreign evidence fails closed.

This is a reviewer acknowledgment only, not actual independent authorship,
group truth, prior non-exposure, statistical qualification, or execution
admission. Trusted authentication composition, real human review, source
exclusivity, atomic claim/revocation fence, expiry policy and real Storage
integration remain outstanding. The adapter is not wired to public ingress.
New regression tests are synthetic; exact-head execution pending.

The existing disposable PostgreSQL oracle proof also exercises semantic
confirmation/withdrawal event schema persistence, exact read-back, three
distinct actor identifiers, duplicate rejection, forged metadata denial,
cross-tenant RLS, wrong-user lookup isolation and numeric evidence isolation.
This uses synthetic acknowledgment metadata, not independent human review
or actual Storage custody. Fresh execution is pending.


## KOSA-01B.2A.2D.4H: Atomic ledger reservation (non-authorizing)

Previous exact head 2d4614caf021d556f4fc7c083b94d1380a824eef passed
Training Engine Proof 46578795626 and Cognitive Review PostgreSQL Proof
46578795613. Shared reasoning Cognitive Proof remains blocked on this branch.
No independent human review or live Storage evidence follows.

Reuse canonical async_transaction_scope and strict append_in_transaction.
Semantic confirmation, withdrawal and reservation now serialize on the existing
scoped proposal row (FOR UPDATE, read committed only); re-read exact rows
after lock acquisition, validate proposal/confirmation digests and actor/
plan/source commitments, deny withdrawal-before-reservation and duplicate
reservation. Reject generic non-strict saves and reserved-ID spoofing.
Reuse the existing benchmark evidence age setting for confirmation freshness
at reservation. A withdrawal after reservation remains restrictive; no
provider cancellation or runtime lease is implied.

Internal reserve_evaluation re-inspects live owner sources and the exact
review pair, then appends one deterministic semantic_evaluation_reservation_v1
record via PostgreSQL and verifies scoped read-back. It cannot use the
in-memory store. The record is historical, not a capability token; all
independent admission, runtime authorization and promotion flags remain false.
No new migration/store, public endpoint or holdout inference. Source access
and actor session revocation are not in the same transaction; actual reviewer
independence, auth composition, controlled access, execution lease/terminal
recovery and integration proof remain required. DB-direct writes by privileged
actors are outside this application fence. A committed reservation is spent
even after a lost response; no retry may silently create a second one.

Existing disposable PostgreSQL test adds concurrent duplicate reservation,
strict-path/commitment denial, withdrawal after reservation and replay
denial, exact read-back and RLS isolation. Pending exact-head execution.


## KOSA-01B.2A.2D.4I.1: Ordered ledger races and conservative response recovery

Reconciled head 37cf8889728f3a8f01346ae1bef738cba39d97b1 passed 13/14
workflows including Main Quality, Cognitive Proof, Training Engine and
Cognitive Review PostgreSQL. Ollama Settings Live E2E 46595078457 failed
gateway_provenance_unverified at reasoned_response. No merge or bypass.

Reuse canonical strict scoped OutcomeStore reads for owner-only historical
reservation recovery. Exact proposal, confirmation, reservation and optional
withdrawal identities/digests must reconcile; the resulting observation says
only spent slot and unknown execution outcome, with retry/runtime/promotion
authority false. No corpus/source read, new storage, new schema, terminal
receipt fabrication or provider execution. Absence is not retry permission.
Caller must obtain the owner principal from trusted authentication.
Withdrawal clocks are not commit order; a later committed withdrawal may
carry an earlier event clock than a reservation. Source/reviewer freshness
is not inferred from historical recovery. Real source release, executor
admission and actual terminal evidence remain outstanding.

Extend the existing disposable PostgreSQL test with both ordered
withdrawal/reservation interleavings: hold the winner's proposal row lock,
start the contender in a separate canonical transaction, observe the actual
pg_blocking_pids wait edge before committing, assert exact persisted events
and conservative recovery. Also cover owner-only recovery, altered plan
digest, withdrawn state and unknown outcome. New tests pending execution.


## KSR-01..04: Conversation History, Hybrid Search, Grounded Recall & Organization (2026-12-02)

**Status: `LOCAL_VERIFIED` PASS on branch `dev/local-kint-cap07-h3-persona`; `REMOTE_CI_VERIFIED` HOLD/PENDING; `PRODUCTION_DEPLOYED` HOLD.**

Landed across five incremental slices on top of `main` (`a990118b8d`):
- Slice 1 (`1aae051af7`): `KSR-TITLE` / `KSR-PAGE` / `KSR-LIFECYCLE` — deterministic & multilingual title synthesis (`conversation_title.py`), atomic turn title promotion + user rename protection (`update_title_if_eligible`), keyset history pagination (`before_updated_at`, `before_conversation_id`), shell reuse & creation coalescing in `SessionProvider`.
- Slice 2 (`bdcd74a73a`): `KSR-SUMMARY` / `KSR-RESUME` — strictly read-only, revision-bound grounded summaries and work-resumption brief (`conversation_recall.py`, `update_summary_if_current`, `GET /{conversation_id}/recall`, `POST /{conversation_id}/recall/refresh`), separating verified capability outcomes from unexecuted suggestions, user decisions, outstanding slots, blockers, and unsent drafts while blocking private-persona leakage.
- Slice 3 (`e836359c9d`): `KSR-HYBRID` — PostgreSQL-native lexical (`strpos`), multilingual FTS (`websearch_to_tsquery('english')`, `plainto_tsquery('simple')`, `ts_rank_cd`, `ts_headline`), qualified `pgvector` HNSW cosine lookup on `memory_items` (`search_owned_hybrid`, `POST /api/conversations/search/hybrid`), date/archived filters, relevance keyset pagination, and honest semantic degradation while keeping `POST /api/conversations/search` unchanged.
- Slice 4 (`f5c813cec2`): `KSR-ORGANIZATION` — migration `supabase/migrations/20261202010000_80_conversation_collections.sql` (`public.conversation_collections`, `public.conversation_collection_members`, forced owner RLS, `ON DELETE CASCADE`), non-authoritative clustering & relatedness (`conversation_organization.py`), collections CRUD/membership + `/organization/suggestions` + `/{conversation_id}/related` + recall `related_conversations` enrichment, and consumer UI Archive/Restore + Collections + Suggested groups controls.
- Slice 5 (this commit): Live PostgreSQL 17.6 benchmark & deletion proof, authenticated Chromium consumer Recall acceptance (`ksr-recall-local-acceptance.spec.ts`), and ledger update.

### Changed Owners
- Domain modules: `src/ai_karen_engine/core/runtime/conversation_title.py`, `src/ai_karen_engine/core/runtime/conversation_recall.py`, `src/ai_karen_engine/core/runtime/conversation_organization.py`.
- Persistence & gateway: `src/ai_karen_engine/services/database/repositories/conversation_repository.py`, `src/ai_karen_engine/services/database/repositories/postgres_conversation_repository.py`, `src/ai_karen_engine/core/runtime/conversation_runtime_gateway.py`, `supabase/migrations/20261202010000_80_conversation_collections.sql`.
- API & consumer UI: `src/ai_karen_engine/api_routes/chat/conversation.py`, `src/ui_launchers/Karen-AI-Theme/src/lib/api.ts`, `src/ui_launchers/Karen-AI-Theme/src/components/chat/SessionProvider.tsx`, `src/ui_launchers/Karen-AI-Theme/src/components/chat/copilotkit/KarenCopilotConsumerChat.tsx`.

### Directly Observed Verification (Local Docker Stack & Host Chromium)
- **Live PostgreSQL 17.6 benchmark (real local account, 5 iterations each):** `list_owned_snapshots` page 1 min 22.53 / median 24.50 / max 34.94 ms; page 2 keyset min 22.12 / median 22.89 / max 23.79 ms; `search_owned_text` min 9.23 / median 9.82 / max 11.71 ms; `search_owned_hybrid` min 56.50 / median 57.82 / max 70.04 ms; `list_owned_collections` min 1.26 / median 1.58 / max 2.90 ms; `list_suggested_groups` min 14.83 / median 16.31 / max 16.99 ms; `get_owned_recall_brief` min 15.03 / median 16.48 / max 18.13 ms. `EXPLAIN (ANALYZE, BUFFERS)`: keyset list Execution Time 0.185 ms, hybrid search Execution Time 42.327 ms.
- **Deletion & isolation proof (PostgreSQL 17.6):** deleting a member conversation immediately removed it from `search_owned_text`, `search_owned_hybrid`, `list_owned_collections` (via `ON DELETE CASCADE`), and `list_organization_candidates`; deleting a collection preserved all canonical conversations; private-persona conversations (`persona_scope_id`) and cross-tenant actors are denied across list, search, hybrid search, recall, collections, and suggestions.
- **Semantic vector disclosure:** the local PostgreSQL `memory_items` table currently holds 0 indexed conversation vectors (`no_indexed_vectors` honest degradation verified on real account); `pgvector` HNSW cosine retrieval (`semantic_status='applied'`) was verified against synthetic 768-dim test vectors in live PostgreSQL 17.6 with full cleanup verified (`CLEANUP_VERIFIED_ZERO_SYNTHETIC_ROWS`).
- **Authenticated Chromium E2E (`ksr-recall-local-acceptance.spec.ts`, live local stack `http://127.0.0.1:8010`, zero API stubs):** 1 passed in 9.9s (opt-out skip verified when flags absent: 1 skipped), covering keyset `Load more conversations`, exact search, `Smart hybrid` + `Include archived` search with clean excerpts, `Suggested groups (not saved)`, Saved `Collections` create/rename/reload/membership/delete without losing conversations, `Archive` / `Restore`, and read-only `Resume brief` / `Refresh summary` / `Related conversations` navigation with 0 `/api/copilotkit`, `/api/chat`, or `/api/automation` POST calls and 0 page errors.

### Remaining Release Gates
- Review and verify remote GitHub Actions CI checks on `dev/local-kint-cap07-h3-persona` (`REMOTE_CI_VERIFIED`: HOLD until observed green).
- Index non-private conversation embeddings into `memory_items` in target environments to activate live `semantic_status='applied'` beyond lexical + FTS retrieval.
- Execute production-origin smoke and release acceptance against a deployed target (`PRODUCTION_DEPLOYED`: HOLD).


## KAREN V3.3 | Local-Only Workspace Hardening & Acceptance (L01–L09) (2026-12-02)

**Status: `LOCAL_ONLY_VERIFIED` PASS (Gates L01–L08 PASS; L09 core, SQL, UI build, browser & offline smoke PASS; 2 pre-existing unrelated unit test failures documented below). Telegram host remains `KAREN_CHANNEL_HOST_ENABLED=false` (PR `#1468–#1471` boundary untouched).**

### Scope & Canonical Owners Modified/Added
- **Runtime & policy failsafe:** `src/ai_karen_engine/config/runtime.py` (`local_only_mode_enabled()` + `RuntimeSettings.apply_env_overrides()`), `src/ai_karen_engine/core/runtime/policy/runtime_policy.py`, `src/ai_karen_engine/core/expression/settings.py`, `src/ai_karen_engine/core/runtime/chat_runtime.py`.
- **Model inventory, provider execution & settings truth:** `src/ai_karen_engine/core/model_runtime/ollama_model_inventory.py`, `src/ai_karen_engine/integrations/providers/ollama_provider.py`, `src/ai_karen_engine/core/model_runtime/provider_execution.py`, `src/ai_karen_engine/api_routes/models/settings.py` (external providers fail closed with `policy_allowed=false`, `user_selectable=false`, `health_status="unavailable"`; `:cloud`/remote Ollama tags excluded & denied).
- **Web search & channel host isolation:** `src/ai_karen_engine/config/web_search.py`, `src/ai_karen_engine/services/search/web_search_provider_registry.py`, `src/ai_karen_engine/services/search/web_search_client.py`, `src/ai_karen_engine/config/channels.py` (`load_channel_host_settings()` rejects `KAREN_CHANNEL_HOST_ENABLED=true` when `KAREN_LOCAL_ONLY_MODE=true`).
- **Compose, templates, smoke & test isolation:** `docker-compose.yml` (loopback host ports, Redis password URL wiring, strict defaults), `deploy/compose/docker-compose.local-only.yml` (strict local-only overlay with Redis `noeviction` + AOF `always`, `HF_HUB_OFFLINE=1`, `KAREN_LOCAL_ONLY_MODE=true`, fail-closed `KARI_JOB_ENC_KEY`, `searxng` gated under `external-search` profile), `.env.example`, `.env.local.example`, `README.md`, `conftest.py` (prevents workstation `.env` from leaking `KAREN_LOCAL_ONLY_MODE=true` into non-local tests), `scripts/ci/production-first-boot-smoke.sh` (opt-in `KAREN_SMOKE_HF_HUB_OFFLINE` & `KAREN_SMOKE_HF_CACHE_DIR` passthrough).
- **Contracts:** `tests/architecture/test_local_only_mode_contract.py`, `tests/architecture/test_ollama_optional_adapter_contract.py`.

### Gate Summary (L01–L09)
- **L01 Database & RLS:** PASS — `supabase_db_karen-local` reconciled to `93/93` SQL migrations (PG `17.6`, `vector 0.8.0`; `DATABASE_URL`/`POSTGRES_URL`/`AUTH_DATABASE_URL` verified in `ai-karen-api`); restored `pgvector/pgvector:pg16` RLS check with `NOSUPERUSER NOBYPASSRLS` role showed `0/0/0/0/0` foreign-tenant rows vs owner `431` conversations & `21` `profile_fact` rows.
- **L02 First-run, Auth, Rate Limit & Session Revocation:** PASS — `/health/live`, `/ready`, `/api/auth/health` `200`; `/api/auth/first-run` `false`; unauthenticated `/api/auth/me` & `/api/copilot` `401`; login `200` with `auth_strict` Redis headers (`x-ratelimit-limit: 10`, `rl:*` keys in Redis); foreign conversation `404`; `/api/auth/logout` `200` -> reused Bearer & refresh rejected `401`.
- **L03 Local Inference & Provider Governance:** PASS — `/api/settings/model` shows `openai`/`anthropic`/`gemini` `policy_allowed=False`, `user_selectable=False`, `health_status="unavailable"`; `/api/settings/model/providers/ollama/models` lists `18` models including `qwen3:4b-instruct` with `minimax-m2.5:cloud` excluded; streaming & non-streaming `/api/chat` with `ollama`/`qwen3:4b-instruct` returned `200` (`actual_provider='ollama-local'`, `response_source='provider_runtime'`); `:cloud` & `openai` denied `503`.
- **L04 Durable Memory (Canonical Path):** PASS — verified across sessions via `ChatRuntime` (`MemoryFormation` + `NeuroRecall`), superseding, container restart persistence, and cascade deletion (`0` residual rows).
- **L05 Agents, Actions & Redis Durability:** PASS — `/api/agent-runtime/catalog` `200`; `/api/chat` capability check (`cortex_intent='task_completion'`); `/api/timers/` `403` RBAC (`timer:write`); `/api/tasks/` create + fail-closed `503` (`persona.conversation_scope_denied`, honest `Failed` terminal state) + delete; `/api/automation/cron` create/cancel `200`; Redis `maxmemory-policy: noeviction`, `appendonly: yes`, `appendfsync: always`.
- **L06 Browser / UI (`http://127.0.0.1:8010`):** PASS — `e2e/ksr-recall-local-acceptance.spec.ts --project=chromium` (`1 passed`, `17.9s`, exit `0`); headless Chromium script `l06_browser_acceptance.mjs` (`L06_BROWSER_ACCEPTANCE=PASS`, `0` `pageerror` exceptions, keyboard `Tab`, UI picker showing only `ollama · 18 ready models`, external providers hidden/unavailable, Settings view & live Ollama `/dashboard` chat reply verified, synthetic conversation deleted HTTP `200`).
- **L07 Backup, Restore & Fernet Key Parity:** PASS — `supabase_karen_local_backup_post93.dump` restored into `pgvector/pgvector:pg16` with exact 7-table parity (`auth_users:3`, `tenants:1`, `conversations:431`, `messages:932`, `profile_fact:21`, `memory_items:0`, `migrations:93`); `KARI_JOB_ENC_KEY` in `ai-karen-api` verified against `.env` & backup (`sha256` prefix `fb1fe09e8a54`) with `encrypt_data`/`decrypt_data` round-trip `True`.
- **L08 Offline / Egress-Blocked Proof:** PASS — `ai-karen-searxng` `Exited (0)`; `WebSearchClient().search(...)` returned `provider="none"` (unavailable) with zero network I/O; `HfApi().model_info("gpt2")` raised `OfflineModeIsEnabled`; `load_channel_host_settings().enabled=False`; `ai-karen-api` on `--internal` Docker network blocked external sockets (`OSError`/`gaierror`).
- **L09 Static, Regression, Disposable Postgres & Smoke:**
  - `compileall -q src/ai_karen_engine src/models src/__init__.py` exit `0`; `ruff check conftest.py` exit `0`; 0 lint errors introduced in edited hunks (`2460` pre-existing repo-wide); `mypy` `NOT_INSTALLED`.
  - Backend 21 architecture/extension suites: `415 passed, 1 failed` (`0` skips); sole failure is pre-existing `main` test listed below.
  - 4 disposable PostgreSQL SQL suites (`pgvector/pgvector:pg16` + `redis:7-alpine`): `4 passed in 4.95s` (`0` failures, `0` skips).
  - Frontend build & Vitest: `npm run ci:forbid-mocks` PASS, `npm run typecheck` PASS, `npm run build` exit `0`, `npx vitest run --maxWorkers=2` `146 passed | 1 failed (147)` (`1836 passed | 1 failed`), sole failure pre-existing KSR branch drift listed below.
  - Production first-boot smoke: `docker build --target app --build-arg PROFILE=runtime ... -t ai-karen-api:beta .` exit `0`; `test_first_run_system_contract.py` + `test_composer_draft_schema_preflight.py` `23 passed in 1.22s`; offline `production-first-boot-smoke.sh` (`KAREN_SMOKE_HF_HUB_OFFLINE=1` + staged `./models/transformers`) passed (`PRODUCTION FIRST-RUN SMOKE PASSED`, exit `0`).

### Pre-Existing Findings & Operational Caveats
- `POST /api/memory/memory/commit` returns `500` (`'MemoryRuntimeManager' object has no attribute 'commit'`); canonical `ChatRuntime` memory path works end-to-end.
- `/api/tasks/{id}/execute` fails closed (`503` via `persona.conversation_scope_denied`), persisting honest `Failed` terminal state.
- `/api/timers/` returns `403` for local `admin@karen.ai` (RBAC permission set lacks `timer:write`).
- Live `supabase_db_karen-local` binds host `0.0.0.0:54342` (Supabase CLI host binding) and runs PG `17.6`, whereas `supabase/config.toml` declares PG `15` and `production-first-boot-smoke.sh` runs PG `16`.
- Bare `production-first-boot-smoke.sh` without staged `/root/.cache/huggingface/hub` or `KAREN_SMOKE_HF_HUB_OFFLINE=1` timed out at liveness (`180s`) downloading HF Hub weights (`create_app()` with `HF_HUB_OFFLINE=1` completes in `7.41s`).
- Pre-existing `main` unit failure (`PR #1356` / `8dff88e137`): `tests/architecture/test_local_first_prompt_and_distilbert_contract.py::test_chat_runtime_uses_canonical_semantic_prompt_version` (`chat_runtime.py` selects `prompt_id` dynamically).
- Pre-existing KSR branch UI Vitest failure (`1aae051af7..f5c813cec2`): `tests/karen-copilotkit-acceptance-preview.test.ts:152` (`SessionProvider.tsx` `updateSessionTitle` deps changed to `[strictInitialSession]`).


## KAUTO-LOCAL-01: Conversational Action Integrity (KAUTO-01A..01G) & KIS Integration (2026-12-02)

**Status: `LOCAL_VERIFIED` PASS on branch `dev/local-kint-cap07-h3-persona`; `REMOTE_CI_VERIFIED` HOLD/PENDING; `PRODUCTION_DEPLOYED` HOLD.**

### Scope & Canonical Owners Modified/Added
- **CORTEX routing, proposal staging & execution fence (`KAUTO-01A..01D`):** `src/ai_karen_engine/core/cortex/routing_intents.py`, `src/ai_karen_engine/core/runtime/automation_receipt_contract.py` (`validate_automation_proposal`, `validate_automation_receipt`), `src/ai_karen_engine/core/runtime/direct_capability_executor.py` (`compute_automation_proposal_digest`, `build_canonical_automation_command`, `_discover_eligible_agents`, `_inspect_web_search_availability`, `_inspect_runtime_capabilities`, `_execute_automation_create`).
- **Stream metadata, history replay & silent-fallback fence (`KAUTO-01E`, `KAUTO-01G`):** `src/ai_karen_engine/core/runtime/chat_runtime.py` (`_CANONICAL_META_KEYS` + `_build_stream_terminal_metadata` persisting `"capability_executor"`, `_normalize_task_purpose_reply`, `slot="automation.confirm"`, `is_llm_fallback_forbidden` gate), `src/ai_karen_engine/core/runtime/runtime_fallback.py`, `src/ai_karen_engine/core/runtime/ag_ui_event_projection.py`, `src/ai_karen_engine/core/runtime/owned_history_projection.py`.
- **Scheduled execution identity propagation (`KAUTO-01F`):** `src/ai_karen_engine/core/runtime/task_execution.py` and `src/ai_karen_engine/services/automation/execution.py` propagate `authenticated_user` and `permissions` into scheduled task execution so `_cron_executor_loop` does not fail with `persona.conversation_scope_denied` (`503`).
- **Consumer UI cards & dashboard refresh:** `src/ui_launchers/Karen-AI-Theme/src/components/chat/KarenAutomationCards.tsx`, `KarenCopilotVerifiedHistory.tsx`, `KarenCopilotHistoryGate.tsx`, `KarenCopilotChat.tsx`, `KarenCopilotConsumerChat.tsx`, `TasksPage.tsx`, `CronJobsPage.tsx`, `src/app/dashboard/page.tsx`, `owned-thread-history.ts`.
- **KIS PR `#1474` & strict local-only search truth:** Integrated `428596c6aeb0c505b9002ef513efc311365a515b` (`fix/kis-general-search-label`) cleanly onto `dev/local-kint-cap07-h3-persona` (`80767ced7d`) and `local/kis-integration`; updated `src/ai_karen_engine/services/tooling/internet_capability_service.py` so strict `KAREN_LOCAL_ONLY_MODE=true` returns `status="unavailable_local_only"`, `can_execute=False`, and `degradation_reason="local_only_mode_external_disabled"` rather than masking local-only denial as `"no_results"`.

### Directly Observed Local Acceptance (Strict Local-Only Docker + PostgreSQL + Chromium)
- **Live `KAUTO-LOCAL-01` Chromium + PostgreSQL acceptance (`kauto_local_01_acceptance.mjs`):** Passed end-to-end under `docker-compose.local-only.yml` (`ai-karen-web` + `ai-karen-api` + `ai-karen-redis` + `supabase_db_karen-local`): Turns 1–2 (`runtime.inspect` reporting `default_native_agent` and `unavailable in strict local-only mode`), Turn 3 (`automation.create` prompt without DB writes), Turn 4 (`Awaiting confirmation` proposal card + `0` pre-confirm DB rows), Turn 5 (`"Proceed"` persisting 1 `automation_tasks` + 1 `automation_cron_jobs` row with receipt card and REST `/api/tasks/` + `/api/automation/cron` parity), `Open Task Management` & `Open Schedules` navigation, duplicate `"Proceed"` prevention, unauthenticated `401` isolation, `ai-karen-api` restart replay with `0` `pageerror` exceptions and zero `409` history errors, live `_cron_executor_loop` execution (`run_count=1`, next run scheduled, zero `conversation_scope_denied`, honest `task_status='Failed'` / `receipt_status='error'` under strict local-only network denial), and full cleanup (`remTasks: 0, remCrons: 0, pageErrors: []`).
- **Live local-only Karen Search check:** Authenticated `POST /api/plugins/execute` (`plugin_name="intelligent-search"`, `query="Whats the history of jamaica"`, `mode="general"`) under `KAREN_LOCAL_ONLY_MODE=true` returned `status="unavailable_local_only"`, `can_execute=False`, `degradation_reason="local_only_mode_external_disabled"`.
- **Unit/integration gates & pre-existing baseline caveats:** Exact-head verification suites for automation authority, KAUTO runtime/history, local-only contract, PR `#1474` KIS backend/Vitest contracts, `compileall`, `ci:forbid-mocks`, `typecheck`, and `next build` pass cleanly; pre-existing unrelated `origin/main` failure in `tests/core/runtime/test_language_adaptation_recovery.py::TestChatRuntimeHistoryContinuation::test_lang_09_prompt_telemetry_records_history_status` (`contracts.ExecutionContext` missing `has_runtime_attachment_scope`) and 4 pre-existing untouched `ruff` findings in `internet_capability_service.py` remain unchanged.
