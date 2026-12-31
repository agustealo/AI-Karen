# Pitfalls and dead ends

Negative knowledge: surprising traps, misleading files, retired stubs, and CI constraints that waste turns if forgotten. Prefer `Symptom` -> `Root cause` -> `Do instead`. When a pitfall becomes enforced by a contract test or CI check, shrink it to a pointer or delete it.

### Non-`.md` files inside `context/` silently break fast CI scoping
- Status: active
- Scope: ci, context
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `.github/workflows/main-quality-gate.yml:69-75`
- Symptom: A context-only PR triggers `full` backend/frontend CI instead of `context` scope.
- Root cause: `change-scope` requires every changed file to be non-empty, pass `git diff --check`, and match `context/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md` (with `ci:merge-gate` label present at the triggering event).
- Do instead: Keep everything under `context/` as `.md` files with `[A-Za-z0-9_-]` names and no trailing whitespace. Put any runnable scripts outside `context/`.

### Combining `test_persona_save_fail_closed.py` breaks the KCON-770 CI guard
- Status: active
- Scope: ci, persona
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `tests/architecture/test_main_quality_presentation_contract.py:80`; `docs/capabilities/copilotkit-execution-plan.md:2380`
- Symptom: `Main Quality Gate` fails before executing persona unit tests after editing the personalization pytest step.
- Root cause: `test_main_quality_presentation_contract.py:80` asserts the exact literal string `pytest tests/services/test_persona_save_fail_closed.py -q`.
- Do instead: Keep that literal invocation intact and run additional directly affected test files in a separate `pytest` invocation inside the same step.

### Treating `scripts/admin/update_*.py` as broken reset utilities
- Status: active
- Scope: auth
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `scripts/admin/update_admin_password.py:1-10`; [decisions.md](decisions.md)
- Symptom: Admin password utility scripts exit with an error and change nothing.
- Root cause: `update_admin_password.py`, `create_admin.py`, and `update_first_admin_user.py` are intentionally retired no-ops.
- Do instead: Use `/setup` (`POST /api/auth/first-run/setup`) for fresh installs, or update `auth_users` with a bcrypt hash generated inside `ai-karen-api` for existing local accounts.

### Wiring new search/crawl features to `IndexHub` or the dormant Crawl4AI extension
- Status: active
- Scope: search
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ai_karen_engine/services/knowledge/index_hub.py:74,79`; `src/ai_karen_engine/extensions/system_extensions/crawl4ai/extension.py:231`
- Symptom: Calls fail with `KnowledgeBackendUnavailableError`, or edits to the extension have no effect.
- Root cause: `IndexHub` is retired and always raises; `extensions/system_extensions/crawl4ai/extension.py` has `enabled_by_default=False` and duplicates the crawler.
- Do instead: Route web acquisition through `src/ai_karen_engine/integrations/web/crawl4ai_integration.py` and `services/tooling/internet_capability_service.py`.

### Assuming `Karen-AI-Theme` sanitizes markdown by default
- Status: active
- Scope: frontend
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ui_launchers/Karen-AI-Theme/src/lib/chat-renderer.tsx:3-5`; `src/ui_launchers/Karen-AI-Theme/package.json:77`
- Symptom: Treating `chat-renderer.tsx` as sanitized because `rehype-sanitize` appears in `src/ui_launchers/Karen-AI-Theme/package.json` (or thinking `react-markdown` has zero imports).
- Root cause: `chat-renderer.tsx` imports `ReactMarkdown`, `remarkGfm`, and `rehypeRaw`; `rehype-sanitize` is installed but has zero first-party imports.
- Do instead: Inspect imports explicitly before trusting sanitization or introducing markdown rendering for untrusted web/search content.

### Trusting stale `Verified` SHAs or `06-progress-tracker.md` snapshots blindly
- Status: active
- Scope: context, workflow
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `git rev-list --count 79d590629..HEAD` (467 commits at `f70e9f8bc`); [context/06-progress-tracker.md](../06-progress-tracker.md)
- Symptom: Re-implementing merged work (e.g., `KCON-231A`/`KCON-231B`) or relying on drifted line numbers and false claims.
- Root cause: Memory entries and progress snapshots lag behind `main` fast.
- Do instead: Run `git rev-list --count <sha>..HEAD` and check `git log` / domain ledger before planning edits.

### Committing local-only overrides or deleting Docker volumes
- Status: active
- Scope: docker, workflow
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `AGENTS.md`; `docs/handoff/LOCAL_ENGINEERING_DIRECTIVE.md`
- Symptom: Dirty working tree shows `docker-compose.yml`, `config_assets/config.json`, `models/llm_registry.json`, or `src/ai_karen_engine/config/settings.json`.
- Root cause: Local runtime overrides live on tracked paths; `docker compose down -v` destroys durable data.
- Do instead: Never stage/commit local-only overrides, never force-add ignored `context/current-issues.md` or `context/screenshots/`, and never run `docker compose down -v`.

### Branches created from `origin/main` inherit `main` as their upstream
- Status: active
- Scope: workflow, context, toolchains
- Verified: c574ec84 · 2026-12-31
- Evidence: `AGENTS.md:112`; `git reflog show origin/main` (two `refs/remotes/origin/main ... update by push` entries)
- Symptom: `git switch -c <name> origin/main` prints "set up to track 'origin/main'". A later push of that branch — including GitHub Desktop's Push button, which pushes the checked-out branch to its configured upstream — writes the branch's commits straight into `main` with no PR, no CI and no review.
- Root cause: `branch.autoSetupMerge` makes the start point's remote branch the upstream, and this repository has no branch protection on `main`, so the push is accepted.
- Do instead: branch with `git switch --no-track -c <name> origin/main`, push with `git push -u origin <name>` so the upstream is set before any GUI push, and confirm `git status -sb` reads `...origin/<name>` rather than `...origin/main`.
- Guard: `scripts/git/install-hooks.sh` sets `core.hooksPath=scripts/git/hooks` and `branch.autoSetupMerge=false`; `scripts/git/hooks/pre-push` then refuses any push whose branch tracks `main` or whose refspec targets `refs/heads/main`. It lives under `scripts/` because `tests/architecture/test_repository_root_contract.py` admits only owned root entries, and it ignores an empty ref list on purpose: for HTTPS remotes this git build (2.47.3) passes no stdin, so a stdin-only guard would never fire. Covered by `tests/architecture/test_git_push_guard.py`.
