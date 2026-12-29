# KAS-EXT-02B — PR #1702 local acceptance

## Scope and gate

Remediation of the candidate at `920746e018e525fed04827abcf5eedaca428c7ab` (branch `feat/kas-ext-02b-durable-provider-selection`). This is not a deployment or production authorization. `PRODUCTION_HOLD` remains unchanged. Use the actual pushed PR revision and record its full SHA with each receipt.

- Native task/job/cron creation pins the provider, installation and connection in the same PostgreSQL transaction as the resource insert (including legacy bundles and chat-created records). Existing native rows are backfilled from their owning tables, not from mutable workspace preferences.
- Contradictory claims fail closed; a deleted resource's pin may remain as a routing identity record and is not proof of existence or authorization. The native service still checks the resource and actor.
- The gateway always compares the observed revision, including omitted client revisions; conflicts return 409. Clients must reread and retry intentionally, never silently overwrite.
- Unknown ownership, ineligible providers and mismatched installation/connection identities are rejected, without fallback. No external dispatch path or second live provider is certified.

## Local preparation

1. Fetch the existing PR branch into a clean worktree, pin `git rev-parse HEAD`, and review the exact diff. Do not mix with other slices or change production flags. Use the established local Python environment and local Supabase/PostgreSQL stack only.
2. Before migration, confirm the local DB identity and migration history. Back up according to the existing local procedure. Migration 96 is unchanged; apply pending canonical migrations, including 97, through the established local migration tooling. Do not reset the DB, replay an already applied migration, use runtime schema creation, or point the suite at production. A conflicting native ownership entry or insufficient migration privileges must stop the migration; investigate, do not overwrite or bypass RLS.
3. For backfill proof, on a disposable pre-97 local database with migration 96 applied, create a harmless native task, manual job, and disabled schedule under a provisioned test account. Capture IDs and original records; verify missing pins before 97. Apply 97 using the canonical migration authority; verify unchanged definitions and the expected owner identities below. If 97 is already applied, use a separate disposable database for this proof; do not roll back a working database.
4. Provision a dedicated local test tenant and ordinary account using the existing auth authority. Use a disposable database whose connection can perform test cleanup and `SET LOCAL ROLE authenticated`; the RLS assertions themselves explicitly verify the non-superuser/non-bypass role. Never test with another user's account or copy credentials into receipts.

## Focused commands (run from repository root in the established backend environment)

```bash
git rev-parse HEAD
python -m pytest -q tests/extensions/test_native_automation_adapters.py
# Set DATABASE_URL (or POSTGRES_URL) through existing local config, never paste it into a report.
# Supply the UUIDs of an explicitly provisioned disposable local tenant and user.
export KAREN_KAS_NATIVE_PROOF=1
export KAREN_KAS_TEST_TENANT_ID="<local-test-tenant-uuid>"
export KAREN_KAS_TEST_USER_ID="<local-test-user-uuid>"
python -m pytest -q tests/integration/test_kas_ext_02b_postgres_selection.py
```

Replace the UUID placeholders before executing. The integration suite must report **2 passed, 0 skipped**; absent DB configuration or opt-in is not proof. The test does not apply schema DDL, run models, activate schedules, or certify HTTP authentication. The test constructs a service principal for the actual `JobService.create_job()` journey, verifies atomic pin creation for all native kinds, exercises a deliberately conflicting ID and verifies rollback. It also checks durable revisions/audit, a fresh gateway reading a persisted selection, pinned ownership after a default change, and positive/negative RLS visibility with the real `authenticated` role.

Expected pin identity for each native resource:

| Kind | Provider | Installation | Connection |
| --- | --- | --- | --- |
| task | `karen-tasks` | `builtin:karen-tasks` | `builtin:builtin:karen-tasks:<tenant UUID>:karen-tasks` |
| workflow | `karen-jobs` | `builtin:karen-jobs` | `builtin:builtin:karen-jobs:<tenant UUID>:karen-jobs` |
| schedule | `karen-scheduler` | `builtin:karen-scheduler` | `builtin:builtin:karen-scheduler:<tenant UUID>:karen-scheduler` |

## Consumer and restart proof (local team)

- Sign in through the real local UI as the disposable ordinary account. Create a saved task using an eligible local agent, a manual sequence job and a disabled schedule, if reachable. Verify each native definition and matching pin using tenant-scoped inspection; no direct SQL inserts as a substitute for the signed-in journey. If agent discovery or schedule UI is unavailable, record the exact blocker separately.
- Restart the local backend and confirm the same IDs, unchanged definitions, pins and selection revisions. Confirm another tenant cannot retrieve or invoke the resources. Confirm an unknown resource returns no fallback route. Do not enable external provider selection to manufacture this evidence.
- Capture redacted request/correlation IDs, migration versions, test output and exact head. Mark each proof PASS/FAIL/NOT_RUN independently. Keep the local readiness ledger open if any required proof is missing; the migration backfill and signed-in journey are separate from CI.

## Merge and follow-on

Require fresh exact-head CI and independent review, clean merge state and the repository's merge gate. Do not treat older green CI or the source-level tests as acceptance. Keep native/runtime authorization unchanged. KAS-EXT-03 (second-provider admission and actual external dispatch) and KAS-UX-03B workspace work remain separate.
