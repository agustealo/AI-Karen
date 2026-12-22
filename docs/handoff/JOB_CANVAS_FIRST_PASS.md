# Job canvas first pass

## Implemented

- Saved-task canvas supports a conditional choice between two owner-scoped tasks. The condition references a required boolean in an earlier unconditional task's verified structured output.
- JobService validates both paths on save and before execution, rechecks the selected task at dispatch, and stops if verified output is missing. The existing job claim and step journal record the selected task.
- The saved-job schedule dialog creates a daily cron commitment through the existing automation API with an explicit IANA timezone. Creation and execution remain separate.
- A failed or uncertain schedule submission blocks immediate resubmission. Check Cron Jobs before retrying.

## Remaining qualification

- Arbitrary tool/plugin nodes and parameter binding are not implemented. Existing tools must enter through RuntimePolicy and the governed execution bridge. The existing LangGraph tool port admits audited local compute only; do not call the tool-service execute endpoint from JobService.
- This is a bounded two-way choice, not a general graph with loops, parallelism, or resumable human approvals.
- Verify the conditional true/false paths and the journal against PostgreSQL, including authorization changes and missing structured output. Verify a signed-in daily schedule, timezone/DST behavior, and actual scheduled execution on the local stack.
- Scheduling duplicate detection in the dialog is advisory. The existing cron API does not provide an idempotency key or atomic uniqueness constraint for creation.

## Local verification

Focused frontend Vitest, TypeScript and ESLint cover the canvas and schedule dialog. Pure Python unit tests cover condition validation and boolean matching. Python application dependencies and PostgreSQL were unavailable in this environment, so backend integration and browser acceptance remain unverified. Production hold remains unchanged.
