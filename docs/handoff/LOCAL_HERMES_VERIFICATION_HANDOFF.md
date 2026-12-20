# Local acceptance handoff — KHERMES-01

**Disposition: READY FOR NON-PRODUCTION LOCAL ACCEPTANCE, NOT RELEASED.**
**PRODUCTION_HOLD=true.** This verification branch is not main, a release, or a deployment.

## Source and evidence

- Main reconciled at `40cfe79d8d2af8e6df5990738652ec7cea9ed430` (task/job audit #1617 merged; documentation only).
- Hermes implementation pinned to reviewed head `5e31a38677aeb272eb668b90ddcc5314552c1934` (PR #1614).
- #1614: 13/14 workflow runs green, exact-head independent review no findings.
  The red Ollama run is an independently reproduced pre-Hermes semantic
  calibration failure, not a passed job. Ordinary real Ollama settings,
  inference and cancellation passed. The same 12 cases on pre-Hermes main
  and #1616 had 6/12 raw and 9/12 effective matches.
- #1616 (CI scope policy) is excluded from this runtime verification branch.
  Its independent review and real integration gate passed; full model
  qualification failed. No calibration threshold or merge gate is waived.
- Combined branch revision is the checkout SHA (`git rev-parse HEAD`).
  No combined-head CI or actual Hermes model/browser acceptance is claimed.
- #1618 Jobs implementation is **excluded** pending explicit legacy job
  migration. Existing inline job steps lack task_id and the old UI used
  "Configured Agent"; the lost selection cannot be reconstructed from a name.
  Do not upgrade an existing job database to that PR until the owner-scoped
  cutover and recovery evidence are complete.

## Local preparation

On the operator's machine, fetch this branch and create an isolated worktree
or update the existing verification worktree without overwriting local edits.
Record the checkout SHA. Use the project's documented local setup in README.md
and the existing operator-controlled Docker Compose / local config.
Inspect the resolved configuration and verify the database, volumes, ports,
and endpoint belong only to a disposable or authorized development stack.
Never point this candidate at production. Never delete existing data or use
`docker compose down -v` as a troubleshooting step. Do not commit local
settings, credentials, models, manifests or .env overrides.

Run focused source tests in the project's configured Python environment
from repo root (or in the appropriate existing test container with the
candidate mounted):

```bash
git rev-parse HEAD
PYTHONPATH=src python -m unittest discover -s tests/core/model_runtime \
  -p 'test_hermes_proxy_provider.py' -q
PYTHONPATH=src python -m pytest -q \
  tests/api_routes/test_model_settings_ollama_discovery.py \
  tests/api_routes/test_runtime_provider_catalog_ollama.py \
  tests/core/model_runtime/test_provider_execution.py \
  tests/core/model_runtime/test_provider_registry_endpoints.py
```

Use the existing authenticated first-run/login journey. Rebuild/restart only
the approved local API and UI using the checked-out source; confirm the
actual deployed revision rather than assuming installing the code was enough.
Existing fixture/protocol tests do not prove subscription inference.

## Hermes runtime acceptance

Follow [HERMES_PROXY_ACCEPTANCE.md](../development/HERMES_PROXY_ACCEPTANCE.md)
for the full setup and security boundary. Confirm your installed Hermes
version supports authenticated subscription proxy; use the provider's actual
subscription terms and documented token lifecycle. The proxy endpoint must
be privately reachable from the API process/container. Do not expose it
on the LAN or Internet. Use the dedicated Hermes proxy token, never an OAuth
refresh/access token. The provider and chat publication remain disabled by
default. The local hop is classified external/cloud; only explicitly
authorized external requests may execute.

| ID | Local proof | Required observed result |
|---|---|---|
| H01 | Proxy status, valid authenticated models | Actual live inventory; missing and wrong proxy token rejected; no credential printed |
| H02 | Admin Settings enable/save/reload | Selected shared endpoint/credential resolves through canonical owner; unprivileged tenant cannot mutate settings |
| H03 | Chat catalog and model picker | Only discovered model IDs published; explicit Hermes choice; direct Nous unchanged |
| H04 | Signed-in ordinary chat | First prompt returns genuine inference, actual hermes_proxy/model/engine provenance and durable reload |
| H05 | Streaming/nonstream API | Honest terminal and persistence for both transports; no duplicate submissions |
| H06 | Cancellation or stream loss | Cancellation/failed terminal is truthful, no automatic repeat after partial output |
| H07 | Denial controls | Missing/wrong/revoked token, local-only policy, personal credential attempt, disabled provider, invalid endpoint/redirect or unrelated tenant denied before inference |
| H08 | Upstream failure/model mismatch | No false success or fabricated model identity; no unrequested fallback |
| H09 | Rotation/recovery | Old credential rejected; new authenticated catalog refresh and explicit inference works |
| H10 | Proxy stopped and restarted | Unavailable/degraded status truthfully surfaced; no silent provider substitution |
| H11 | Persistence, account isolation | Signed-in conversation reload retains actual provenance; other account cannot access history/settings |
| H12 | Regression | Existing local provider and direct Nous configuration remain distinct and recover normally |

Use harmless synthetic prompts only. For each result record checkout/deployed
SHA, local test account alias, provider and model ID, sanitized correlation ID,
observed terminal, readback result, denial category and elapsed time. Return
PASS/FAIL/NOT_RUN with redacted logs/screenshots and actual commands; omit
tokens, prompts, emails, private account details and secret-bearing headers.
Do not infer tool/schema/semantic qualification from ordinary chat success.
Unsupported capabilities remain off. Do not activate production.

## Separate task/job acceptance (do not mix into Hermes)

Read [TASK_JOB_WIRING_HANDOFF.md](TASK_JOB_WIRING_HANDOFF.md) on main.
#1618's exact-head source CI is green, but independent review found a P1:
persisted inline steps and legacy file imports would remain without task_id.
The previous UI discarded selected task IDs. The local team must not guess a
task or agent from display text or materialize "Configured Agent" as a valid
agent. Repair through existing migration/automation repository authority:

1. Back up a disposable DB and retain legacy source JSON before migration.
2. Convert resolvable inline steps to deterministic owner-scoped Task Definitions
   and ordered references atomically; preserve original job IDs, status, schedule,
   results, and interruption evidence. Never silently restart active/abandoned jobs.
3. For unresolved placeholder/missing agents, preserve the original definition
   and require explicit owner task mapping; expose actionable blocked status.
   Never silently skip, execute, delete, or infer a mapping.
4. Make file import and persisted-row cutover idempotent, owner/tenant fenced,
   and verify references before deleting legacy file data. Test rerun, rollback,
   foreign owner, collision, active claim and malformed data on real local DB.
5. Then run UI/chat task and job acceptance separately against the repaired
   #1618 revision, including two-step execution, receipts, cross-account denial,
   interruption recovery and accurate unsupported chat-sequence behavior.

No job migration is executed by this handoff. This branch supports local
Hermes verification now; it does not certify Jobs or production readiness.
