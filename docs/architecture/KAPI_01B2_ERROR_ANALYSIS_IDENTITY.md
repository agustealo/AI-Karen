# KAPI-01B.2 — Authenticated error analysis and cache isolation

Candidate, base `56ece3a3694c7a1733efb7e181d574e74d22d0c5`. PRODUCTION_HOLD remains true.

## Source findings and decision

- KAPI-F003: the HTTP analysis route merged arbitrary client user_context
  over the authenticated actor/tenant and supplied it to service audit.
  Keep the field accepted for compatibility but ignore it entirely. Pass
  only the existing dependency's actor/tenant after checking identity.
  Reported provider/error information is diagnostic input, not authority.
- KAPI-F007: route dictionary and global service response cache reused
  error responses without actor/tenant scope; both omitted relevant inputs.
  Route cache hits bypassed generation audit. Since classification is
  deterministic and AI analysis retired, remove both response cache
  paths from ErrorResponseService and HTTP ingress rather than introduce
  another cache. Preserve generic cache utilities for other callers pending
  a separate census. Existing provider health cache remains its own owner.
- KAPI-F008: remove raw error fallback logging and raw technical details.
  HTTP analysis failure returns safe 503 instead of a fabricated successful
  analysis. HTTP analysis and transport middleware suppress installation-wide
  provider health enrichment; internal service callers keep the existing
  default. Reported provider name is not emitted into the generation audit
  when private provider diagnostics are disabled.
- The old global cache maintenance endpoints retain their paths and legacy
  response-cache statistics (zero/disabled because analysis does not cache).
  Existing provider health clear/stats now require platform super-admin plus
  canonical runtime manage/read permissions, before calling the monitor.
  This is not a global provider-health endpoint security certification.

## Evidence and limits

Actual FastAPI router + real deterministic service, mocked session dependency
and audit/provider boundaries. Tests require per-request actor/tenant audit,
no client authority, no cache hits or provider lookup, missing identity
denial, private error non-disclosure, safe failure and platform-only cache
maintenance. Existing Main Quality Gate runs the new fixture. No schema
identifiers removed. Explicit behavior changes: deprecated user_context
ignored, cached always false, provider_health/technical_details null for
analysis, non-success on service failure, cache maintenance restricted.
The full caller census, signed-in HTTP journey, actual audit sink and other
cache owners remain unverified. Aggregate provider-health read contract,
rate-limit configuration, middleware correlation identity, and direct tool
execution context require separate audit. No public V1 certification.
Exact-head CI/review pending.

CI recovery: initial mounted router test collection failed because quality.txt
omitted the already declared production dependency slowapi. Add that dependency
to the existing focused quality requirements; no test or threshold removed.
Reconciled onto main after #1563 merged at 3803abaa014961a092df59f536f77e02f8d82d44. Fresh CI/review required.
