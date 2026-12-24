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

- Frontend library UI (save/open/rename/delete from the workspace), browser
  acceptance, export, collections/organization, cross-model continuation and
  revision comparison remain for the KIS-UX-06 frontend slice.
