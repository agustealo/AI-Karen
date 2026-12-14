# ChatGPT Agent Handoff — AI-Karen (2026-12-14)

Repo: https://github.com/agustealo/AI-Karen · base: `main@456e869de7d3` · **PRODUCTION_HOLD = true**

Rules for the agent are in `/AGENTS.md`. This file is the work queue and evidence ledger.

## Open PR queue (priority order)

| PR | Branch | Purpose | State at handoff |
|----|--------|---------|------------------|
| #1549 | `fix/klocal-02-main-quality-recovery` | Fixes inherited TS2454 in `useKarenPersistedDraft.ts` + first-run privacy test | 9/9 CI green, **0 reviews**. Merge FIRST once independently reviewed; unblocks every frontend PR. |
| #1555 | `ux/kux-03-composer-mobile-and-accessibility` | Mobile composer overlap, `Automatic` truncation, Activity overflow, nested `<main>`, Card Studio double 404 | Test fixes pushed (`ae8e3e103fba`); fresh CI pending. `frontend-fast` will keep failing on the inherited TS2454 until #1549 merges — rebase/merge main after #1549. |
| #1551 | `fix/klocal-03-tenant-settings-pg` | Tenant settings in PostgreSQL, fail-closed | CI mostly green; Codex review comments to triage |
| #1552 | `fix/klocal-03-d9-cold-recall` | Cold-pool warm-up + degraded recall disclosure | Codex review comments to triage |
| #1553 | `perf/klocal-03-adaptive-prompt-cache` | KV-cache-stable prompt ordering (TTFT 49.7s→3.2s locally) | Codex review comments to triage |
| #1554 | `feat/klocal-03-capability-qualification` | Fail-closed per-capability model qualification | `first-boot-acceptance`/`main-quality-gate` failed (inherited main failures — verify) |
| #1524 | `kknow/calibration-extraction-prompt-contract` | Document intelligence calibration | Mergeable; fails only inherited #1549 issues + `profile-memory-postgres` backup-restore (`relation "profile_fact" does not exist`) |
| #1550 | `ux/kux-composer-02a-compact-accessories` | **Draft, superseded by #1555** — close after #1555 merges | — |

## Suggested first tasks for the agent
1. For #1551–#1554: read each Codex review comment, apply valid fixes as new commits (no force-push), reply on the thread.
2. Diagnose #1554 `first-boot-acceptance` + `main-quality-gate` failures: confirm whether inherited from main or new.
3. #1524: root-cause `profile_fact` missing relation in the backup-restore job (migration ordering?).
4. After #1549 merges: merge `main` into #1555/#1550-successors and confirm `frontend-fast` is green.
5. Known pre-existing main test failures (do not mask): `test_proactive_continuity_authority.py:66` (phrase split across lines in `prompt_assembler.py`), `test_persona_prompt_authority.py` (3 string checks).

## Known facts / limits
- `main` is **not branch-protected** (API 404). Treat "CI green + independent review before merge" as policy; consider enabling protection.
- Vercel preview builds hit quota; ignore Vercel status, do not treat it as a code failure.
- Local-only, never to be committed: `docker-compose.yml`, `models/llm_registry.json`, `src/ai_karen_engine/config/settings.json`.
- `qwen2.5-coder:1.5b` is UNQUALIFIED for `semantic_assessment` (5/12 = 41.7%); Card Studio CRUD stays default-off.
- Live proof (Docker, PostgreSQL, Redis, Ollama, authenticated browser at the 5 viewports 320/390/768/1024/1440) remains with the local team; the cloud agent cannot do it.

## Local team will return
Browser certification of #1555 on an integrated build (`verify/klocal-03-integrated` = #1549 + #1551–#1555), screenshots and a receipt posted as PR comments.
