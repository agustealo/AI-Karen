# KAS-02 — Governed workflow data binding (contract draft)

Status: KAS-02A/B implemented; KAS-02C (live research→synthesis run) NOT_RUN.
Base `aa0e2cbaa` (PR #1648 and the slice directive merged). PRODUCTION_HOLD.
Bindings are available on the existing Job path; structured-content bindings
depend on the still-unqualified structured-output runtime.

## Audit findings (current main)

| Area | Evidence | Finding |
|---|---|---|
| Job step model | `JobService.create_job` normalizes `{task_id, instructions, when?, else_task_id?}` | A step has no declared inputs or output reference. |
| Execution loop | `JobService._execute_job` runs each saved task through `execute_task_definition` with only an instruction override (`primaryAgentInstructions`) | Task B never receives Task A's output. |
| Output validation | Each step is checked by `assess_structured_output(verificationContract, runtime_result.structured_content)` | The task definition already owns a JSON-schema output contract (`structured-output.v1`). |
| Control flow | `observed_outputs[index] = structured_content`; `condition_matches` reads it | Outputs are used for conditions only, then discarded after the run. |
| Durable evidence | `record_job_step` stores hashes/status only, explicitly no prompts/answers/tool payloads | Provenance of consumed values is not persisted. |
| Templates | `karen.job-template.v1` carries task names + instructions + conditions | No binding information; v1 imports are correctly unbound. |

Conclusion: the runtime is a sequence of independent task executions, not a data
flow. KAS-02 adds explicit, typed bindings through the existing authority — no
new executor, registry or persistence store.

## Decisions

| # | Decision | Direction |
|---|---|---|
| D1 | Binding location | Extend the stored job step with `inputs`, not the task definition. A task definition owns its output schema; a job step owns how this job feeds it. |
| D2 | Output port | A step's runtime result is the output port: `answer` (string), `sources`/`citations` (array), and `structured` paths into the existing `verificationContract.schema`. Structured paths require a source contract; no second schema authority. |
| D3 | Input shape | `inputs: [{name, type, source: {step, field, path?}, required}]`; types string/number/boolean/object/array; `field` is one of answer/sources/citations/structured; `path` is a dotted field path within the source contract. Never code or `$ref`. Max 8 bindings, 8 KiB per value, 16 KiB total. |
| D4 | Resolution order | Only earlier steps (`source.step < current index`) may be referenced; forward references and self-references are rejected at save. Missing/renamed outputs fail closed before dispatch of the consuming step. |
| D5 | Injecting values | `execute_task_definition` gains a bounded `bound_inputs` mapping (≤8 bindings, ≤16 KiB canonical JSON). It is rendered into the task's governed prompt context as a typed `INPUTS` block; no instruction string interpolation from untrusted text. |
| D6 | Validation | At save: binding path must exist in the source step's verification schema and the declared type must be compatible. At run: source value is validated against its own schema, then against the binding type. |
| D7 | Provenance | Step evidence gains `input_bindings`: binding name, source step, field/path, SHA-256 of the canonical resolved value, byte size, type, required. Raw values stay out of persistence, consistent with `record_job_step`. |
| D8 | Failure behavior | Missing required input, schema mismatch, oversized value, forward/unknown reference, source step not accepted → step fails before dispatch or with a typed execution error; never an empty implicit input. |
| D9 | Templates | Keep `karen.job-template.v1` unchanged; it imports unbound jobs. Template v2 (when bindings are stable) carries bindings by step index + path + required, never ids. |
| D10 | Authority | `JobService` remains the only executor; `verificationContract` remains the only output schema; PostgreSQL remains the only job/step store. |

## Contracts (planned)

```json
{
  "task_id": "task-research",
  "instructions": "Research Jamaican news",
  "verificationContract": {"version": "structured-output.v1", "schema": {"type": "object", "properties": {"evidence": {"type": "array"}}, "required": ["evidence"]}}
}
```
```json
{
  "task_id": "task-write",
  "inputs": [
    {"name": "evidence", "type": "array", "source": {"step": 0, "path": "evidence"}, "required": true}
  ],
  "instructions": "Write a briefing from the bound evidence"
}
```

- Save-time validation extension in `create_job`; no schema change to the jobs
  table (steps are already JSONB).
- `render_template_to_job_request` emits `inputs` when the template version
  supports them; v1 documents produce steps without `inputs`.
- `execute_task_definition` receives `bound_inputs`; ChatRuntime prompt
  composition includes them in a delimited, size-limited block and records the
  binding receipt after the step is observed.

## Test plan

| Level | Cases |
|---|---|
| Contract | forward reference, self reference, unknown source step, unknown path, type mismatch, >8 bindings, >16 KiB, missing required output |
| Execution | Task B receives exactly Task A's structured output; accepted output only; failed/degraded source rejects the consumer; conditions and bindings share the same observed output |
| Provenance | binding receipt hashes the canonical value and source contract; raw value absent from persisted step evidence |
| Persistence | job reload preserves bindings; template v1 import remains unbound; no new table |
| Vertical slice | Jamaica news briefing: research output bound into synthesis; citations survive; report persisted and inspected |
| Negative | unauthorized source step, cross-job binding, replayed/edited step output |

## Definition of done (KAS-02C)

A real research task produces validated evidence that a subsequent synthesis
task demonstrably consumes (input binding receipt + output containing the bound
evidence and citations), with durable execution records, a reloadable job
definition, and the negative cases above. No competing executor, registry or
persistence authority.
