# KAPI-01A.4 — Schema lineage and contract fingerprints

Status: implementation candidate, not V1 certification.
Base: `9a55374d37e65b0faafebb1b4bc3c513faf02cfe`. Production hold remains true.

## Scope and authority

Extend the merged `server/route_inventory.py` diagnostic rather than create
another registry. The canonical app's generated OpenAPI remains the input.
Format 2 is additive to existing report keys. Hash canonical JSON using
SHA-256, sorted keys, compact separators, UTF-8 and no non-finite numbers.
The full document hash is a canonical serialization fingerprint, not raw
export byte identity. Component and operation hashes include a transitive
local reference closure separately from the direct digest. Preserve arrays,
descriptions, examples and defaults in the hash; do not claim semantic
equivalence. Never print schema example values or full document bodies.
Hashes are change detectors, not signatures, redaction guarantees or proof
of authorization. Internal reports must stay private.

Operation digests include path-level parameter definitions, inherited
security requirements and named security scheme definitions, and effective
server declarations. Reverse lineage records component IDs, titles,
mounted operation/handler and request/response/parameter/callback roles.
A handler consuming a component does not prove it owns the model definition.
Unknown definition owners and client evidence are marked not_assessed.
Unreferenced components are not proof of dead code. Reference traversal is
cycle-safe, local-pointer only and does not fetch external resources.
Unresolved pointers, external/anchor references and missing named schemes
are surfaced and cause strict check failure. The existing generic $ref
walker is conservative and may include literal $ref-shaped example data;
review such findings rather than treating this as a full JSON Schema
validator. OpenAPI path-item references, webhooks, callback dispatch,
arbitrary route overlap and external consumers still require separate audit.
Do not treat fingerprint equality as equivalent runtime behavior.

## Verified source consumer trace (not runtime acceptance)

Pinned source under src/ui_launchers/Karen-AI-Theme/src/:

| Consumer | Method and target | Evidence |
|---|---|---|
| components/account/AccountPage.tsx:215,321,351 | GET /api/auth/me | direct apiClient invocation; Auth UserResponse |
| components/settings/NotificationSettings.tsx:42,183,260 | GET/PUT /api/settings/notifications | shared constant and call sites; workspace NotificationSettings |
| components/settings/WhatsAppCloudTrialEvidence.tsx:113–114 | POST /api/channels/operator/whatsapp/connections/{connection_id}/trial-evidence | constructed URL and call; trial request/response |
| app/api/models/[[...path]]/route.ts:10–36 | GET/PUT/POST model prefix proxy | transport forwarding only; not proof of individual model schema usage |
| app/api/settings/[[...path]]/route.ts:10–38 | GET/PUT/POST settings prefix proxy | transport forwarding only |
| components/settings/ModelDownloads.tsx:347–357,596–605 | model download policy, channels, jobs, installed, discovery, recommendations, storage, telemetry | direct source consumer of related operations; not evidence of ModelInfoResponse artifact/detail or organization discovery-all usage |

The other displayed repeated schemas have incomplete client mapping.
ToolListResponse second occurrence remains unresolved. No generated SDK
inventory or external caller telemetry established. No inference of
consumer absence from search results. Use source tracing and authenticated
runtime journeys before retirement or renaming.

## Evidence / next gates

```sh
PYTHONPATH=src pytest tests/architecture/test_api_route_inventory.py -q
PYTHONPATH=src python -m ai_karen_engine.server.route_inventory > route-inventory.json
PYTHONPATH=src python -m ai_karen_engine.server.route_inventory --check
```

The existing Main Quality Gate already runs the test file; no workflow
modification or new dependency. New tests exercise nested request/response
lineage, unused components, stable hashes, transitive changes, sensitive
example non-disclosure, cyclic and escaped local references, missing/external
refs, inherited security and path parameters. Exact-head execution and
independent review pending. Full mounted OpenAPI export, complete source
and external consumer evidence, compatibility diff rules, runtime security
and public V1 baseline still outstanding. No schema identifiers, route
handlers, permissions or deployment settings intentionally changed.
