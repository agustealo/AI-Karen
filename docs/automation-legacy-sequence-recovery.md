# Recover pre-reference PostgreSQL sequence jobs

PR #1618 made saved Task Definitions authoritative for sequence jobs; #1622
requires unattended steps to meet machine verification and refuses human-review
tasks. Old rows containing inline steps cannot identify the Task Definition
originally selected by the user. Never infer that identity from a name or agent.

The existing maintenance command now supports a separate PostgreSQL recovery
mode. The authorized job-claim transaction refuses unresolved step references
before consuming a request or clearing historical results, for both manual and
scheduled admission. It is not an API, scheduler, execution or inference path. Ordinary
file-backed import remains unchanged. Migration 91 adds an archival field only;
it does not update existing jobs.

## Operator procedure

1. Back up the database and verify the backup/recovery procedure. Stop API
   admission and scheduler/queue workers; disable every schedule for the job
   and drain/reconcile queued occurrences and claims. Do not reset a Running
   or Abandoned job or assume an expired lease means no external effects.
   These operational prerequisites cannot be proven by the maintenance process.
2. Identify the exact durable tenant, creator and job IDs from your authorized
   local database. Inspect the original job's ordered `tasks` JSON under that
   owner scope; identify every entry without a saved `task_id`. Review the
   intended saved Task Definitions in Task Management. Do not choose by name
   alone. Provision any necessary owned saved definitions through normal
   Task Management before quiescing the system.
3. Create a private JSON file mapping **only** those zero-based inline indices.
   For example, if index 0 is inline and index 1 already references a saved
   task, use:

   ```json
   {"0":{"task_id":"task_actual_saved_id","keep_instructions":false}}
   ```

   Set `keep_instructions` explicitly to true only after reviewing the
   original nonempty override (maximum 4000 characters). False uses the saved
   task's instructions. Original steps are archived either way. Existing
   valid references and their override remain unchanged; mapping them is
   rejected. Human-review and invalid verification-contract definitions
   cannot be recovered into an unattended sequence.
4. Generate the dry-run plan (no write):

   ```sh
   python scripts/migrate_legacy_automation_jobs.py \
     --tenant-id "$TENANT_ID" --user-id "$OWNER_ID" \
     --postgres-job-id "$JOB_ID" --step-map ./reviewed-step-map.json
   ```

   Review every returned reference, override flag and the plan revision.
   Only an active, verified owner entitled to create own Task Definitions can
   be resolved; the local operator must have authorized maintenance access.
   The command does not print raw instructions or historical results.
5. With the database backed up and all admission still quiesced, re-run
   exactly the same command with:

   ```sh
   --apply-plan-revision "$REVIEWED_PLAN_REVISION" --confirm-quiesced-and-backed-up
   ```

   The repository reauthorizes the current owner and locks the job and selected
   task definitions, rejects enabled/claimed schedules and active or
   unreconciled jobs, and rejects changes to the reviewed source or target
   revision. It writes the replacement references and exact original inline
   steps in one transaction. It verifies the unchanged execution history,
   identity, status and previous results before commit. A retry of the same
   applied decision is idempotent; a different decision is refused.
6. Verify the owner-scoped job on restart, use Task Management to verify
   referenced definitions and their current eligibility, and explicitly decide
   whether to re-enable a schedule. Successful recovery is not a successful
   execution or model qualification. No scheduler or worker is automatically
   started; no schedule, claim, result or permission is modified.

Keep protected backups under existing tenant rules. The recovery repository
adds explicit creator predicates to the tenant RLS boundary; normal job
projections do not expose the archive.
The original inline steps in `legacy_reference_recovery` are archival data
only; runtime reads only current saved references. If recovery fails, leave
the job untouched and inspect the error; don't delete the definition or
replay an uncertain attempt. Recovery of an incorrect applied mapping is a
separate reviewed data-restoration operation, not automatic retry.
