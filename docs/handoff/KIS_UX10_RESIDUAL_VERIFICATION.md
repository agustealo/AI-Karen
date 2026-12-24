# KIS-UX-10 residual verification — lenses and exports

Date: 2026-12-24. Baseline: `09263d247` (PR #1672 merged). Scope: the two
targeted P1 audit findings from the final engineering review, plus the
residual consumer checks for lenses and exports. PRODUCTION_HOLD unchanged.

## P1 audit outcomes (confirmed deficiencies, corrected)

### Temporal semantics — CONFIRMED and corrected

The Timeline lens presented provider publication dates without stating that a
publication date is not the date the described event occurred. Corrected:

- The lens is titled **"Source publication timeline"**.
- The explanatory copy now states explicitly that dates are the
  provider-reported publication dates of the retrieved sources, that they are
  *not* the dates the described events occurred, and that event-date extraction
  is not qualified.
- Render test asserts the new title and the caveat text.

### CSV formula injection — CONFIRMED and corrected

RFC4180 escaping alone did not prevent spreadsheet interpretation. The export
cell writer now neutralizes leading `=`, `+`, `@`, tab/vertical-tab/form-feed/CR
(prefix `'`), and a leading `-` that is not a legitimate number; typed numeric
values (`-5`, `3.14`) are preserved untouched. Neutralized/quote-containing
cells remain properly quoted.

Verified by test: `=SUM(A1:A9)`, `+cmd`, `@cmd`, `\t=cmd`, `-5+cmd`, and a
`=1+1` source title are neutralized in both CSV builders, while `-5` and `3.14`
pass through unchanged.

## Live checks performed this round

- Provider date availability (authenticated probes, ephemeral principal,
  cleaned afterwards): market research → 5 sources, **0 reported publication
  dates**; general/news plugin paths returned no source payload in this probe
  shape. With no reported dates, the live Timeline lens **correctly stays
  unavailable** — the visibility rule (only dated evidence becomes a timeline)
  is the behaviour being demonstrated, not a failure.
- Web container was at **5.0 GiB / 6 GiB** before this round; restarted and
  warmed (`login 200`). The dev page's earlier instability correlates with that
  memory pressure, but restarting it did not make the browser stack usable
  (below).

## Residual consumer acceptance tracker

Result summary: 0 verified / 10 NOT_RUN — the automation-browser stack is a
qualification blocker in this environment, not a product verdict.

| # | Item | Status |
|---|------|--------|
| 1 | Signed-in Timeline lens visibility and source selection | NOT_RUN (blocked). DOM test proves the visibility rule and event selection; live dated evidence is absent from providers today. |
| 2 | Graph lens evidence navigation | NOT_RUN (blocked). Unchanged implementation; existing projection tests green. |
| 3 | Activity lens displaying actual execution receipts | NOT_RUN (blocked). DOM tests cover observed-only rows. |
| 4 | CSV export through the browser download flow | NOT_RUN (blocked). Export-blob test proves the artifact content; the browser download itself was not exercised. |
| 5 | Structured extraction export | NOT_RUN. `structured_extract` remains server-side unqualified (`semantic_extraction_unqualified`), so no extracted data can legitimately exist to export; the UI states the refusal honestly. |
| 6 | Research follow-up preserving investigation context | NOT_RUN (blocked). Draft-content tests cover provenance; no signed-in run. |
| 7 | Live draft recovery after reload | NOT_RUN (blocked). |
| 8 | Draft recovery across model changes | NOT_RUN (blocked). |
| 9 | Investigation save and restore with advanced lenses | NOT_RUN (blocked). |
| 10 | Mobile evidence inspector and keyboard navigation | NOT_RUN (blocked). |

### Blocker detail (for the operator)

Three fresh harness sessions were attempted after killing 5 stale
`browser_harness.daemon` processes and 14 Chromium processes: the daemon dies
during the first page render (`Runtime.evaluate` timeouts, then
`WebSocket connection closed` / `no close frame received or sent`) even on the
login page. Host free memory was ~1.9 GiB at the time; the stack is running the
heavy Next.js dev build. No component was rewritten in response — the
implementation is unchanged apart from the two audit corrections above.

Recommended unblock for a future round: a production build of the web app (or
a larger browser/host memory budget), then re-run the tracker as written.
