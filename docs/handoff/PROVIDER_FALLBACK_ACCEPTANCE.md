# Provider fallback budget — acceptance receipt

Date: 2026-12-23. Base: `15e02b5fc` (PR #1653). Branch `fix/provider-fallback-budget`.
PRODUCTION_HOLD unchanged.

## Defect

A primary provider that opens a connection but never returns headers consumed
the whole step cap. The outer execution deadline cancelled the turn as
`CancelledError`/`TimeoutError` before the gateway loop could try the next
eligible engine, so jobs and chat could end with no answer even when a healthy
fallback engine was configured. Observed in a job step: requested
`hermes_proxy/deepseek-v4.1-flash`, transport interrupted after ~103 s awaiting
response headers, no fallback attempt.

## Change

`ExpressionGateway._generate` bounds every non-final fallback-eligible attempt
to 60% of the remaining cap (reserving at least 5 s for the remainder, never
below a 1 s attempt). A hung attempt is cancelled with `TimeoutError`, which the
existing loop treats as a failed engine and continues to the next eligible
engine. The cap is not applied to the final candidate or when degraded
execution is disallowed, so the single-engine and strict-admission paths keep
their previous semantics.

## Verification

| Check | Result |
|---|---|
| `pytest tests/core/expression/test_gateway_fallbacks.py tests/core/expression/test_d7_deadline_enforcement.py tests/core/expression/test_gateway_additional_engine_budget.py tests/core/expression/test_expression_stream_fallback_integrity.py -q` | 58 passed |
| New regression `test_primary_attempt_timeout_leaves_budget_for_fallback` | hanging primary cancelled, fallback answered, total < 2.5 s for a 2 s cap |
| Live job step 0 (saved-task live search) | real search evidence; the follow-on synthesis attempt was cancelled at the reserved cap and the gateway selected `ollama` at `fallback_level=2` |
| Live chat synthesis with default provider preference | 200 in 65 s; `actual_provider=ollama-local`, `fallback_level=1`, `degraded=true`; a synthesized briefing over the retrieved evidence was returned |

So the fallback itself now runs and answers within the original step cap; the
provenance is truthful (`degraded=true`, `fallback_level>0`).

## KAS-02C impact

Job-level research→synthesis is still **NOT_RUN**. The job step contract
requires `status=OK` and `degraded_mode=false`
(`tests/services/automation/test_job_execution.py::test_degraded_step_*` pins
this), so a syntactically valid fallback briefing is still rejected as a job
step. Chat/runtime fallback is proven; accepting an eligible fallback as a job
step is a product-policy decision (record provenance and proceed vs. fail
closed) that the owner must make explicitly. Do not weaken the job step
contract inside this slice.

## Repository evidence

- Commit `c119d4457` on `fix/provider-fallback-budget`.
- Targeted expression suite: 58 passed; no unrelated suites run.
