# KAPI-01A — mounted API authority and contract census

Status: implementation candidate; **not certified**. Base: `1cd6a7bf6b9da7d9ccb7618ba71d28c3fd4235cd`.
PRODUCTION_HOLD remains true.

## Evidence and decisions

- `app:create_app` calls both `wire_routers` and `register_admin_endpoints`.
  Both registered the same admin-training router at `/api`. Remove the
  redundant core entry; keep the administrative registration and route-level
  permissions intact. The admin group remains available in deferred dev
  wiring, as before. No public URL, schema identifier, or authorization
  policy is intentionally changed.
- The user reported repeated Swagger display titles: CreateUserRequest,
  UserResponse, NotificationSettings, ProviderHealthResponse,
  ModelInfoResponse and ToolListResponse. The first four have distinct model
  definitions in auth/auth.py vs users/users.py, models/providers.py vs
  system/settings.py, and models/providers.py vs shared/error_response.py.
  ModelInfoResponse is also distinct: repository/artifact metadata in
  models/model_orchestrator.py versus catalog metadata in models/organization.py.
  ToolListResponse remains unresolved. Do not merge or rename based on titles
  alone; complete component-to-operation tracing.
- A diagnostic reads actual mounted HTTP and WebSocket routes before OpenAPI
  collapses duplicate paths. It inventories operation IDs, schema component
  IDs, transitively referenced components, repeated display titles, matcher-equivalent
  collisions, hidden routes and unexpanded mount boundaries.
- The census is an observation of one fully wired factory/configuration,
  not proof of route security or a complete caller census. It deliberately
  refuses deferred wiring and does not run lifespan. Unknown routing
  boundaries are reported, not silently omitted. No second route registry.
- Existing Main Quality Gate runs
  `tests/architecture/test_application_lifecycle_authority.py`.
  Keep the registration-ownership regression there. Move the synthetic
  FastAPI fixtures to test_api_route_inventory.py, explicitly executed by
  Main Quality Gate after installing quality/runtime dependencies. The first
  candidate failed Context Authority because that focused job has no FastAPI;
  keep its dependency-free contract intact and do not skip the new tests.
- Independent review identified the existing training registration regression
  still expecting a core mount. Update it to compose core/admin groups and
  require exactly one matching mount for every training route/method with
  identical endpoint, response model and dependency calls. This configured
  runtime regression still requires execution.
- No new dependencies, v1 routes, production settings or deployment changes.
  FastAPI route traversal follows the existing flattened-route dependency
  contract; framework changes that introduce unknown route entries must
  surface as incomplete census rather than appear successful.

## Reproduction / remaining gates

In a disposable normally configured environment with the pinned runtime
dependencies and deferred routing disabled:

```sh
PYTHONPATH=src python -m ai_karen_engine.server.route_inventory > route-inventory.json
PYTHONPATH=src python -m ai_karen_engine.server.route_inventory --check
PYTHONPATH=src pytest tests/architecture/test_application_lifecycle_authority.py tests/architecture/test_api_route_inventory.py -q
PYTHONPATH=src pytest tests/services/admin/test_admin_training_control_service.py -q
```

Do not publish internal route inventories to the public API. Inspect actual
schema keys, operation references, auth exemptions, route-level dependencies
and consumers before naming or classifying v1 contracts. Compare runtime
profiles and resolve remaining collisions before making the full-app census
a required CI gate. Exact-head CI, independent review, live census, signed-in
authorization regression and production first-boot evidence are pending.
No deployment, merge or certification authorized by this entry.


## KAPI-01A.4 follow-up

See [Schema lineage and contract fingerprints](KAPI_01A4_SCHEMA_LINEAGE.md).
PR #1558 merged at `9a55374d37e65b0faafebb1b4bc3c513faf02cfe` after
exact-head Main Quality, First-Boot, Context Authority and DEV_FAST passed
and Codex review completed without findings. Full configured census remains
an outstanding evidence gate, not implied by merge.
