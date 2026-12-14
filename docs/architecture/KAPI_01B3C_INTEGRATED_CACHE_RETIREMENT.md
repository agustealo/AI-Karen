# KAPI-01B.3C — Retire legacy integrated execution cache

Candidate, pinned main `3803abaa014961a092df59f536f77e02f8d82d44`. PRODUCTION_HOLD remains true.

## Evidence and scope

- #1568 Main Quality run 49266804786, backend job 151574537397,
  tracked census step 5 identified the existing import of integrated cache
  from optimization/integration_orchestrator.py and import of smart cache
  from orchestration/reasoning_preservation_layer.py. The core convergence
  test requires the integrated cache module path to remain.
- Read all 855 lines of smart_cache_manager.py at the pinned revision.
  The imported get_smart_cache_manager factory does not exist. Neither
  do the exact get_cached_response, cache_response, invalidate_by_context,
  get_cache_statistics or cleanup_expired_entries methods expected by
  integrated_cache_system.py. Do not restore these broken edges.
- The old dynamic wrappers intercept flow execution, decision methods and
  small-language-model methods, and can return cached values before
  original execution. Cache keys omit explicit scope and one truncates text
  to 100 characters. Warming calls analyze_intent with an empty context.
  All relevant execution-caching flags defaulted true.
- Canonical core/runtime/composition.py constructs CORTEX, RuntimePolicy
  and RuntimeDecisionPipeline; ChatRuntime consumes policy authorization.
  Targeted reads of composition, decision_pipeline, ChatRuntime,
  application_runtime, startup and router wiring found no references to
  the legacy integrated cache or optimization orchestrator. This is
  scoped source evidence, not exhaustive runtime reachability.

## Decision

Remove the dynamic wrappers, cache keys, warm-up calls, registration hooks,
cache lookup/mutation and smart-cache construction from the existing
integrated_cache_system.py. Preserve module path, configuration/metrics
shapes and public method names for migration, not operation. Activation
flags default false; any true activation flag is rejected, including on
singleton resolution. Integration, initialization, warming, invalidation
and optimization raise a stable explicit retired-interface error regardless
of later config mutation. Diagnostics explicitly report retired and no
execution or registered cache. No pass-through execution, fake success,
new registry, replacement cache, provider call or authorization grant.

This intentionally breaks attempts to use the retired wrapper; callers
must migrate to existing canonical runtime APIs rather than bypass policy.
Do not repair the unrelated broken imports in the legacy reasoning layer
or instantiate the legacy orchestrator to make it appear functional.
The orchestrator and reasoning layer are retained pending full caller
census and migration; other dependencies may also be broken.
The SmartCacheManager persistence quarantine is separate #1569 and is not
included or assumed merged here. Semantic reuse, direct tool authorization
and generic SQL/Redis cache disposition remain outstanding.

## Proof

Existing Main Quality runs test_integrated_cache_retirement.py, covering
six individual reactivation flags, post-construction config mutation,
no component interaction, explicit failure of initialization, effective
disabled diagnostics and no application imports. No actual runtime
integration certification; no files or persistent data deleted. Exact-head
CI and independent review pending. No acceptance gates weakened.
