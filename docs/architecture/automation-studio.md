# Automation Studio · Jobs

## First pass · 2026-12-23 · source candidate

Baseline 7d65f66eb. Start with a reusable saved task. Choose an ordered sequence when several tasks must run together. Save a manual job before attaching a schedule. Inspect the saved definition separately from run evidence.

JobsPage reads /api/tasks/ and /api/automation/stats/ under its current principal. JobWorkflowCanvas edits task references, optional instructions and conditions. api_routes/automation/jobs.py accepts the definition. services/job_service.py resolves owned tasks and agents, enforces unattended eligibility, selects the branch, overlays nonblank instructions and invokes execute_task_definition. services/automation/job_conditions.py rejects missing evidence. Only a required boolean on an earlier unconditional step can drive a branch. A sequence alone does not bind the preceding answer to the next prompt.

The editor previously copied primary defaults into an override shared by both branches. New steps inherit each selected task's instructions. Existing overrides stay untouched because intent cannot be reconstructed. Inspect older conditional jobs before reuse. Preview receives effective primary instructions, so it cannot establish override provenance.

## Product scope and proof

| User decision | Present surface | Next required evidence |
| --- | --- | --- |
| What runs and who performs it? | Saved task library, agent and defaults, explicit reset | Signed-in save, reload and runtime inspection of both routes |
| Which route runs? | Qualified boolean source, named alternate and blocking guidance | True, false and missing output against the local runtime |
| How does a report consume research? | No general data binding in JobTask | Typed source/output selectors with owner validation, size limits and provenance through execution |
| Which model and persona? | Task determines agent. JobTask has no model or persona selector | Trace existing registries and policy through the task executor before adding eligible overrides |
| Can someone approve or receive the report? | Review-required tasks excluded from unattended jobs | Durable pause, scoped approval, resume, authorized channel destination and duplicate-safe delivery receipts |

Next acceptance journey is a Jamaica briefing. Prove sourced retrieval, explicit transfer of citations into a summary and a verified report before adding delivery. Never treat successful step order as proof of data transfer. Keep drafts, scheduling, authorization and delivery separate. No additional graph executor or registry introduced.
