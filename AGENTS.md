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

## Layout
- Backend (Python): `src/ai_karen_engine/`; tests in `tests/`.
- Frontend (Next.js): `src/ui_launchers/Karen-AI-Theme/`; tests in `tests/` there (Vitest). Typecheck: `tsc --noEmit`.
- CI: `.github/workflows/` (Main Quality Gate, Chat System Burn, DEV_FAST, Presentation Contract, Ollama Live E2E).

## Cloud-agent limits
- No local Docker stack, Ollama, PostgreSQL or Redis: only run unit/contract tests (`pytest`, `vitest`, `tsc`). Live/browser proof stays with the local team.
- Frontend: `cd src/ui_launchers/Karen-AI-Theme && npm ci && npx tsc --noEmit && npx vitest run <paths>`.
- Branch naming: `fix/…`, `ux/…`, `feat/…`; one reviewable concern per PR; open PRs against `main`.
