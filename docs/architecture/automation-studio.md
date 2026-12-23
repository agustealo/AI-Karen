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

## Portable job templates · 2026-12-23 · karen.job-template.v1

Baseline d77c28945. A job template is a redistributable JSON artifact, not a persisted entity: the job row stays the only authority, and a template carries the orchestration plus provenance and nothing else. The n8n portable-workflow model is borrowed with its documented boundary made explicit: identity, tenancy, credentials and execution state never travel.

services/automation/job_templates.py owns the contract. Export (JobService.export_job_template) reads the raw owned record, resolves each step's task and alternate into task-library names, fails closed on unresolvable references, and constructs the document from an explicit allowlist — it never copies or filters the stored record, so tenant ids, user ids, job ids, revisions, statuses and execution evidence cannot leak by construction. Import (JobService.import_job_template) validates the raw document with a secret-shaped key guard before schema parsing, a closed schema (unknown fields rejected), an explicit version gate and bounded sizes, then renders the canonical create_job payload. Every create-time gate (RBAC, owned-task resolution, unattended eligibility, verification contracts, condition qualification) applies to template imports unchanged. Importing creates a manual, never-scheduled, never-executed job. Template steps reference saved Task Definitions by name; the importing workspace resolves them against its own library through an explicit task_map, mirroring n8n's reference-only dependency policy with local connections.

api_routes/automation/jobs.py adds GET /automation/jobs/{job_id}/template (owner-scoped export) and POST /automation/jobs/import-template (typed 400 codes for invalid, unsupported version, unsafe content and unresolved references; acceptance and authorization failures pass through unchanged). JobsPage adds an owner-scoped Export template download that verifies the returned document before saving it, and an Import template dialog that inspects the pasted or loaded document, presents the steps and conditions, collects the task mapping with exact-name defaults, blocks creation until every reference is mapped, and reports typed backend rejections without closing. Redistribution is file exchange; no template store, registry or execution path was added.

Proof for this slice: 268 backend automation tests including 22 new template contracts (export allowlist and leak assertions, fail-closed export, version/kind/schema/secret-key rejection, gates passthrough, round trip) and 8 new HTTP admission tests; 2088 frontend tests including 6 new portability tests; TypeScript clean. Live browser import/export acceptance remains outstanding with the rest of the consumer journey; PRODUCTION_HOLD unchanged.
