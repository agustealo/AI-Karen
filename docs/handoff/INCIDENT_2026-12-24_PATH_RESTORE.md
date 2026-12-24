# Incident record — repository path deleted and restored (2026-12-24)

## What happened

A cleanup command used a case-variant of the repository path (`…/AI-karen`
instead of `…/AI-Karen`) with `rm -rf`. macOS APFS is case-insensitive, so the
variant resolved to the real checkout. The deletion removed the AI-Karen working
tree and its `.git`, stopping only when it reached the Docker-created,
root-owned mount directories (`config/`, `models/`, `cache/`, `logs/`,
`backups/`).

## Impact

- The main checkout (working tree, `.git`, `.venv`, local untracked files) was
  lost. The local `git stash` entries and one uncommitted local modification
  (`src/ai_karen_engine/echocore/enhanced_echo_vault.py`: a Fernet
  key-derivation change) were **not recoverable** — neither is on GitHub.
- The standard stack (`ai-karen-api`, `ai-karen-web`) mounts this checkout:
  `ai-karen-web` dropped offline immediately (its dev server lost its files);
  `ai-karen-api` kept serving from already-open file handles until restarted.
- The candidate verification stack (`karen-hermes-*`) was already stopped and
  could not restart because the standard stack owns ports 8000/8080. Its
  worktree (`AI-Karen-hermes-test`) remained fully intact and was used as the
  recovery source for local overrides.

## Recovery performed

1. Shallow clone of `origin/main` (`3c84cd92e` at the time) into a temporary
   directory; `rsync` merged tracked files into the repository path while
   preserving Docker's root-owned runtime directories.
2. Local overrides restored byte-for-byte from the intact candidate worktree:
   `.env`, `.env.local`, `docker-compose.yml`, `compose.local-verify.yaml`,
   `local-verify/`, `config_assets/config.json`,
   `src/ai_karen_engine/config/settings.json`.
3. `git remote` re-added; repository reset to the current `origin/main`
   (`f62f01f`, after KIS-UX-11 #1679) with local overrides re-applied.
4. `ai-karen-api` and `ai-karen-web` restarted. First API boot failed while
   tracked files were mid-restore (`ModuleNotFoundError:
   ai_karen_engine.api_routes.models`); after the full checkout completed, the
   restart succeeded.

## Verification

- `git log --oneline -1` → `f62f01f`; `git status` shows only the two expected
  local-only overrides plus untracked `compose.local-verify.yaml`,
  `local-verify/`.
- `GET /health/live` → 200; web `/login` → 200.
- PostgreSQL unchanged and reachable; spot check `automation_cron_jobs` = 7
  rows (matches the pre-incident reconciled schedule set).
- All merged work and open PR branches are unaffected (GitHub is authoritative).

## Lost, explicitly

- Local `git stash` entries from the old `.git` (one known stash from a KOG
  feature branch).
- The uncommitted `enhanced_echo_vault.py` local edit (Fernet cipher
  constructor). If that change is still wanted, it must be re-authored and
  PR'd properly.
- The old local-only `main` commits that were never pushed. The PR branch
  `fix/kux-01-02-05-workspace-and-titles` and all merged commits remain on
  GitHub; a later local follow-up commit that had not been pushed is gone.

## Prevention rules applied from here

- Never delete a path typed by hand: resolve it first (`git rev-parse
  --show-toplevel`) and verify with `pwd -P`/`ls -d` before destructive
  commands.
- Prefer `git clean -nd`/`git restore` over `rm -rf` for repository state.
- `rm -rf` on macOS treats case-variants of existing paths as the same path;
  paths must be constructed from variables that were already verified.

`PRODUCTION_HOLD` unchanged throughout; no deployment occurred.
