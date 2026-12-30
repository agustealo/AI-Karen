# Karen adoption proposal · 2026-12-30

Reference main eb07cc654f053a28cfdcfa011ed7853d3dc489eb. Revalidate before applying. This is a design example, not a change to Karen.

Keep AGENTS.md and its mandatory first read of docs/handoff/CHATGPT_AGENT_HANDOFF.md. Separate dated snapshots from active directions. The December 14 queue calls for #1549 first. GitHub records it merged at 07:29:23 UTC that day. Preserve the historical row, label it as a snapshot and link the live queue. Never infer that other entries are resolved.

Use 06 as a thin index into the existing handoff, live PRs and domain ledgers. Skip the optional JSON queue. Keep docs/handoff/LOCAL_ENGINEERING_DIRECTIVE.md for verification and docs/capabilities/copilotkit-execution-plan.md for required KCON entries. Keep production on hold. Review the remainder of AGENTS and nested rules before adoption.

## Pilot spec · reconcile one handoff
Goal — a new contributor can identify the next eligible Automation Studio task without reopening merged work.
Edit only AGENTS.md and docs/handoff/CHATGPT_AGENT_HANDOFF.md for the pilot. Read live PRs, relevant Studio specs, tests and runtime wiring. Preserve policy and historical receipts. No product, configuration, schema or gate changes.
Pass — a fresh reader rejects #1549 as actionable, checks the current status of #1648 and binding proof before choosing a task, finds any competing PR, and cites the next missing test or blocker. Fail if dated priorities alone select work. Roll back by reverting the documentation change.

## Proposed ownership questions for a Search node
- Which Studio component edits inputs and which backend contract validates saved bindings? Trace save, reload and run.
- Which existing capability selects Search? Keep CORTEX selection separate from RuntimePolicy authorization and ActionExecutionGate enforcement. Identify the actual execution owner from source.
- Where does the result establish provenance? Trace a normal signed-in run, denied access and provider outage. A refusal cannot satisfy report delivery.
- Identify exact files, tests and open PRs at the pinned revision before claiming changes. These questions describe intended boundaries, not verified runtime behavior.
