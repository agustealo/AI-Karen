# CAL-07A — ordinary-user acceptance receipt (API level)

Date: 2026-12-23. Baseline: `a2f363c43`. Branch
`fix/chat-external-provider-user-permission`. PRODUCTION_HOLD unchanged.

## Principal

Ephemeral local user with the standard `user` role (no admin grants), created
directly in the local PostgreSQL auth table for acceptance and deleted after
the run. No administrative privilege was granted to pass any case.

## Results

| Case | Result | Evidence |
|---|---|---|
| Sign in | PASS | `/api/auth/login` 200 |
| Discover eligible agents | PASS | `/api/agent-runtime/catalog` 200: analyst, researcher |
| Use the published Hermes provider | PASS | explicit chat: `actual_provider=hermes_proxy`, `actual_model=deepseek/deepseek-v4.1-flash`, `fallback_level=0`, `degraded=false` |
| Create calendar event | PASS | `POST /api/calendar/events` 200 |
| Create planner commitment + due date | PASS | `POST /api/planner/commitments` 200; `PATCH .../commitments/{id}` 200 |
| Create reusable research + synthesis tasks | PASS | both `POST /api/tasks/` 200 |
| Compose a Job with typed bindings | PASS | job 200 with two steps and two bindings |
| Execute and inspect research evidence | PASS | step 1 `ok`/`accepted`, real retrieved evidence, 3 URLs |
| Citation preservation + typed transfer | PASS | step 2 `ok`/`accepted`, 3 URLs in the briefing; receipts research 1157 B / citations 545 B with SHA-256 |
| Persisted results | PASS | `automation_jobs.last_results`, job `Success` |
| Conversational unified agenda | PASS | "What am I doing today?" → `Agenda for 2026-12-23: - Wed 13:28: [Run] CAL07 briefing` (execution item; calendar/commitment are next-day) |
| Cross-user isolation | PASS | second ordinary user receives `404 Job not found` |
| Signed-in browser journey | NOT_RUN | requires the CAL-07 browser harness; API path only in this receipt |
| Reminder delivery | NOT_RUN | CAL-06F; selection only exists |

## Defects found and fixed at the owning authority

1. `RuntimePolicy` denied every non-admin cloud attempt even when an
   administrator had enabled and chat-published a shared provider. Added the
   dedicated `chat:external_provider:use` permission (standard user role) and
   bound the attempted provider id through the gateway and governed-model
   admission; the provider registry must still show that exact provider
   enabled and chat-published. `require_admin_for_external=true` remains the
   default and no admin role is granted.
2. Chat ingress stored an explicit client `timezone` without a trusted source,
   so the calendar capability asked for a timezone the caller had just
   supplied. The ingress now marks it `user_selected`.

## Provider lifecycle finding (corrects an earlier hypothesis)

The persisted `~/.kari/providers/hermes_proxy.json` keeps `enabled=true` and
`chat_enabled=true` across API restarts, and startup logs
`Provider registry startup sync: hermes_proxy`; the ordinary-user denial was
the RBAC gap above, not lost provider configuration. Restart continuity for
the enablement is therefore PASS. Provider health, eligibility and inventory
remain separate authorities (discovery is a live call; `health_status` stays
`unknown` until observed).

## Verification commands

- `pytest tests/core/runtime/test_external_provider_rbac.py tests/core/runtime/test_personal_model_credential_authority.py tests/core/model_runtime/test_governed_core_inference_admission.py` → 270 passed, 1 skipped.
- `pytest tests/core/runtime/test_location_context.py tests/core/runtime/test_calendar_conversational_capability.py` → passed; one pre-existing architecture test (`test_time_context_resolution_contract.py`) fails on the base checkout too (plugin source substring) and is unrelated.

## Cleanup

Ephemeral ordinary and isolation principals, their calendar event, planner
commitment, tasks and job were deleted; tokens removed. Local-only stack `.env`
flags used for acceptance (calendar/planner APIs, output tokens) remain
untracked and unchanged in any commit.
