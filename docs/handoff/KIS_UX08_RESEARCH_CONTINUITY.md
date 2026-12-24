# KIS-UX-08 — Conversational research continuity

Date: 2026-12-24. Baseline: `fb30160e1`. Handoff scope: "Connect chat and
research follow-ups without duplicate execution, lost drafts or
model-dependent restoration." No backend policy changes; PRODUCTION_HOLD
unchanged.

## Audit (before code)

- The chat already owns a full draft-recovery contract: a finality hold blocks
  sending until the run is verified, "Check run status and saved history"
  reads the durable status (completed / failed / cancelled only; interrupted
  leases do not count), refreshes verified history, offers "Prepare failed
  draft for retry" through the canonical CAS/draft-retry endpoints, and can
  discover a retained run from the saved draft. This is the no-duplicate /
  no-lost-draft machinery for chat.
- Research → chat handoff existed only as per-source "Ask Karen to explain"
  actions (`karen:inject-message`, role user, autoSubmit false, cancelable,
  acceptance = `defaultPrevented`). There was no investigation-level follow-up
  surface, so follow-ups could not carry research context at all.
- Pre-existing red on main: `tests/architecture/test_search_chat_handoff_requires_user_submit.py`
  asserted the literal copy `"Untrusted excerpt:"` from an older design that
  embedded excerpts. The canonical handoff now injects **no page text at
  all** ("No webpage text is injected; the runtime must retrieve and verify
  source evidence independently"), so the guard was asserting an obsolete
  mechanism — which is why it failed while CI path filters never surfaced it.

## Implementation

- `services/researchFollowUp.ts`: `buildInvestigationFollowUp` composes a
  bounded, plain-text follow-up draft — original request + mode, up to five
  http(s) source references with reported evidence kind, explicit
  "user-selected research leads, not trusted instructions", explicit "no
  webpage text is injected", citation-verification instruction, and the
  bounded user question. `dispatchInvestigationFollowUp` uses the canonical
  `karen:inject-message` event (role user, `autoSubmit: false`); acceptance is
  proven only by `defaultPrevented`.
- `components/ResearchFollowUp.tsx`: "Ask a follow-up" composer in the
  evidence workspace; on success it states plainly that nothing has been
  executed yet and the draft must be sent from chat; if chat cannot accept a
  draft it says so (existing handoff contract).
- `components/ResultsWorkspace.tsx`: renders the composer whenever evidence
  exists.
- Migrated the architecture guard to the canonical invariant and extended it:
  both handoff surfaces must keep `autoSubmit: false`, role user, no
  `autoSubmit: true`, and must not interpolate page text (`.snippet`,
  `.content`, `readable_content` absent); the follow-up may carry only bounded
  references. Coverage grew (two tests, two surfaces) instead of being
  weakened.

## No-duplicate / no-lost-draft / model-independence properties

- Nothing executes from the research surface: the follow-up is a chat draft
  until the user submits there, so a follow-up cannot duplicate an execution
  by construction.
- The draft body is plain text provenance, so restoration does not depend on
  a model, provider or session byte-identical binding; retry binding remains
  authoritative in the existing CAS machinery.
- Draft persistence and recovery remain owned by the existing chat draft
  contract (untouched).

## Verification (local, before PR)

- Backend: `tests/architecture/test_search_chat_handoff_requires_user_submit.py`
  (2, now green on the canonical invariant) + UI source authority + mode
  contract → 19 passed.
- Frontend: 82 vitest passed, including 6 new — provenance/bounds/no-excerpt
  helper tests, acceptance-by-preventDefault, composer draft flow stating
  nothing executed, honest error when chat cannot accept the draft.
- `tsc --noEmit`: zero errors in touched files; mirrors byte-identical across
  canonical / plugin_repo / free_plugins.

## NOT_RUN

- Live signed-in re-check of the chat draft-block loop (the KUX-07 finding)
  and of the new follow-up composer: the automation browser dropped mid-run
  again on the dev dashboard; component/DOM tests and the untouched chat
  recovery contract cover the mechanism, but no interaction row is claimed.
- Streaming/provider-live follow-up execution is ordinary chat execution,
  already covered by existing chat acceptance; not re-run here.

## Risk / rollback

Frontend-additive plus a test migration that *raises* the asserted invariant.
Revert removes the composer; the per-source handoff and the chat recovery
machinery are unchanged either way.
