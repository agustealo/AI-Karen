# CAL-05 acceptance receipt — governed conversational calendar

Date: 2026-12-23. Base: `5023797fd8` (CAL-04). Branch
`feat/calendar-conversational-cal05`. PRODUCTION_HOLD unchanged.

## What landed

- `core/cortex/routing_intents.py`: five calendar intents (`calendar.read`,
  `create`, `update`, `cancel`, `availability`) with bounded patterns,
  `requires_live_data=True`, `allow_llm_only=False`.
- `core/runtime/personal_calendar_capability.py`: one capability module used by
  `DirectCapabilityExecutor`; deterministic parsing, timezone resolution,
  authenticated principal only, signed cancellation confirmation.
- `DirectCapabilityExecutor.execute()`: delegates calendar intents to that
  module; calendar payload keys added to normalized metadata.
- No new table, no migration, no new flags; the existing calendar read/write
  flags and `calendar:read`/`calendar:write` RBAC remain authoritative.

Capabilities: agenda read, create (`schedule a meeting tomorrow at 10`), move
(`move my ... to Monday at 3pm`, only start/end patched with fetched revision),
cancel with two-step signed token (`cancel ...` then `confirm <token>`), and
free-slot search (next 7 days, 09:00–17:00 local, 60 minutes).

## Verification (local)

| Check | Command | Result |
|---|---|---|
| CAL-05 capability suite | `pytest tests/core/runtime/test_calendar_conversational_capability.py -q` | **8 passed** |
| Calendar + planner + time + routing batch | `pytest src/ai_karen_engine/tests/test_capability_routing_contract.py tests/core/runtime/test_planner_decisions_1630.py tests/core/runtime/test_bare_time_capability_route.py tests/core/calendar tests/core/runtime/test_calendar_conversational_capability.py -q` | **94 passed, 1 failed** |

The single failure (`test_web_search_requires_tool_and_live_data`, expects
`internet_search` but routing returns `web.search`) reproduces on clean main
`5023797fd8` and is unrelated to this slice; it was not modified.

Covered: routing positives for all five intents and a negative prose case;
day/time/title parsing; confirmation round-trip, tampering, expiry, wrong
principal; flag-off and unauthorized fail-closed with zero service calls;
timezone required before any call; read/create/update/availability against a
fake service with receipts; cancel has no mutation before `confirm`, then
performs exactly one `cancel` with the fetched revision.

## Not covered here

- Live browser/signed-in acceptance (CAL-07).
- Real model selection of the capabilities (CORTEX routing is proven; the model
  is not required to choose direct capabilities).
- Planner/automation overlays (CAL-06), external calendars (CAL-08/09).
