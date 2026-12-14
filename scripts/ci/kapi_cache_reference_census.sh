#!/usr/bin/env bash
# Non-certifying, tracked-source reference census. No module imports or
# runtime startup. Print only known symbol matches, not source line contents.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
revision="$(git -C "$root" rev-parse --verify "${1:-HEAD}^{commit}")"

# Include factory aliases, module names and known classes; search the full
# committed tree (including compatibility wrappers, tests, docs and config).
pattern='TokenValidationCache|IntelligentResponseCache|RequestDeduplicator|ProviderHealthCache|MemoryCache|get_token_cache|get_response_cache|get_provider_cache|get_request_deduplicator|cleanup_all_caches|get_all_cache_stats|DatabaseQueryCacheService|CacheService|QueryCacheConfig|get_db_cache_service|reset_db_cache_service|get_cache_service|reset_cache_service|cached_query|database_query_cache_service|production_cache_service|SmartCacheManager|IntegratedCacheSystem|get_smart_cache_manager|get_integrated_cache_system|initialize_integrated_cache_system|smart_cache_manager|integrated_cache_system|smart_cache.pkl|EnhancedErrorMiddleware|EnhancedErrorHandler|create_enhanced_error_middleware|enhanced_error_middleware|error_cache|cacheable_local_compute|execution_cache|_generate_cache_key|_get_cached_result|_cache_result'
printf 'KAPI-01B.3A tracked-source reference candidates; revision=%s\n' "$revision"
# A known owner exists at the audited revisions. Exit 1/no matches is not
# accepted as proof of absence. Git failures propagate.
git -C "$root" grep -I -n -o -w -E --no-color --no-textconv \
  -e "$pattern" "$revision" --
printf '%s\n' 'Static lexical references only; imports, definitions, tests and docs are not runtime reachability. Review dynamic references and lifecycle separately.'
