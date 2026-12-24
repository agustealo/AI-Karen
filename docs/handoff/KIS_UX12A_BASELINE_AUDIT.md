# KIS-UX-12A — Visual-fidelity baseline audit (Intelligent Search)

Date: 2026-12-24. Directive baseline audited by the owner: `35935a752`. Current
main at audit time: `f62f01f` (includes KIS-UX-11 #1679). The local standard
stack (`ai-karen-api` :8000, `ai-karen-web` :8080) serves this checkout directly
(`compose` mounts the repository working tree).

Disposition inherited from the directive: functional progress accepted; visual
design acceptance rejected pending correction. **No visual acceptance is claimed
anywhere in this receipt.**

## Source-verified discrepancies at `f62f01f`

| Component | Verified current state | Required |
|---|---|---|
| `IntelligentSearchPage.tsx` | `max-w-[1600px]` stacked page, card-first controls above results | Distinct discovery (768px) and investigation layouts |
| `SearchHeader.tsx` | `rounded-2xl border bg-card` panel headed "Karen Search"; idle status "Ready to search" | Compact Intelligent Search top bar; no redundant labels |
| `SearchControlsPanel.tsx` | Separate "Your search" card with helper copy | Integrated composer |
| `ModeSelector.tsx` | Native `<select>` with label "Search mode" + description | Visible capability pills |
| `SearchQueryInput.tsx` | `rounded-3xl` nested card, "Live query" eyebrow, "Query" label, `text-sm` body | Prompt-first input, 16px, no nested card |
| Settings | Page-level "Search settings" toggle + separate advanced card | Composer "Options" action |
| `ResearchLibrary.tsx` | Fetch only after Library is opened; no landing presence | Recent research visible on landing (3 desktop columns) |
| `ResultsWorkspace.tsx` | Stacked evidence card; result tabs inside | Three-region investigation surface |
| Evidence detail | The right-hand inspector is gated on `showDetails` (default `false`); selecting a citation sets `showResearchTools` and the active tab to Sources but does not open `showDetails` (`ResultsWorkspace.tsx` ~21–31, ~248–283) | Citation opens the evidence inspector alongside the answer |
| Research lenses | Hidden behind "Research tools" | First-class adaptive navigation |

These are source facts, not screenshots. They match the owner's audit table.

## Measured targets adopted (from the directive)

Discovery: 768px max content width; 16–24px page padding; 32px/700 headline
(40px line-height); 16px/24px supporting text; 24px headline→composer gap;
composer 16px padding, 12px radius, 16px internal gap, 16px input text; pills
fully rounded, 8px horizontal padding, 4px gap; research section 32px gap,
cards 16px padding/16px gap/12px radius; recent research 3 columns desktop,
1 mobile.

Investigation: 56px nominal top bar; 224px left navigation; 288px default
inspector (240–360px range); 768px max central reading width; 24px central
padding; 24px/600 answer heading; 16px/26px answer body; 14px nav items with
40px min height; 12px source metadata; 8px source-card radius; 1px separators.
Three-region layout only when actual content width (after the global shell)
supports it — not raw viewport breakpoints.

Typography contract: sizes/weights above; the application's existing local font
stack remains authoritative. Manrope is not installed and no CDN font may be
introduced; the family decision is deferred as a licensed-asset item, and only
size/weight/line-height are in scope until then.

## Evidence status (honest)

- **Authenticated BEFORE screenshots: BLOCKED.** The saved login credential is
  bound to origin `http://127.0.0.1:8010`; the live stack serves `:8080` and the
  vault refuses to fill (`Could not determine the current page origin`). The
  browser harness itself is functional again (login page reached in a fresh
  session). Remediation: save the credential for `http://127.0.0.1:8080` (or
  restore the web surface on 8010) and re-run the capture.
- **Approved HTML references: NOT PRESENT** in the repository or workspace
  (searched; `docs/design` contains unrelated files). Reference renders,
  deterministic reference screenshots and pixel-diff baselines are therefore
  NOT_RUN. Implementation proceeds against the directive's measured
  specification, not against unverified markup.
- Computed-style extraction and the 25-cell screenshot matrix (5 screens × 5
  widths × light/dark) are NOT_RUN for the same two reasons.

## Slice plan (unchanged priorities)

12A (this receipt) → 12B discovery reconstruction → 12C three-region
investigation → 12D unified citation/source inspector → 12E recent research +
library presentation → 12F responsive/accessibility → 12G screenshot regression
with the directive's tolerances (regions ±4px, padding/gaps ±2px, exact
font-size/weight/radius, exact theme mapping, zero overflow, ≤1% pixel diff with
documented masking, zero major structural differences).

12B will be the first code slice: discovery composition only (centered 768px
stage, prompt-first composer with pills + Options, honest recent-research
states), preserving `useIntelligentSearch`, `IntelligentSearchApi`, the plugin
distribution mirrors and all existing execution behavior.
