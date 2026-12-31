# Session log

Rolling record of agent sessions: **what changed**, **what was verified**, **what is blocked**, and **exact next action**. Keep the last 20 entries; promote durable facts into `environment.md`, `decisions.md`, `learnings.md`, or `pitfalls.md` before deleting the oldest entry. Task narration belongs in the PR/issue ledger.

## 2026-12-31 · two commits landed on main without a PR (`c574ec84`)

- **What happened:** `feat/context-protocol-enforcement` and `fix/redis-overcommit-fixer` were both created with `git switch -c <name> origin/main`, which set `origin/main` as their upstream. GitHub Desktop's Push then pushed each checked-out branch into `main`: `c5fa4113f` (context protocol) and `c574ec84` (the merge of both). No PR, no CI and no review — `main` carries no branch protection and Main Quality Gate triggers on `pull_request` only.
- **State:** `main` at `c574ec84` contains documentation, one stdlib checker, its contract test and the Redis host-tuning script — nothing else. Verified at that exact commit in a detached checkout: `context-lint` PASS and 7 contract tests passed. Local overrides (`docker-compose.yml`, `config_assets/config.json`) and the legacy `Context/` deletions remain uncommitted.
- **Next:** decide keep-vs-revert with the owner (reverting is also a direct push; force-rewinding `main` is forbidden). Branch with `--no-track` and set the upstream before any GUI push — see the new entry in [pitfalls.md](pitfalls.md).

## 2026-12-31 · mechanical context enforcement (`f70e9f8bc`, uncommitted)

- **Changed:** Added `scripts/context/context_lint.py` (stdlib checker: layout + CI path regex, word/file/line/entry budgets, entry schema, `Verified` drift against `HEAD`, evidence path and `:line` anchor resolution, index agreement, duplicate titles, secret literals) and `tests/architecture/test_context_protocol.py`; rewrote the protocol's verification section around it; added an 8-line core-constraint digest to `memory/index.md`; wired the "run the linter before done" rule into `04-ai-workflow-rules.md`.
- **Corrected:** `learnings.md` cited `Panels.tsx:132-133` and `package.json:77` without package paths; three tracked files share `Panels.tsx`. Both now resolve to `src/ai_karen_engine/extensions/plugins/intelligent-search/ui/components/Panels.tsx` and `src/ui_launchers/Karen-AI-Theme/package.json`.
- **Verified:** `python3 scripts/context/context_lint.py` PASS at `f70e9f8bc`; anchors re-read live (`Panels.tsx:132-133`, `ResultsWorkspace.tsx:328`, `chat-renderer.tsx:3-5`, theme `package.json:74,77`); the checker was also exercised against a scratch repo to confirm it fails on a broken entry, not just passes on a good one.
- **Blocked:** A CI step for the contract test is not wired: `.github/workflows/main-quality-gate.yml` layout is asserted by four contract tests and that slice was not opened, so the test runs by name only.
- **Next:** Add a `context-lint` CI step with the layout contract tests updated in the same PR; commit the untracked `context/README.md`, `context/memory/`, `scripts/context/` and the new test together with the `AGENTS.md` protocol paragraph.


## 2026-12-31 · context protocol upgrade & memory reconciliation (`f70e9f8bc`)

- **Changed:** Upgraded `context/README.md` (5-phase loop, trust hierarchy, domain routing, write triggers, compaction/graduation rules, read-only self-audit commands, CI `.md` regex constraint); added `context/memory/pitfalls.md` (6/6 `memory/` cap); added domain routing + health snapshot to `memory/index.md`; updated `04-ai-workflow-rules.md` and reconciled stale `KCON-231` status in `06-progress-tracker.md`.
- **Corrected:** Fixed 3 drifted/false claims in `learnings.md` from `79d590629` (467 commits behind `HEAD`): `[:10]` moved `1642` -> `1795` in `internet_capability_service.py`; answer renders at `:328` (`Panels.tsx:132-133` for summary); `chat-renderer.tsx:3-5` actively imports `react-markdown` + `remark-gfm` + `rehype-raw` (`rehype-sanitize` has zero first-party imports).
- **Corrected (second pass):** Independent spot-check of every citation: the earlier note that `ResultsWorkspace.tsx:157` is the empty state was itself false — `:157` is `case 'results':` at `f70e9f8bc`; remaining plain-text blocks sit at `:218`/`:257`. All other `learnings.md` citations re-confirmed live (`crawl4ai_integration.py:779-784,818-855,986,993,998`; `internet_capability_service.py:1795,1803`; `postgres_memory_repository.py:276,279,392`; `extension.py:231,257`; `index_hub.py:61,74,79`; `auth_service.py:129,1613,2169`; `Panels.tsx:132-133`; `package.json:74,77`). Re-verified both `unverified` `environment.md` entries (container `POSTGRES_*` env re-run; `./activate` + pnpm 12.15.0 pin) and flipped them to `active`.
- **Verified:** Live `docker ps`, `auth_service.py`, `scripts/admin/`, `node v26.15.1` / `pnpm 12.31.0`, `postgres_memory_repository.py` `<=>` queries, `test_main_quality_presentation_contract.py:80`, and `git diff --check -- context/`.
- **Next:** No open verification debt in `memory/`. Keep `context/` `.md`-only for fast CI scoping.

## 2026-12-30 · local stack maintenance

- Reset `admin@karen.ai` credential in `auth_users` to the historical default via direct bcrypt hash update (verified `checkpw` True/False). Corrected the operator's premise: current docs define no default password; only the docker infra placeholders in `docker/database/README.md` do.
- Updated Hermes Agent CLI v0.11.0 -> v1.1.2+3158; installed node 26.15.1 tarball + pnpm 12 under `~/.local`; recorded toolchain layout in `environment.md`.
