# Memory index

Selective entry point after reading `01`–`06`. Load **only** the memory files matching your task domain below. Update `Updated` and `Verified-at` whenever you edit a file; keep `memory/` at **6 files or fewer** (this file included) per the [context protocol](../README.md).

## Core constraints (read even if you read nothing else)

These are the failures that cost the most when forgotten. Each line points to its owner; the pointer is the authority, this list is the reminder.

1. `PRODUCTION_HOLD = true`. Do not deploy, activate production, or enable unqualified capabilities.
2. Never weaken a test, CI gate, threshold or acceptance deadline, never force-push, and never merge without green CI and an independent review at the exact head.
3. Local-only overrides never get committed: `docker-compose.yml`, `config_assets/config.json`, `models/llm_registry.json`, `src/ai_karen_engine/config/settings.json`. Never run `docker compose down -v`.
4. Everything under `context/` stays `.md` with `[A-Za-z0-9_-]` names; any other file forces `full` CI on a docs-only PR.
5. Retired stubs are deliberate: `services/knowledge/index_hub.py` always raises, the `crawl4ai` extension is dormant, `scripts/admin/update_*.py` exit without changing anything. Do not revive them.
6. One canonical owner per responsibility. Reuse or consolidate before adding a parallel runtime, adapter, endpoint or registry.
7. Verify with the slice: focused pytest for the touched module, targeted Vitest plus `tsc --noEmit` for frontend, live PostgreSQL only when persistence/migrations/RLS changed.
8. No evidence, no memory entry. Never bump `Verified` without re-reading the cited evidence at the current `HEAD`.

## Files

| File | Scope | Updated | Verified-at | Read when... |
| --- | --- | --- | --- | --- |
| [environment.md](environment.md) | `docker`, `postgres`, `auth`, `toolchains` | 2026-12-31 | f70e9f8bc | Running local stack commands, DB queries, auth recovery, or Node/pnpm/Hermes tools |
| [decisions.md](decisions.md) | `context`, `auth`, `policy`, `ci` | 2027-01-02 | 2103e0d77 | Designing boundaries, questioning existing structure, changing context layout, or altering CI/merge policy |
| [learnings.md](learnings.md) | `search`, `memory`, `frontend`, `workflow` | 2027-01-02 | 2103e0d77 | Touching Crawl4AI/search, pgvector memory, markdown rendering, or evaluating audits |
| [pitfalls.md](pitfalls.md) | `ci`, `context`, `persona`, `auth`, `search`, `frontend`, `toolchains`, `docker` | 2026-12-31 | f70e9f8bc | Starting work in a known-tricky area or before retrying a surprising failure |
| [sessions.md](sessions.md) | Rolling handoff log (max 20 entries) | 2026-12-31 | f70e9f8bc | Resuming local work or checking non-PR maintenance state |

## Domain routing

| If your task touches... | Load first |
| --- | --- |
| Context files, CI PR scoping, `main-quality-gate.yml` | `pitfalls.md`, `decisions.md` |
| Persona / `KCON-231` / personalization CI | `pitfalls.md`, `06-progress-tracker.md` |
| Intelligent search / Crawl4AI / article persistence | `learnings.md`, `pitfalls.md` |
| Frontend markdown rendering (`Karen-AI-Theme`) | `learnings.md`, `pitfalls.md` |
| Auth, first-run bootstrap, local admin reset | `environment.md`, `decisions.md`, `pitfalls.md` |
| Local Docker, PostgreSQL, Redis, SearXNG | `environment.md`, `pitfalls.md` |
| Node, pnpm, nvm, Hermes Agent CLI | `environment.md`, `pitfalls.md` |

## Health snapshot

- Files in `memory/`: **6 / 6** (`index.md`, `environment.md`, `decisions.md`, `learnings.md`, `pitfalls.md`, `sessions.md`).
- Last reconciliation: `f70e9f8bc` · `2026-12-31` (reconciled drifted lines and false `react-markdown` claim from `79d590629`, 467 commits behind `HEAD`).
- Entries still awaiting live confirmation are explicitly marked `Status: unverified`; do not treat them as confirmed until re-checked.
- Mechanical health: `python3 scripts/context/context_lint.py --report` checks budgets, `Verified` drift, evidence paths and anchors, duplicate titles, index agreement and secret patterns. Contract test: `pytest tests/architecture/test_context_protocol.py`.
- Next full reconciliation trigger: `> 100` commits past `f70e9f8bc` or any failed memory-backed assumption.
