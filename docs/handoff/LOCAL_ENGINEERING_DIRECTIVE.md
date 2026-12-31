# Local engineering directive — dev, testing, PRs, merges

Owner decision 2026-12-23. Applies to every local slice in this repository.
The proposed normative companion is the "Slice-scoped verification and merge
directive" section for `AGENTS.md` (Appendix A, pending owner approval); until
that is approved this document is the effective local directive.

## 1. Development loop

- Work in a candidate worktree from current `origin/main`; the running stack
  worktree stays on merged main. Never develop directly on `main`.
- Backend-only change: edit the candidate, run the targeted tests in the
  `ai-karen-api` image, then restart only `karen-hermes-api` on the stack.
- Frontend-only change: run the touched Vitest files and `tsc --noEmit`; the web
  dev container hot-reloads. Rebuilding the web container is only for
  `package.json`/`package-lock.json` or base-image changes.
- `node_modules` in the stack is a container volume; `npm install` on the host
  does not populate it. Install with
  `docker compose ... run --rm --no-deps --entrypoint sh web -c 'npm ci ...'`
  and write the lock/ABI fingerprint before restarting, otherwise the dev
  compile races the install.
- Preserve local-only files: `docker-compose.yml`, `compose.local-verify.yaml`,
  `config_assets/config.json`, `src/ai_karen_engine/config/settings.json`,
  `models/llm_registry.json`, `docker/searxng/limiter.toml`. Never commit them.
- Never `docker compose down -v`; never delete durable data. No production
  activation; `PRODUCTION_HOLD` stays true.
- Install the push guards once per clone: `sh scripts/git/install-hooks.sh`. It
  sets `core.hooksPath=scripts/git/hooks` and `branch.autoSetupMerge=false`, so a new
  branch does not inherit `main` as its upstream and any local push that would
  update `refs/heads/main` is refused before it reaches the remote. Create
  branches from main with `git switch --no-track -c <name> origin/main`, and
  confirm `git status -sb` reads `...origin/<name>`. GitHub Desktop pushes the
  checked-out branch to its configured upstream, which is how two commits reached
  `main` without a pull request.

## 2. Test selection (the point of this directive)

Run the smallest set that can falsify the slice, then stop.

| Slice touches | Run during iteration | Run at merge |
|---|---|---|
| One backend module + its tests | that pytest file/module and its direct contract test | same; broaden only if shared contracts changed |
| Calendar backend (service/contracts/repo) | `tests/core/calendar` + only the changed route test | plus `tests/integration/test_calendar_recurrence_live.py` only if persistence/recurrence changed |
| Calendar UI | the touched `tests/calendar-*.test.*` files + `tsc --noEmit` | same plus ESLint on changed files |
| Conversational capability | `tests/core/runtime/test_calendar_conversational_capability.py` + routing contract tests | same |
| Docs only | link/markdown sanity, no suites | required CI only |
| Migration/RLS | the live PostgreSQL suite for that table | same; never skip live proof for persistence |
| Model/provider/runtime semantics | the provider integration/live tests that actually exercise it | full affected live proof; model qualification only here |

Do **not** run per iteration: full backend pytest, full frontend Vitest (2,000+
cases), Ollama model qualification, model live E2E, Vercel/preview checks,
provider tests, or browser journeys that do not exercise the changed slice.
A single broader run is justified only when a shared runtime/contract changed or
the blast radius is unknown; state the reason in the PR.

Known systemic reds (exclude only with base-SHA evidence): the Ollama
Settings Live E2E / model-qualification lane. For local slices the owner's
review is the independent review; record that substitution in the PR.

## 3. PR rules

- One reviewable concern per PR; branch prefix `fix/`, `ux/`, `feat/`, `docs/`.
- Draft until implementation and the slice tests pass; then ready.
- Body must contain: scope, changed files, exact test commands and PASS/FAIL,
  excluded checks and why, acceptance receipt link, risk/rollback,
  `PRODUCTION_HOLD` status.
- Never commit secrets or local overrides; never weaken tests or thresholds.
- Do not add a parallel runtime, registry, parser or persistence authority.

## 4. Merge rules

1. Exact head is the reviewed head; no commits after review without re-review.
2. Relevant and required CI checks are green. `ci:merge-gate` must be present at
   the triggering event (adding it later requires a fresh push/empty commit).
3. Independent review is recorded on that head. External Codex review is not
   required when unavailable or irrelevant to a local slice; the owner review
   satisfies this gate and the substitution is named in the PR.
4. Squash merge only. Never force-push, never merge with a stale head, never
   bypass a protection rule.
5. `PRODUCTION_HOLD` unchanged; no deploy, no production activation.

## 5. Current priority snapshot (2026-12-23)

- Calendar: CAL-01 through CAL-05 are merged (`20754d4ee`). CAL-06
  Planner/Jobs integration is next; CAL-07 consumer acceptance, then optional
  ICS/CalDAV.
- Jobs/Automation Studio: PR #1648 (portable JSON templates, head `f8017fd5`)
  is open with green relevant CI and no recorded review. Merge is conditional on
  independent review and current-base compatibility. After it, KAS-02 typed
  data binding is the P0 implementation priority: typed input/output contracts,
  explicit bindings, provenance, bounded payloads and failure behaviour through
  the existing Job execution authority.
- Do not expand the canvas or add specialized nodes before KAS-02 is proven. Do
  not present template redistribution as credential-safe until a content preview
  and sensitive-value qualification exist; current V1 maps local task
  references by name and is not self-contained.
- First real acceptance workflow: the daily Jamaica news briefing (research →
  synthesis with citations → persisted report), run manually before scheduling
  or delivery are qualified.

## Appendix A — Proposed AGENTS.md addition (pending owner approval)

```markdown
## Slice-scoped verification and merge directive (owner decision, 2026-12-23)

Verification time and CI cost must match the changed slice. Green CI is not
consumer readiness, and rerunning unrelated suites does not make a slice safer.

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
  exact head, squash merge, no force push, `PRODUCTION_HOLD` unchanged.
- Local development uses the local stack only; never `docker compose down -v`;
  never commit local overrides or secrets. Backend-only changes restart the API
  container; full rebuild only for dependency or image changes.
- PR bodies include slice/scope, files, exact test commands and PASS/FAIL,
  excluded checks with reasons, acceptance receipt, risk/rollback.
- Automation Studio order: portable template V1 stays task-reference mapping.
  KAS-02 typed data binding is the next priority; do not expand the canvas or
  add specialized nodes before binding is proven. PR #1648 needs independent
  review before merge; redistribution needs a content preview and sensitive-value
  qualification before it is presented as credential-safe.
```
