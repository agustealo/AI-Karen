# KIS-UX-06 — Durable research library (backend authority, first slice)

Date: 2026-12-24. Baseline: `1b47cb143`. Scope: determine whether existing
authorities can hold a research investigation, and add the durable owner only
where they cannot. Production hold unchanged.

## Authority audit

- Conversations and chat runs store messages and receipts, not a research
  artifact: they cannot represent query/mode, immutable evidence revisions or an
  explicit save/restore contract, and restoring a "research investigation" from a
  chat transcript would be indirect and unverifiable.
- Search results today are ephemeral plugin output; only fetched articles can be
  stored as artifacts (`SearchArticleService`), which is body text, not the
  investigation (sources, citations, answer, provenance, revision).
- Therefore a dedicated tenant/owner-scoped investigation owner is justified.
  PostgreSQL remains the durable authority; Redis/browser state are not used.

## Implemented (backend)

- Migration `20261225010000_94_research_investigations.sql`:
  - `research_investigations` (id, tenant, owner, title, query, mode,
    current_revision, timestamps) with RLS forced on tenant and a
    `(id, tenant_id, owner_id)` scope key.
  - `research_investigation_revisions` (immutable evidence snapshot per
    revision, `snapshot_bytes` 1..262144, source/citation counts ≤200,
    degraded flag, provider/model), cascade from the investigation.
- `ResearchInvestigationRepository`: tenant-scoped create, list (title/query
  search, ≤50), get latest or explicit revision, updated-at-guarded rename,
  owner delete, revision-guarded refresh (`FOR UPDATE` + expected revision).
- `ResearchLibraryService`: snapshot sanitizer keeps only restorable evidence and
  provenance (http(s) sources/results/citations, bounded summary/answer,
  extracted data, diagnostics subset, provider/model/degraded); strips internal
  metadata (e.g. correlation ids); rejects non-evidence, oversized or over-count
  payloads; validates title/query/mode bounds; refuses default/dev tenants.
- HTTP ingress under the canonical plugins router
  (`/api/plugins/search/investigations`): create (201), list, get (revision
  optional), rename (expected_updated_at, 409 on conflict), delete (404 when
  absent), refresh as a new revision (expected_revision, 409 on conflict).
  Identity always comes from the authenticated principal, never the payload.

## Verification

- Unit: `pytest tests/services/search/test_research_library.py
  tests/api_routes/test_research_library_routes.py` → 15 passed (sanitization,
  bounds, scope, rename conflict, missing delete, revision semantics).
- Live PostgreSQL (local stack, migration applied):
  create 201 → list 200 (search filter, total 1) → get 200 (revision 1, sources
  1, answer present) → rename 200 → add revision 201 (current_revision 2) →
  get latest 200 (revision 2) → delete 200 → get 404 → list total 0.
- Isolation: a second authenticated user received 404 for get/patch/delete of
  the first owner's investigation and an empty list.
- Cleanup: test investigations and principals removed. Deleting an owner with
  owned investigations is FK-restricted by design (durable data protection).

## NOT_RUN

- Browser UI acceptance (save/open/rename/delete clicked in a real session):
  blocked by repeated renderer/daemon crashes on the heavy dev dashboard page
  (`no close frame received or sent`, `Runtime.evaluate` IPC timeouts) after the
  plugin recompile; deferred to KIS-UX-10. The same requests were proven at the
  transport layer through the same-origin BFF (below).
- Export, collections/organization, cross-model continuation and revision
  comparison remain for follow-up slices.

## Frontend slice (same release)

- Canonical UI (`extensions/plugins/intelligent-search/ui`, mirrored byte-identical
  into `plugin_repo/intelligent-search` and `free_plugins/essential/intelligent-search/ui`):
  - `lib/researchLibrary.ts`: pure helpers — bounded default titles, save payload
    built from the last completed request (never the draft form), restore that
    rebuilds the response from the snapshot plus investigation identity, marks
    `restored_from_library`/`restored_revision`, keeps `degraded` honest and falls
    back to `auto` for unknown modes.
  - `services/IntelligentSearchApi.ts`: list/save/get/rename/delete methods on the
    existing client (no second API layer, no competing search hook).
  - `hooks/useIntelligentSearch.ts`: `restoreInvestigation` installs the saved
    evidence as the visible workspace state (clears stale flags, cancels in-flight
    requests).
  - `components/ResearchLibrary.tsx`: search, empty/error/retry states, open,
    inline rename (updated-at guarded), delete; `IntelligentSearchPage.tsx` adds
    Library + Save-to-library affordances with a bounded save receipt.
- Verification: 6 new vitest (restore/degraded/unknown-mode/empty-snapshot/title
  bounds) + 55 existing intelligent-search contract tests + 9 UI source-authority
  backend tests passed; `tsc --noEmit` reports zero errors in touched files (the
  only 8 errors are pre-existing missing `@fullcalendar/*` in local node_modules,
  untouched by this slice).
- Live transport proof through the BFF (`http://127.0.0.1:8010/api/plugins/search/
  investigations`, bearer-auth ephemeral user): create 201 → list 200 → get 200 →
  rename 200 → revision 201 (current_revision 2) → delete 200. Test principal and
  rows cleaned afterwards.

