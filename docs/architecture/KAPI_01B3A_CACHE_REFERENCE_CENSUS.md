# KAPI-01B.3A — Cache reference and ownership census

Status: source investigation and executable reference capture; no retirement
approval. Base: `3803abaa014961a092df59f536f77e02f8d82d44`. PRODUCTION_HOLD remains true.

## Evidence limits

GitHub connector reports repository code search not indexed. Both connector
search and REST code search returned zero for known symbols. Local container
cannot resolve github.com, so a full checkout scan could not be executed here.
Do not infer absence from those queries. Targeted pinned source inspection
supports the following observations, not exhaustive reachability.

## Owner inventory and hazards

| Owner | Verified source relationship / behavior | Disposition |
|---|---|---|
| services/cache.py: TokenValidationCache | Process-local token key truncated to 16 hex characters; TTL-cached validation result. Canonical auth/auth_middleware.py contains no reference to this cache in the pinned source. | Unresolved callers; never treat cached validation as session authority |
| services/cache.py: IntelligentResponseCache | services/error_response_service.py imports get_response_cache and uses it; removal candidate #1565 is not merged | Active source dependency; reconcile after #1565 and check remaining callers |
| services/cache.py: ProviderHealthCache | Lowercased provider-name key, separate from core/model_runtime/provider_health_monitor.py | Unresolved callers; do not create competing provider health authority |
| services/cache.py: RequestDeduplicator | Hashes args/kwargs using MD5 and default=str, not callable or explicit identity; awaits existing task while holding lock; TTL field not enforced in pending lifecycle | Unresolved callers; do not activate; review cancellation and task cleanup if retained |
| services/caching/database_query_cache_service.py | Constructor calls get_cache_service; SQL fingerprint lowercases all SQL including literals, collapses whitespace, truncates digest, has no explicit identity dimension | Verified dependency edge, not runtime reachability; do not use for authorization-sensitive queries |
| services/caching/production_cache_service.py | Redis and process-local cache; named namespaces include user_sessions and api_responses; tag invalidation and clear namespace operations | Verified import from database query cache and package exports; audit actual callers/tenant scope and cross-process invalidation |
| services/caching/__init__.py | Re-exports both production and query cache factories/classes | Compatibility surface; export is not proof of invocation |
| services/database/cache/integrated_cache_system.py | Constructor calls get_smart_cache_manager; wraps legacy flow/decision/SLM methods and caches outputs | Verified dependency edge; execution wiring unproven |
| services/database/cache/smart_cache_manager.py | Context/similarity response reuse; save/load smart_cache.pkl using pickle.dump/load | Dangerous deserialization if untrusted file can reach loader; lifecycle and file trust unproven; do not run loader or delete data |
| server/enhanced_error_middleware.py | Error fallback key derived from prompt via hash; optional cached response/AG-UI payload; create_enhanced_error_middleware factory | Runtime wiring unproven; do not activate; inspect all callers and fallback truth contract |
| services/tooling/tool_service.py | Mounted direct tool execution caller; scoped deterministic cache repair candidate #1567 | Reachable path, independent repair pending |

Additional targeted reads: server/application_runtime.py, server/startup.py,
server/optimized_startup.py, server/performance.py, server/app.py,
server/security.py, server/token_manager.py, middleware/production_monitoring_middleware.py,
core/services/container.py, core/services/service_registry.py,
services/database/repositories/base.py, database_optimization_service.py,
operations_service.py and database_connection_manager.py. No references to
the named generic cache factories were established in those reads. Startup
does reference model registry cache synchronization, a different owner.
Do not equate database connection manager singleton reuse with private
query result caching.

## Reproducible census

```sh
bash scripts/ci/kapi_cache_reference_census.sh HEAD
```

Existing Main Quality Gate captures lexical references in the checked-out
committed tree (CI checkout may be a PR merge commit; report actual SHA).
Git itself reads tracked blobs, including tests, docs and config. Only
file paths, line numbers and selected matched identifiers are printed, not
whole source lines or cached content. No dynamic code is imported.
A known-symbol fixture verified the underlying git grep flags locally.
Full checkout execution and independent review pending.

The report is candidate evidence, not an import graph, runtime reachability
proof or deletion list. It can miss dynamic/reflection-based references,
renamed aliases beyond their declaration, generated or external callers,
submodules and nontracked files. Definitions, imports, calls, docs and
tests must be distinguished in review. No changes to runtime caches or
persistent data in this slice.

## Promotion / deletion gates

1. Review the exact-revision census and trace each reference to its owner,
   startup/configuration wiring, API/worker caller, tests and compatibility.
2. Prove no private cache bypasses PostgreSQL durable auth or RuntimePolicy;
   distinguish cached computation from action execution and identity.
3. Consolidate or quarantine verified duplicate paths only after owner and
   caller evidence. Preserve migrations, recovery, session and audit data.
4. For the pickle loader, establish reachability and file authority first;
   never deserialize unknown evidence. If active, replace with a validated
   non-executable format and an authorized migration/recovery plan.
5. Require regression, exact-head CI, independent review and local live proof
   where necessary. No deletion authorization is implied by this inventory.

## Owner decision: clean first release, not pre-release compatibility

2026-12-14: owner explicitly rejects legacy compatibility as a reason to
retain obsolete development interfaces. AGENTS.md now defines the V1 rule.
#1570's retired-interface adapter is held as draft and must be replaced by
actual source retirement, not merged as a final V1 implementation.

Additional pinned-source finding: api_routes/optimization/integration.py
imports the legacy OptimizationIntegrationOrchestrator and defines
/api/optimization status, initialize, config, model, cache, performance,
reasoning and shutdown endpoints. The canonical server/routers.py and
server/application_runtime.py contain no reference to this router. This
establishes a declared, not confirmed mounted, surface. The router has
no explicit RBAC dependency for its configuration/reset/initialization
operations; do not activate it. config_assets/optimization_config.json also
requests legacy warming and reasoning hooks. Do not delete this config
until remaining consumers of the configuration manager are classified.

Expand the existing tracked census to include the full legacy execution
chain, API paths, exported names, settings and actual frontend/deployment
references. Review results before deleting. The old architecture test
asserting the integrated-cache file exists must be replaced by stronger
canonical-owner and obsolete-path absence assertions when retirement is
implemented. No weakening of security or acceptance coverage.

This supersedes the earlier assumption that every old interface needs a
compatibility shell. No legacy source or persistent data removed in this
census update. Fresh exact-head CI and review required.
