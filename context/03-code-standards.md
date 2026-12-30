# Engineering checks

Follow [repository rules](../AGENTS.md) and the [local directive](../docs/handoff/LOCAL_ENGINEERING_DIRECTIVE.md). Inspect the applicable workflow and nearest tests. Match existing typed interfaces, cancellation behavior and error handling. Reproduce defects with a focused failing case where feasible.

Use focused pytest for Python and targeted Vitest plus TypeScript checks for frontend changes. Verify storage changes against live PostgreSQL. Record skipped checks and missing environments. For covered chat changes update the [KCON ledger](../docs/capabilities/copilotkit-execution-plan.md).
