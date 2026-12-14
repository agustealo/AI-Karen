# KAPI-01A.2 — Semantic Schema Authority

Status: proposed contract policy and source trace; not V1 certification.
Source baseline: `1cd6a7bf6b9da7d9ccb7618ba71d28c3fd4235cd`. Production hold remains true.
Predecessor: PR #1558 (mounted route census); do not require its unmerged
implementation to import or render this document.

## Authority and identity

The owning domain defines its transport projections, while the canonical
application's generated OpenAPI document defines the published wire contract.
Do not add a second schema registry, parallel API runtime, or handwritten
OpenAPI document. Schema titles, Python class names, generated component keys,
operation IDs, and JSON field semantics are distinct identities. A repeated
display title is a review signal, not permission to merge models.

For new public contracts, use resource- and purpose-specific PascalCase names:
`<Resource><Purpose>Request`, `<Resource><Purpose>Response`,
`<Resource>ListResponse`, or `<Resource>Settings`. Prefer the smallest
unambiguous domain qualifier. Distinguish individual resources from aggregate
projections, read from write, and installation from tenant/user scope. Avoid
unqualified names such as Data, Result, Info, or Settings. Do not add version
suffixes to individual models unless a genuinely separate supported contract
requires one. Maintain documented snake_case for new wire fields; existing
camelCase, aliases, defaults and requiredness are compatibility constraints.

Reuse a model only when semantics, permission scope, lifecycle, validation,
requiredness, serialization and evolution obligations are equivalent.
Structural equality alone is insufficient. Different projections may share
domain primitives but must not duplicate durable authority.

## Source-traced candidate mappings

Paths below are computed from the pinned router prefixes and decorators;
reachability, route order, dependency enforcement and schema component keys
still require actual mounted evidence. Candidate names are not applied
renames. No existing SDK identifiers or wire fields change in this slice.

| Existing title | Python owner under api_routes/ | Source-declared operation | Candidate identity |
|---|---|---|---|
| CreateUserRequest | auth/auth.py:82 | POST /api/auth/create-user | AuthCreateUserRequest |
| CreateUserRequest | users/users.py:37 | POST /api/users | ManagedUserCreateRequest |
| UserResponse | auth/auth.py:91 | GET /api/auth/me; POST /api/auth/create-user | AuthUserResponse |
| UserResponse | users/users.py:53 | POST/GET /api/users; GET/PUT /api/users/{user_id} | ManagedUserResponse |
| ModelInfoResponse | models/model_orchestrator.py:80 | GET /api/models/info/{model_id:path} | ModelArtifactInfoResponse |
| ModelInfoResponse | models/organization.py:74 | GET /api/models/discovery/all; POST /api/models/discovery/filter (nested in ModelDiscoveryResponse) | ModelCatalogInfoResponse |
| NotificationSettings | models/providers.py:1540 | GET/PUT /api/providers/notifications/settings | ProviderNotificationSettings (blocked: persistence absent) |
| NotificationSettings | system/settings.py:33 | GET/PUT /api/settings/notifications (PUT request only) | WorkspaceNotificationSettings |
| ProviderHealthResponse | models/providers.py:1181 | GET /api/providers/{provider_id}/health/detailed | ProviderHealthDetailResponse |
| ProviderHealthResponse | shared/error_response.py:149 | GET /api/error-response/provider-health | ProviderHealthSummaryResponse |
| ToolListResponse | tools/tools.py:70 | GET /api/tools/ | ToolCatalogListResponse (provisional) |
| ToolListResponse | unresolved second displayed occurrence | Unknown | No candidate until exact component and operation traced |
| WhatsAppTrialInspectionRequest | channels/operator.py:55 | POST /api/channels/operator/whatsapp/connections/{connection_id}/trial-evidence | Retain existing operator contract |
| WhatsAppTrialEvidenceResponse | channels/operator.py:66 | Same operation | Retain existing operator contract |

The auth user projection includes username and required full_name; managed
user projection includes is_verified and updated_at, and nullable full_name.
The create contracts also differ in password/full_name constraints, roles
and tenant_id. Do not merge these merely because they use identity services.
The model artifact projection includes repository/revision/storage metadata;
catalog discovery has display/category/capability and operational metadata.
Detailed provider health is one provider; the troubleshooting health
projection aggregates providers. Workspace notification settings are
persisted per authenticated user; provider settings currently are not.

The WhatsApp operator evidence endpoint is a restricted historical receipt
inspection, not public external action execution. Preserve its no-store
behavior, strict validation and governed operator authorization. Do not
promote it by virtue of Swagger visibility.

## Additional source findings / separate repair queue

- KAPI-F014 (P1): models/providers.py:1601–1646 returns hardcoded notification
  defaults and echoes updates without durable writes. Do not represent it as
  saved settings or certify it as V1. Trace actual consumers and notification
  owner before choosing retirement or a real scoped persistence implementation.
- KAPI-F015 (P2): tools/tools.py:127 declares GET /{tool_name} before GET
  /categories (227), /metrics (250) and /health (299). With normal ordered
  Starlette matching these literal paths are shadowed by the dynamic route
  within the router. Confirm composed HTTP dispatch and consumer usage; repair
  separately with method-aware regression, including tool-name collisions.
  The predecessor's exact matcher census intentionally does not prove these
  overlapping literal/dynamic patterns absent.
- KAPI-F016 (P2): tools/tools.py:271 declares registration but returns an
  explicit unimplemented result. Do not make it a stable tool mutation;
  audit consumers and existing governed registry/ActionExecutionGate first.
- The second ToolListResponse title remains unresolved. Input/output variants,
  distinct component definitions or a different running build are hypotheses,
  not findings. Do not rename or delete based on the display list.

## Compatibility and promotion procedure

1. Pin revision, runtime dependency versions and configuration profile. Run
   the predecessor's mounted census in a disposable normally configured
   environment and obtain the actual OpenAPI document through the canonical
   factory. Record the SHA of the exact exported artifact and generator
   versions; do not publish internal inventories externally.
2. For every component, trace all request/response/nested uses, source owner,
   mounted method/path, operation ID, actual component key and callers
   (first-party, generated client, external, compatibility). Components may
   have separate input/output projections. Identify unknown consumers rather
   than claiming absence.
3. Classify operation visibility, stability, permissions, tenant scope,
   response/failure semantics and lifecycle. Unclassified operations remain
   provisional; public docs visibility is not an authorization decision.
4. Compare old/new OpenAPI artifacts, including component keys, transitive
   refs, operation IDs, requiredness, aliases, defaults, enums, nullable
   values, media types, security schemes and status codes. Test wire and
   semantic compatibility separately, including generated SDK imports.
5. A title-only improvement is allowed only after proof that the published
   component identifiers, operation IDs, field semantics and supported SDK
   interfaces are preserved. A Python class rename may change generated
   component IDs even when payloads are identical. Do not use a global
   post-processing rewrite to hide incompatible schemas. If an existing
   identity must change, keep its supported projection or use a deliberately
   versioned replacement and documented migration.
6. Publish a reviewed, deterministic public V1 baseline only after all
   security, route collision, behavioral, client and first-boot evidence gates.
   Enforce compatibility against that baseline in the existing CI authority.

## Evidence state and next eligible work

Source trace: five of six repeated display names resolved to different
definitions; one unresolved. Full component-to-operation-to-consumer
mapping, exact component keys, deployed revision parity and runtime security
are not yet proven. No schema changes, API exposure, runtime changes,
dependency additions, or production activation are included here.

PR #1558 remains the predecessor. Once its exact-head acceptance and
independent review permit merge, capture the full mounted inventory and
OpenAPI artifact using the canonical factory. Extend diagnostics for route
shadowing and explicit semantic classification as needed; do not create
another registry. Address F014/F015/F016 and the earlier security findings
in separate reviewable slices before V1 promotion.
