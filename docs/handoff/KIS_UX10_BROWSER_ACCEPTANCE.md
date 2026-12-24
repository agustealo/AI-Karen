# KIS-UX-10 — Signed-in browser acceptance (Intelligent Search + research library)

Date: 2026-12-24. Stack revision: `cd6ff7089` (local docker stack, candidate
worktree). Browser: automation Chromium via browser harness, session `kux10`,
viewport 1440×900 (desktop) and 390×844 (mobile emulation). Principal: the
owner's own signed-in account via the credential vault (email masked
`z***@gmail.com`); no test principals created. PRODUCTION_HOLD unchanged; no
deploy.

Raw CDP reads used `_response_timeout=40` because the harness's default 5 s
`Runtime.evaluate` cap expires during the dev page's first heavy render (see
skill note). Interaction rows below were all executed in the real signed-in UI.

## Case matrix

| # | Case | Result |
|---|------|--------|
| 1 | Sign-in via vault on the 8010 origin, dashboard renders | PASS |
| 2 | Search workspace opens (sidebar → Advanced tools → Intelligent Search) | PASS |
| 3 | Live search runs from the UI: query "latest Jamaica news" completes with "6 sources retrieved", evidence "6 sources · 4 websites", synthesized Answer | PASS |
| 4 | Transport under real UI path: BFF log `POST /api/chat 200 in 101553ms` — the old 30 s deadline would have killed this response (KIS-UX-05 defect class) | PASS |
| 5 | Provider provenance: gateway `RoutingEvents.SELECTED engine_id=cloud, engine_type=openai_compatible, fallback_level=0` | PASS |
| 6 | Inline citation link in the answer resolves to the cited source URL (`https://www.jamaicaobserver.com/category/latest-news`) — KUX-07 listed this as missing | PASS |
| 7 | Save to library → receipt `Saved “latest Jamaica news” · revision 1` | PASS |
| 8 | Library lists the item with mode · revision · updated time and Open/rename/delete controls | PASS |
| 9 | Clear workspace ("Ready to search", no evidence), then Library → Open restores query + evidence + answer instantly, without executing a search, and closes the panel | PASS |
| 10 | Cited-source chip opens the Sources inspector at `1 / 6`; selecting the Gleaner row moves the shared selection to `3 / 6` | PASS |
| 11 | Rename to "Jamaica briefing (renamed)" persists across library close/reopen (title + updated-at changed, revision stays 1) | PASS |
| 12 | Delete removes the item, empty state shown; `research_investigations` count 0 | PASS |
| 13 | Mobile 390×844: no horizontal overflow (scrollWidth == 390), stacked layout renders | PASS (1 low finding) |

## Findings

- LOW / Visual (390 px): the floating "Ask Karen" launcher visually covers the
  bottom helper-text line of the search form; bounding-box check shows no
  intersection with the Search button itself, so no functional block. Deferred
  to a layout slice.

## NOT_RUN

- Refresh-as-new-revision from the UI (no control exposed yet), export,
  collections/organization, cross-model continuation, revision comparison.
- 2FA/one-time-code paths (not applicable to this local login).
- Full accessibility sweep (only targeted keyboard/overflow checks performed).

## Environment notes (reproducibility)

- The harness daemon repeatedly dropped mid-run on the heavy dev dashboard
  (`no close frame received or sent`, IPC timeouts). Recovery: kill stale
  `browser_harness.daemon`/`chromium-*` processes, start a fresh session, and
  use raw `cdp('Runtime.evaluate', ..., _response_timeout=40)` for reads during
  compile/search load; interactions still go through the real UI.
- Server-side receipts retained in container logs: `POST /api/chat 200 in
  101553ms` (web), `search_synthesis_started`, `RoutingEvents.REQUESTED /
  EVALUATED / SELECTED` with `fallback_level=0` (api).
