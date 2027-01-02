# Decision memory

Durable, non-obvious choices so they are not re-litigated. When a new decision replaces an old one, mark the old entry `superseded` and delete it once the replacement is verified.

### Default-password reset goes through the database, not scripts
- Status: active
- Scope: auth, policy
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `scripts/admin/update_admin_password.py:1-10`; [environment.md](environment.md)
- Legacy admin reset scripts are intentionally retired no-ops (`SystemExit` with guidance). Local recovery uses a direct bcrypt hash update in `auth_users`.
- Rejected: reactivating `scripts/admin/update_*.py` — violates the V1 mandate against resurrecting retired interfaces.

### Context layering: stable instructions vs mutable `.md`-only memory
- Status: active
- Scope: context, ci
- Verified: f70e9f8bc · 2026-12-31
- Evidence: [context/README.md](../README.md); `.github/workflows/main-quality-gate.yml:69-71`
- Numbered `01`–`06` files stay terse, stable policy because `AGENTS.md` mandates reading them in order and CI/docs reference them. Agent-maintained knowledge lives in `memory/` (`<= 6` `.md` files) so memory churn never mutates policy.
- Rejected: storing `.py` checkers or `.json` work queues inside `context/` — breaks `.github/workflows/main-quality-gate.yml`'s `context` scope regex (`r"context/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md"`), forcing `full` CI runs on docs-only PRs.

### Negative knowledge and strict epistemic hygiene in memory
- Status: active
- Scope: context, workflow
- Verified: f70e9f8bc · 2026-12-31
- Evidence: [context/README.md](../README.md); [pitfalls.md](pitfalls.md)
- Recurring traps, dead ends, and misleading stubs live in `pitfalls.md` (`Symptom` -> `Root cause` -> `Do instead`), and `index.md` routes agents to task-relevant files instead of bulk-loading all memory. Every entry requires evidence; `Verified` SHAs may never be bumped without re-checking the evidence.
- Rejected: keeping all memory in one growing file or bumping dates during cleanup without inspecting source — earlier `79d590629` entries drifted by 467 commits and carried a false `react-markdown` claim.

### Context rules are enforced by a checker, not by prose
- Status: active
- Scope: context, ci
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `scripts/context/context_lint.py`; `tests/architecture/test_context_protocol.py`; [context/README.md](../README.md)
- Every mechanically checkable rule in the protocol — layout and CI path regex, budgets, entry schema, `Verified` drift against `HEAD`, evidence path and `:line` anchor resolution, index agreement, duplicate titles, secret patterns — is executed by `scripts/context/context_lint.py`, with a pytest contract wrapping it. The script lives in `scripts/context/` so its `.py` never downgrades a context-only PR to `full` CI. Evidence paths above are working-tree additions pending commit; re-verify at the commit that lands them.
- Rejected: keeping the rules as prose plus ad-hoc shell snippets — the same pass that wrote them left `Panels.tsx:132-133` and `package.json:77` unqualified, and neither the prose nor the snippets caught that three files share that basename.

### Owner-local merges substitute recorded local proof for redundant CI reruns
- Status: active
- Scope: ci, policy
- Verified: 2103e0d77 · 2027-01-02
- Evidence: `AGENTS.md` "CI proof scoping" bullet "Owner-local merge exception (owner decision, 2027-01-02)" (working-tree addition pending commit; re-verify at the commit that lands it); `gh api repos/agustealo/AI-Karen/branches/main/protection` shows no required status checks and no approving-review requirement, so the binding merge gate is documented policy, not GitHub enforcement.
- Owner merges from the local environment, with the slice-scoped acceptance receipt (exact commands and PASS/FAIL) recorded in the PR body, are merged via admin override; the receipt is the review of record and redundant CI reruns of already-locally-proven checks are not blocking. Every non-owner contributor keeps all gates, and the beta-release qualification, `PRODUCTION_HOLD` and release/security/acceptance requirements stay untouched.
- Rejected: relaxing branch protection or required checks globally — it would weaken gates for every other contributor; waiving beta-release qualification — release approval must keep consuming a real qualification run at its exact checkout SHA.
