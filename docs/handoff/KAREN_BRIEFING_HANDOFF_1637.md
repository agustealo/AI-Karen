# Recurring briefing handoff — PR #1637

## State

Code candidate `0792a8fa395e240561734fc4ee1f6d2a0bd97b45`, based on `b4550c7bb5e4c7d7be34a1ccd267c138d6cfe213`. This document adds no runtime changes. Verify the new PR head before final acceptance.

The existing CORTEX capability decision carries the typed recurring briefing into ExecutionDecision. The direct executor consumes it. Routing is resolved once per CORTEX decision. Existing schedule-field extraction, policy, confirmation and persistence remain in place. No new model, graph or scheduler.

## Evidence

- Five focused unittest cases passed, including normal/degraded CORTEX and resolver call count.
- Eight representative decisions matched the previous code with stub Intelligence.
- Five isolated CORTEX-to-executor cases passed with stub external service imports, agent discovery, search availability, policy plan and meter. Cases covered proposal, denied capability, invalid timezone and unknown agent.
- Changed Python modules compiled. These results do not certify live authorization, database persistence or UI behavior.
- Main Quality Gate and first-boot jobs reported merge acceptance not requested. No independent review was recorded when handed off.

## Local acceptance

1. Check out the exact PR head and verify its code matches the candidate above. Preserve local configuration and user work.
2. In the project's local Python environment run only the affected tests:

   ```bash
   PYTHONPATH=src python -m pytest -q \
     tests/core/cortex/test_recurring_briefing_expression.py \
     tests/core/cortex/test_recurring_briefing_handoff.py \
     tests/core/runtime/test_recurring_briefing_proposal.py \
     tests/core/runtime/test_kpersonal_contextual_automation_continuation.py
   git diff --check origin/main...HEAD
   ```

3. On the local authenticated app, ask “I want a daily update about the latest news in Jamaica”. Verify the selected automation decision, search availability and proposal. No schedule may be saved before confirmation. Confirm once, inspect the durable receipt and scheduled task, then verify the scheduled run uses fresh cited search evidence or truthfully reports unavailable search.
4. Check immediate news search remains immediate. Verify unauthorized scheduling, invalid timezone and unverified agent are denied without a write. Record correlation IDs and redacted evidence, without credentials or private content.
5. Obtain independent review. Apply the repository's `ci:merge-gate` label when final merge acceptance is requested. Require all applicable exact-head checks and review to pass per AGENTS.md. Investigate failures without weakening gates. Any new commit invalidates prior exact-head results.
6. Merge only after the repository's gates pass and verify the merge SHA. Rebuild and verify the local app from that revision if needed. No production deployment or PRODUCTION_HOLD change.

## Local acceptance results (2026-12-22)

Candidate reconciled onto `main` `4222809bd` (merge `fc2245fee`, then this commit). Executed
inside the local API container against the mounted candidate with the real PostgreSQL,
Redis, SearXNG and Ollama providers:

- Route check: the briefing utterance resolves to `automation.create` with the typed
  `RecurringBriefingRequest`; an immediate news question stays `search.general`.
- Plain utterance, no timezone in text or metadata: governed proposal staged for
  `07:00 America/New_York` from the profile owner's declared preference. Nothing written.
- `Proceed`: owner-scoped `automation_tasks` + enabled `automation_cron_jobs` rows committed
  (`task_c66d3782…`, `cron_c66d3782…`, next UTC instant recorded). One confirmation, one write.
- Invalid IANA zone and unverified agent: denied with no task or cron row.
- Scheduled occurrence: the canonical cron worker claimed the near-future schedule, the task
  ran once and terminated `ReviewRequired` (run_count 1); the cron advanced to the next day.
  The run receipt has `source_count=0`, no citations and model text that does not state
  search unavailability — the fresh-evidence bar remains an open saved-task-runtime follow-up,
  not claimed by this PR.
- Unauthorized-plan denial remains covered by the focused unit cases (stubbed plan without
  `automation.create`); the local owner legitimately holds the capability, so a live
  unauthorized account was not fabricated.

The proposal-timezone resolution reuses `_declared_timezone_preference` inside ChatRuntime;
the executor only consumes the authorized resolved context. KCON-210 records the evidence.

## Scheduled search evidence follow-up

Saved tasks whose objective names public, time-sensitive information now execute
that objective as the canonical public search request: the objective is the user
message, typed general-retrieval options route it to the authorized search
capability, and the requested agent stays advisory. Creator-defined structured
contracts keep the versioned task wrapper. This replaces the prior model-only
scheduled answer that carried no sources. Public-news detection is owned by
`purpose_requires_live_search` in `routing_intents` and reused by the automation
proposal.

## Limits

Full pytest, real RuntimePolicy issuance, PostgreSQL scheduling and authenticated browser acceptance were not run in the cloud workspace. No Docker stack or SQLAlchemy/pytest was available. Keep local-only configuration out of commits. The PR does not solve general semantic interpretation or prove search availability across providers.
