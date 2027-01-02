# AGENTS.md — AI-Karen (instructions for AI agents)

Full handoff state: `docs/handoff/CHATGPT_AGENT_HANDOFF.md`. Read it first.

## Hard rules
- PRODUCTION_HOLD = true. Never activate production, deploy, or enable unqualified capabilities.
- Never weaken tests, CI gates, privacy/security checks, deadlines or acceptance thresholds.
- Never force-push. Never merge a PR without CI green and an independent review.
- Never commit secrets, tokens, `.env` files, or local overrides (`docker-compose.yml`, `models/llm_registry.json`, `src/ai_karen_engine/config/settings.json` are local-only and must stay out of PRs).
- Reuse the canonical owner of each responsibility; do not add parallel runtimes, parsers or registries.
- Any PR touching `components/chat/copilotkit/`, `chat_runtime.py` or `core/runtime/prompt/` must add a `KCON-NNN` entry to `docs/capabilities/copilotkit-execution-plan.md` (CI ledger guard).
- Do not duplicate PR #1549's fix to `useKarenPersistedDraft.ts` in other PRs.

## Slice-scoped verification and merge directive (owner approved 2026-12-23)

Verification time and CI cost must match the changed slice. Green CI is not
consumer readiness, and rerunning unrelated suites does not make a slice safer.
Companion: `docs/handoff/LOCAL_ENGINEERING_DIRECTIVE.md`.

- Every PR names its slice and lists the exact relevant checks in its body. Run
  only those during iteration: touched backend modules and their direct contract
  tests; touched Vitest files plus `tsc --noEmit` when TypeScript changed; live
  PostgreSQL proof only when persistence, migrations, RLS or storage changed.
- Do not run the full backend or frontend suite per iteration. One broader run
  before merge is allowed only when shared runtime/contracts changed or the
  blast radius is genuinely unclear.
- Do not run Ollama model qualification, model live E2E, provider live tests,
  Vercel/preview waits or external review services unless the slice touches
  model/provider/runtime semantics or deployment. For local slices the owner's
  review is the independent review; record that substitution in the PR.
- A named systemic red may be excluded only with evidence it reproduces on the
  base SHA.
- Merge requirements stay: exact-head green on relevant and required checks,
  `ci:merge-gate` present at the triggering event, independent review on the
  exact head, squash merge, no force push, `PRODUCTION_HOLD` unchanged —
  except owner-local merges, which follow the owner decision of 2027-01-02
  recorded in the CI proof scoping section below.
  exact head, squash merge, no force push, `PRODUCTION_HOLD` unchanged.
- Owner-local validation (owner decision 2027-01-02): for the explicitly
  allowlisted ordinary slices, an authenticated owner attestation of successful
  focused local tests on the exact clean PR head, base and integration tree can
  satisfy Main Quality Gate's aggregate proof without rerunning its four broad
  suites. Use `scripts/ci/owner_local_proof.py record`. This is owner-attested
  evidence, not hosted suite success. Non-owner, missing/stale evidence, mixed
  or unknown scope uses ordinary CI. Dedicated proof gates, first boot, PR
  review, post-merge checks and release qualification remain unchanged.
- Local development uses the local stack only; never `docker compose down -v`;
  never commit local overrides or secrets. Backend-only changes restart the API
  container; full rebuild only for dependency or image changes.
- PR bodies include slice/scope, files, exact test commands and PASS/FAIL,
  excluded checks with reasons, acceptance receipt, risk/rollback.
- Automation Studio order: portable template V1 stays task-reference mapping.
  KAS-02 typed data binding is the next priority; do not expand the canvas or
  add specialized nodes before binding is proven. PR #1648 merged on 2026-12-23. For subsequent changes, redistribution needs a content preview and sensitive-value
  qualification before it is presented as credential-safe.

## First-release V1 engineering mandate (owner decision, 2026-12-14)

Karen has not released a supported public V1. Internal prototypes are not a
backward-compatibility contract. Build the clean first release, not a compatibility
layer for earlier development iterations.

- One canonical authority, contract and runtime path per responsibility. Use the
  existing approved architecture; consolidate before extending.
- No new legacy adapters, retired-interface shells, duplicate endpoints, aliases
  or alternate execution paths merely to preserve obsolete internal interfaces.
  Replace real callers with the canonical implementation and remove obsolete
  source, imports, config, UI controls, tests and docs once references are verified.
- Pre-release schema/route changes are allowed. Update the actual client, tests,
  OpenAPI, generated contracts and docs together. Freeze stable public contracts
  only after the first-release acceptance baseline is established. Do not preserve
  placeholder behavior or broken contracts as a compatibility obligation.
- Deliver complete working vertical slices: authorized ingress, canonical runtime,
  real persistence, truthful errors, security, observable outcomes and executable
  consumer proof. No simulated success, inert controls, hidden bypasses or
  experimental features presented as operational. Unsupported features stay out
  of the release surface until qualified.
- Use source-reference and lifecycle evidence before removing code. A reference
  census is not runtime proof. Migrate actual consumers, not hypothetical ones.
  Update tests that assert obsolete architecture into positive canonical-ownership
  and absence-of-duplicate guards; never lower safety or acceptance coverage.
- Source retirement is distinct from persistent-data destruction. Protect durable
  user data, migration history, recovery, authentication, tenant isolation and
  audit records; use authorized reversible migration/backup plans when necessary.
  Preserve interoperability and third-party protocol contracts where required.
- V1 must be independently installable, local-first, and fully functional for its
  declared supported capabilities. Optional providers degrade explicitly; no
  required dependency is hidden behind a development environment or remote-only
  workflow. Keep PRODUCTION_HOLD and exact-head CI/review/live-proof gates.

## CI proof scoping (owner-approved qualification separation)

- Provider and shared-runtime integration PRs retain the full existing live
  Settings, authenticated inference, cancellation/recovery, revision and
  ordinary CI checks. No model-specific semantic grade is inferred from
  integration success.
- Direct semantic/strategy and qualification-owner PRs also require green
  `Ollama Model Qualification`. Every affected main push runs the original
  complete real-model qualification (dual, durable and verified-durable
  proofs, unchanged budgets and thresholds). Every beta release runs that
  same qualification on its exact checkout SHA, even for unrelated changes.
- The beta release approval job depends on its own successful qualification;
  a prior SHA, skipped/failed test, diagnostic or integration-only result
  cannot substitute. All triggered PR checks plus independent review must
  pass. A failed qualification keeps the model/release unqualified; production
  hold and all other release/security/acceptance requirements remain intact.
- `Ollama Settings Live E2E` owns the reusable real-model harness. Its
  explicit diagnostic opt-ins still require the baseline proof. Do not change
  proof scope or required checks merely to make an individual PR green.
- CI-policy-only PRs must prove the real integration path and workflow
  contracts; model qualification is explicitly not applicable to those PRs.
  The scope decision is bound to the exact PR checkout and fails closed on
  unknown, ambiguous, or mixed semantic changes. The workflow-layout assertion
  belongs in the CI-contract suite, not the semantic test module. The sole
  migration allowance is an exact deletion of that retired assertion with all
  other semantic test content byte-identical. No main-push, explicit run, or
  beta-release qualification is waived, and not-applicable is not a model pass.
- Owner-local merge exception (owner decision, 2027-01-02): when the owner
  merges from the local environment and the PR body records the local
  acceptance receipt (exact commands and PASS/FAIL results), redundant CI
  reruns of the same already-locally-proven checks are not blocking; the
  owner merges via admin override and the recorded receipt is the review of
  record. This exception applies only to owner merges. Every other
  contributor keeps all gates unchanged, and the beta-release qualification,
  `PRODUCTION_HOLD`, and all release, security, and acceptance requirements
  remain intact.

## Layout
- Backend (Python): `src/ai_karen_engine/`; tests in `tests/`.
- Frontend (Next.js): `src/ui_launchers/Karen-AI-Theme/`; tests in `tests/` there (Vitest). Typecheck: `tsc --noEmit`.
- CI: `.github/workflows/` (Main Quality Gate, Chat System Burn, DEV_FAST, Presentation Contract, Ollama Live E2E).

## Cloud-agent limits
- No local Docker stack, Ollama, PostgreSQL or Redis: only run unit/contract tests (`pytest`, `vitest`, `tsc`). Live/browser proof stays with the local team.
- Frontend: `cd src/ui_launchers/Karen-AI-Theme && npm ci && npx tsc --noEmit && npx vitest run <paths>`.
- Branch naming: `fix/…`, `ux/…`, `feat/…`; one reviewable concern per PR; open PRs against `main`.

## Context protocol

Owner: `context/README.md`. After the mandatory handoff read, read `context/01` through `06` in order, then `context/memory/index.md` and only the memory files its routing table names for your task. Treat dated queue entries and priority statements as snapshots. Reconcile them with live work before acting.

Before relying on a memory entry, check its `Status` and `Verified` SHA against `HEAD` and re-read its evidence when it is stale or contradicted by source. While working, write what a future agent cannot cheaply infer: a verified invariant with `path:line`, a dead end with its reason, a non-obvious decision with the alternative you rejected, a correction to an entry you disproved. No evidence, no entry, and never bump a `Verified` SHA you did not re-check this session.

Before reporting done, run `python3 scripts/context/context_lint.py` and fix every error; `pytest tests/architecture/test_context_protocol.py` is the CI-shaped equivalent. Keep `context/` `.md`-only. All standing policy, proof requirements and release restrictions above remain binding.
