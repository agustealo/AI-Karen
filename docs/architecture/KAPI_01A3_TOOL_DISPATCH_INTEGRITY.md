# KAPI-01A.3 — Tool dispatch integrity

Candidate based on `1cd6a7bf6b9da7d9ccb7618ba71d28c3fd4235cd`. PRODUCTION_HOLD stays true.
Reconciled onto main at 9a55374d37e65b0faafebb1b4bc3c513faf02cfe after #1558 merged. Both mounted-census and tool-dispatch test gates are retained. Schema policy draft #1559 remains separate.

## Findings and scoped repair

- GET /api/tools/{tool_name} preceded /categories, /metrics and /health.
  Restore the intended static dispatch order. The built-in registry names
  (web_search, http_client, filesystem, text_processing, data_analysis,
  system_resources) do not collide, but custom registry names are unrestricted.
  Preserve explicit detail lookup for all names via additive
  GET /api/tools/{tool_name}/info. Existing nonreserved detail URLs stay.
- Catalog/detail previously accessed nonexistent ToolService.tools and
  swallowed failures as missing tools. Reuse list_tools, get_tool_metadata
  and get_tool_schema, including real status and metadata. Categories use
  actual registry metadata; no tool execution or availability qualification.
- Metrics called nonexistent get_metrics. The existing get_service_stats
  provides counters but does not provide the complete legacy history
  projection. Return a truthful 503 for the complete metrics contract
  rather than fake histories or silently weaken the response schema.
  Full metrics convergence remains outstanding; this is a fail-closed
  unavailable contract, not a new telemetry store.
- Newly reachable process-wide metrics/health require the existing
  ADMIN_RUNTIME_READ permission and platform super-admin role. Tenant-local
  admins cannot inspect process-wide state. No raw error detail from health
  is returned. Health uses the real service status; broader health semantics
  and internal logging remain separate work.
- No change to execution, registration mutation, global auth middleware or
  schema component names. Existing legacy tool schema endpoint also references
  ToolService.tools; audit separately alongside governed tool schema semantics
  rather than expanding this slice into a second tool runtime.
- Source search for /api/tools/categories, /metrics, /health and /api/tools/
  returned no indexed results; this does NOT establish consumer absence.
  The six built-in names were individually checked against production
  factory metadata. External/custom consumers and full mounted app still
  need evidence.

## Executable proof

`PYTHONPATH=src pytest tests/architecture/test_tool_route_dispatch.py -q`

Explicitly wired into existing Main Quality Gate runtime dependencies.
Fixtures mount the real router at its canonical prefix and use an actual
ToolService/ToolRegistry with inert test tools, while overriding session
identity and built-in bootstrap. Tests exercise literal precedence, existing
detail/list behavior, reserved-name detail lookup, anonymous/tenant-admin
denial before service resolution, platform health, truthful metrics refusal
and safe errors. This is not signed-in production proof. Full census,
exact-head CI, independent review and consumer compatibility remain pending.
