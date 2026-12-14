# KAPI-01B.3 — Tool result cache authority

Candidate, base `56ece3a3694c7a1733efb7e181d574e74d22d0c5`. PRODUCTION_HOLD remains true.

Reachable direct tool HTTP ingress supplied identity only inside user_context,
while ToolService cache identity used the separate unset actor/session fields.
It also accepted arbitrary client context and checked cache before availability
and workflow admission. All ordinary successful tools were cache eligible,
including side-effectful or rate-limited tools. These are source defects,
not proven cross-tenant disclosure.

Reuse ToolService's existing cache only for implementations explicitly marked
both workflow_local_compute and cacheable_local_compute (deterministic,
side-effect-free reuse), with no auth requirement or rate limit, complete actor/tenant/
session, no conflicting context identity, and non-governed execution.
Check actual implementation/status first. Hash canonical JSON with all context
and parameters plus implementation/version. Do not conflate non-JSON types with JSON keys. Bound entries and serialized sizes;
use monotonic expiration, detached result copies and invalidate on registry
mutation or explicit clear, including in-flight writes. This is process-local,
not an authorization decision, persistent store or exactly-once mechanism.
Direct HTTP execution derives identity from existing dependencies, ignores
legacy client context, and has no verified session binding so is uncached.
No new policy or action admission authority; direct execution authorization
and service rate enforcement still need separate review.

Regression: preserve governed cache-bypass assertion using explicitly eligible
fixture, add scoped reuse, mutation, capacity, disabled/replaced implementation,
nonlocal/rate-limited exclusion, in-flight invalidation and actual mounted
HTTP identity tests. Existing Main Quality gate runs both files. No full
signed-in runtime evidence yet.

Other candidates found in services/cache.py (generic deduplicator lacks
function/scope identity and awaits under lock; legacy token/response caches),
production_cache_service.py, database_query_cache_service.py and legacy
database/cache smart/integrated modules (similarity reuse, pickle storage).
Their live callers and lifecycle are not established; do not activate or
delete them based on a filename. Separate caller census is required.
Only the existing deterministic text processing implementation opts into the
new metadata eligibility flag; other local-compute tools remain uncached.
No new caching dependency or store. Existing persona isolation and governed
execution contracts retained. Exact-head CI and independent review pending.

Independent review/CI recovery: existing direct-live-capability and search
admission fixtures used old cache helper signatures. Use an explicitly
eligible real text tool and vary actor, tenant and session independently.
Seed a legacy entry with the new storage helper and verify search remains
ineligible; retain denial and no-acquisition assertions. No gates weakened.
