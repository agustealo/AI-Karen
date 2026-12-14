# AGENTS.md — AI-Karen (instructions for ChatGPT / Codex cloud agents)

Full handoff state: `docs/handoff/CHATGPT_AGENT_HANDOFF.md`. Read it first.

## Hard rules
- PRODUCTION_HOLD = true. Never activate production, deploy, or enable unqualified capabilities.
- Never weaken tests, CI gates, privacy/security checks, deadlines or acceptance thresholds.
- Never force-push. Never merge a PR without CI green and an independent review.
- Never commit secrets, tokens, `.env` files, or local overrides (`docker-compose.yml`, `models/llm_registry.json`, `src/ai_karen_engine/config/settings.json` are local-only and must stay out of PRs).
- Reuse the canonical owner of each responsibility; do not add parallel runtimes, parsers or registries.
- Any PR touching `components/chat/copilotkit/`, `chat_runtime.py` or `core/runtime/prompt/` must add a `KCON-NNN` entry to `docs/capabilities/copilotkit-execution-plan.md` (CI ledger guard).
- Do not duplicate PR #1549's fix to `useKarenPersistedDraft.ts` in other PRs.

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

## Layout
- Backend (Python): `src/ai_karen_engine/`; tests in `tests/`.
- Frontend (Next.js): `src/ui_launchers/Karen-AI-Theme/`; tests in `tests/` there (Vitest). Typecheck: `tsc --noEmit`.
- CI: `.github/workflows/` (Main Quality Gate, Chat System Burn, DEV_FAST, Presentation Contract, Ollama Live E2E).

## Cloud-agent limits
- No local Docker stack, Ollama, PostgreSQL or Redis: only run unit/contract tests (`pytest`, `vitest`, `tsc`). Live/browser proof stays with the local team.
- Frontend: `cd src/ui_launchers/Karen-AI-Theme && npm ci && npx tsc --noEmit && npx vitest run <paths>`.
- Branch naming: `fix/…`, `ux/…`, `feat/…`; one reviewable concern per PR; open PRs against `main`.
