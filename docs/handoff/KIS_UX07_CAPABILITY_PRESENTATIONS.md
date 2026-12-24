# KIS-UX-07 — Capability-specific presentations

Date: 2026-12-24. Baseline: `fef5a993f`. Handoff scope: "Implement news,
documentation, weather, market research and deterministic extraction
presentations against actual contracts." No backend, policy or ChatRuntime
changes; PRODUCTION_HOLD unchanged.

## Live contract probes (before any code)

Executed against the running stack as an ephemeral authenticated principal
(cleaned up afterwards); evidence is field availability, not fabricated copy:

- News (runtime `/api/chat`, mode `news`): 6 sources; keys include `domain`,
  `evidence_level` (fetched_page / search_snippet), `publishedDate`,
  `article_id`, `canonical_url`. In practice `publishedDate` was **absent** on
  every returned row — the presentation therefore must not promise dates.
- Documentation (`/api/plugins/execute`, mode `docs`): 5 sources with `domain`,
  `evidence_id`, `evidence_level`, `publishedDate`, `search_provider`,
  `snippet`/`content`; honest summary "Found … discovery links, but no fetched
  passages".
- Market research (`stock_market`): same discovery-link shape; `company_name`
  context accepted; response requires the "web research, not price feeds"
  framing.
- Weather (`weather`): the provider parses the location from the **query text**
  ("weather in Kingston, Jamaica") — a context-only location returns
  `needs_location`. A successful observation returns `temperature_f`,
  `temperature`, `high_f`/`low_f`, `humidity`, `precipitation_probability`,
  `wind_speed_mph`, `weather_code`, `timezone`, `location`, `observed_at`,
  `provider`, `source_url`, plus the observation source.
- Structured extraction (`structured_extract`): deterministic **semantic**
  extraction is refused fail-closed — `semantic_extraction_unqualified`,
  reason "Semantic extraction is unavailable until a source-bound model
  capability is qualified." The UI must state this unchanged; no table is
  invented. (`extractedData` is rendered as fields only when the backend
  actually returns it.)

## Implementation (canonical UI, mirrored byte-identically)

- `services/capabilityPresentation.ts`: pure helpers — presentation mode gating,
  bounded source rows (http(s) only, publisher/date/evidence/excerpt), the
  no-dates detector, extraction field rows (typed, null → explicit "Not found",
  nested values bounded JSON), weather detail rows (only provider-supplied
  fields), and `foldWeatherLocation` which turns a standalone location control
  into the parseable query the provider consumes (an explicitly phrased
  user question always wins).
- `components/CapabilityPresentation.tsx`: "Recent reporting" (with the honest
  no-publication-dates note when the provider omitted them), "Technical
  sources", "Company & market context" (with the not-live-price-feeds note),
  and "Extracted fields" as a typed table. Rows select the source through the
  existing canonical inspector; nothing renders when contract fields are absent
  (tabs remain the fallback).
- `components/ResultsWorkspace.tsx`: renders the presentation after the answer
  and weather sections; the weather observation card now shows the optional
  provider details (high/low, humidity, precipitation probability, wind, WMO
  code, timezone) — only those present in the payload.
- `hooks/useSearchPayload.ts`: weather location folding (above).
- Updated one obsolete assertion in `tests/intelligent-search-payload-contract.test.ts`:
  it asserted that a context-only weather location preserves an empty query; the
  live contract ignores context-only locations, so the test now asserts the
  contract-faithful folded query (coverage kept and extended).

## Verification (local, before PR)

- vitest: 76 passed across the capability-presentation helpers (9), workspace
  render tests (6, @testing-library DOM assertions incl. the no-dates note,
  market disclaimer, "Not found" extraction values, weather detail subset), the
  payload contract (13), the API contract suite and the research-library tests.
- Backend: `test_intelligent_search_ui_source_authority.py` +
  `test_intelligent_search_mode_contract.py` → 16 passed (mirrors byte-identical).
- `tsc --noEmit`: zero errors in touched files (remaining repo errors are the
  pre-existing missing `@fullcalendar/*` local node_modules, untouched).
- Live provider contracts probed as above; probe principal and rows cleaned.

## NOT_RUN

- Signed-in browser interaction of the new presentations (news, docs, market,
  weather via the location control, extraction unavailability): the automation
  browser repeatedly dropped mid-journey on the dev dashboard after the plugin
  recompile (`WebSocket connection closed`, IPC timeouts) even in fresh
  sessions with stale harness processes cleared. Interaction rows stay NOT_RUN;
  component render tests and live API probes cover the same fields above.

## Risk / rollback

Presentation-only, additive; every rendered value comes from backend payloads
and absent fields hide the block instead of inventing placeholders. Revert
removes the presentations and the weather folding (weather then requires the
location to be typed in the query, as before). No authorization, budget or
runtime semantics touched.
