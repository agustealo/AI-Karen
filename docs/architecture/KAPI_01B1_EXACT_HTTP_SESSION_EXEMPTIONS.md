# KAPI-01B.1 — Exact HTTP session exemptions

Status: candidate. Base: `56ece3a3694c7a1733efb7e181d574e74d22d0c5`. PRODUCTION_HOLD remains true.

KAPI-F002: SecureAuthMiddleware.is_public_endpoint used startswith on
health, metrics, auth, public and ws prefixes. Canonical router middleware
independently exempted health and metrics prefixes. Both now consult one
exact method/path policy; current-user resolution passes the actual method.
No new registry or bypass mode.

Preserve first-run GET/setup POST, login/refresh POST, auth health GET,
session-validation GET (still requires authenticated dependency), public
information/provider/plugin GET, liveness/readiness, docs and metrics GET.
Retain exact GET /api/health compatibility pending active-probe exposure
and caller review. Remove unmounted legacy register/forgot/reset names
and generic /ws prefix. ALLOW_PUBLIC_COPILOT no longer bypasses user
session admission; mounted Copilot and conversation execution require
identity. WebSocket handshakes keep their existing distinct auth path.
Native webhook and pairing callbacks retain exact method/UUID predicates
and their existing host-side signature/token gates.

Remaining: exact public read endpoints (including OpenAPI in production,
metrics, overall health and provider inventory) need exposure/cost review.
Development bypass, duplicate auth calls, tenant isolation, rate limits,
and error-analysis identity/cache issues remain separate slices.
No claim of full exploit or exhaustive consumer mapping.

Existing Main Quality Gate runs test_public_readiness_auth_boundary.py.
Preserve readiness tests; add method/path and actual canonical middleware
dispatch tests with controlled rejecting authentication. Update native
webhook test double signature without changing webhook assertions.
Exact-head CI, independent review, first-boot and signed-in local proof
remain required. No gate weakened.

Independent review follow-up: preserve credential-free CORS preflights only
when actual inner CORSMiddleware is installed and the request has its
preflight headers. CORS terminates the request, not an OPTIONS handler.
No anonymous action authorization is granted. Regression covers allowed
and denied origins, ordinary OPTIONS and protected POST, including no-CORS
composition. Update durable-session and personal pairing fixture signatures
without weakening existing session assertions.
