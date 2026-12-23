# KAS-02 acceptance receipt — governed step data binding

Date: 2026-12-23. Base: `aa0e2cbaa2`. Branch `feat/workflow-data-binding-kas02`.
PRODUCTION_HOLD unchanged.

## Implemented

- `services/automation/job_bindings.py`: typed step input contract
  (`name`, `type`, `source.step`, `source.field`, optional `source.path`,
  `required`), limits (8 bindings, 8 KiB per value, 16 KiB total), save-time
  validation and runtime resolution.
- Source fields: `answer` (string), `sources`/`citations` (array), and
  `structured` (JSON path into the source step's existing
  `structured-output.v1` contract). No second schema authority.
- `JobService.create_job` validates and persists `inputs` on each step; hydrate
  returns them. Forward/self references, unknown contract paths and type
  mismatches fail with 400; nothing is created.
- `JobService._execute_job` resolves bindings from earlier accepted runtime
  results before dispatch, passes them to `execute_task_definition` as
  `bound_inputs`, and fails closed if a required input is missing, unaccepted,
  wrong-typed or oversized. The consuming step is never dispatched with an
  implicit empty value.
- `execute_task_definition` renders bound inputs as a delimited data block
  (never instructions) and disables the live-search objective shortcut when
  bindings are present so the data reaches the model.
- Provenance: step results and `automation-job-step.v1` observed evidence carry
  `input_bindings` receipts with name, source step, field/path, type, SHA-256 of
  the canonical value and byte size. Raw values are not persisted.
- API `JobTask` accepts `inputs`; import templates remain v1/unbound.

## Verification (local, targeted)

| Check | Command | Result |
|---|---|---|
| Binding + execution + template + API routes | `pytest tests/services/automation/test_job_bindings.py tests/services/automation/test_job_execution.py tests/services/automation/test_job_templates.py tests/api/test_job_template_routes.py tests/api/test_job_execution_routes.py -q` | **65 passed** |
| Compile | `py_compile` on changed modules | clean |

Covered: valid builtin and structured bindings; forward/self reference and
unknown path/type rejection; accepted-only resolution; missing/wrong-type/
oversized values; citations/answer/structured value flow; create-time persistence
and rejection; two-step execution where step 2 receives exactly step 1's answer;
binding receipt hash persisted in step evidence.

## Not claimed / follow-ups

- Structured-output qualification remains false (`TASK_STRUCTURED_OUTPUT_QUALIFIED`).
  `structured` bindings therefore only work when a runtime actually produces
  validated `structured_content`; the real research→synthesis Jamaica briefing
  slice (KAS-02C) is **NOT_RUN** here because it needs a live model/search run.
- Bound values are inserted into the task prompt as data. Prompt-injection
  resistance depends on runtime/model behaviour; this slice does not claim a
  model-side guarantee.
- Template v2 (bindings across workspaces) is not part of this change; v1
  imports stay unbound by design.
