# AI Karen Engine API Routes

`api_routes/` now follows a grouped public-domain layout instead of a flat route graveyard.

## Layout

```text
api_routes/
├── admin/
├── agents/
├── auth/
├── automation/
├── chat/
├── cognition/
├── content/
├── extensions/
├── knowledge/
├── memory/
├── models/
├── monitoring/
├── optimization/
├── plugins/
├── public/
├── shared/
├── system/
├── tools/
├── training/
└── users/
```

## Notes

- Route modules are thin API surfaces that delegate to services, core systems, and helpers.
- Shared schemas and middleware live under `shared/`.
- `ai_karen_engine.app:create_app` composes the canonical application. `server/routers.py` explicitly mounts core, conditional and optional routers; `server/admin_endpoints.py` mounts the administrative group. The factory also mounts operational probes, metrics and unavailable-capability compatibility routes. A file's existence does not make its routes reachable.
- Register a route group once. Admin training (including its nested verification-review routes) belongs to the administrative group, not both groups.
- Run the read-only mounted-contract census in a disposable, normally configured runtime: `python -m ai_karen_engine.server.route_inventory`. Use `--check` to fail on detected route collisions, duplicate operation IDs, or unexpanded routing boundaries. It does not start the ASGI lifespan or certify authorization. Keep deferred route wiring disabled. Format v2 includes deterministic OpenAPI and component/reference-closure SHA-256 digests, reverse schema-to-mounted-operation lineage, and unresolved-reference evidence. Fingerprints detect change, not semantic compatibility; unknown consumer and definition-owner evidence remains explicit.

## Migration Rule

When adding a route:

1. Put it in the owning domain package.
2. Reuse an existing authority module when the surface overlaps.
3. Keep public endpoint definitions out of support-only modules.

For private observed OpenAPI candidate capture and integrity verification, see [KAPI-01A.5](../../../docs/architecture/KAPI_01A5_OPENAPI_BASELINE.md). Candidate evidence is not a stable release contract.
