# Telegram Bot Channel: operational readiness and release gates

Status: **installed transport; not certified live**. The generic plugin runtime intentionally
keeps communication channel packages disabled. A communication installation is not an
independently mountable frontend plugin or an active tenant connection.

## Source of truth

| Responsibility | Existing canonical owner |
| --- | --- |
| Transport manifest and native Bot API protocol | `src/ai_karen_engine/extensions/plugins/telegram-bot/` |
| Installed channel eligibility | `PluginKernel.get_channel_activation_manifest` |
| Host dependency composition | `services/channels/host.py` |
| Host configuration | `config/channels.py` |
| Tenant activation/revision fencing | `services/channels/activation.py` |
| Native webhook authentication and identity linking | `services/channels/ingress.py` and `linking.py` |
| Identity Vault secrets and audited resolution | `services/identity_vault/credential_vault_service.py` |
| Durable inbox/outbox and RLS | `persistence/repositories/channel_repository.py` |
| Chat execution, policy and model selection | Canonical `ChatRuntime` and `RuntimePolicy` |
| Operator/frontend projection | `extensions/platform/core/manager.py`, `plugin_host/registry.tsx`, `PluginOverviewPage.tsx` |

## Interpreting Plugin Overview

The Telegram manifest declares `provides_ui=false` and a
`communication_channel.transport=telegram-bot`. The backend installation must
not be interpreted as a separately installed React UI package. The frontend
must display no embedded UI required and must not propose Retry Registration,
UI Unmounted, Remove UI, or generic Enable as the way to activate Telegram.

A backend lifecycle status of `disabled` is expected for the generic extension
registration. **It does not prove that any tenant connection is configured,
connected, or authorized.** Tenant connection health must come from the
Channel Gateway's persisted connection and host readiness evidence, not from a
local React component or a synthetic green status.

## Host activation requirements

Operator-controlled config uses `KAREN_CHANNEL_HOST_ENABLED`,
`KAREN_CHANNEL_HOST_INSTALLATIONS_JSON`, and
`KAREN_CHANNEL_SERVICE_PRINCIPAL_ID`. The Telegram installation must declare
the two required Vault types `bot_token` and `webhook_secret`; enabled host
configuration missing an installation or audit actor fails startup. The existing
`ChannelHostSettings.validate` owns validation and bounded transport budgets.

The operator must establish a real Telegram bot and register a public HTTPS
webhook that maps to Karen's governed
`POST /api/channels/webhooks/{tenant_id}/{connection_id}` endpoint, with Telegram's
`X-Telegram-Bot-Api-Secret-Token` matching the Vault-governed signing secret.
Neither manifest discovery nor backend host startup automatically registers
Telegram's remote webhook. Do not claim this occurred without provider evidence.

Provision a disabled, tenant-scoped channel connection with a canonical Vault
credential handle. A verified authenticated Karen principal must complete the
one-use native sender proof before ordinary Telegram text can reach ChatRuntime.
An authorized administrator must activate the connection through
`ChannelActivationService`, with fresh identity, RBAC, RuntimePolicy,
ActionExecutionGate and connection revision CAS. Persisted enabled state alone
must never auto-resume a native connection after a host restart.

Ingress accepts only authenticated private text events, bounded bodies and
untrusted Telegram update/sender IDs. It must never treat Telegram IDs as Karen
tenant/user identifiers. The durable inbox deduplicates update IDs and scopes
execution to the verified principal. Outbound is one-shot and fenced through
the canonical outbox; unknown provider responses/timeouts remain UNKNOWN and
are never blindly retried. Telegram `sendMessage` provides SENT evidence only
for HTTP 200, `ok:true`, a positive integer message ID, and exact integer
recipient chat ID; it does not provide delivered/read proof.

## Release acceptance

1. **Source contract:** manifest validates; catalog projects the channel type
   without secrets; transport-only UI displays N/A rather than false registration;
   generic plugin enable does not activate a channel.
2. **Security:** invalid webhook secret, external sender spoofing, cross-tenant
   connection, invalid /link proof, revoked Vault credential, expired credential,
   disabled host and rotated connection are denied.
3. **Durability:** real PostgreSQL tenant RLS, concurrent inbox/outbox claims,
   duplicate webhook, restart, ambiguous delivery and revocation tests pass.
4. **Runtime:** verified linked sender receives a response from the **existing**
   ChatRuntime with policy/RBAC and canonical conversation provenance.
5. **Real Telegram acceptance:** operator confirms TLS webhook registration,
   authenticated incoming message, ChatRuntime response, provider sendMessage
   receipt with matching recipient, and truthful error behavior under rejected,
   timed-out, restarted and revoked conditions. Record a correlation ID, exact
   deployed commit, tenant-safe audit evidence and native provider receipt ID.
6. **UI/browser:** authenticated operator views accurate installation/connection
   health, including absent host and missing connection; no false UI-install or
   activation success. Responsive/error-state acceptance must be observed.
7. **Release packaging:** only after all required gates pass, verify version,
   manifest, hashes and matching package content in the preinstalled and free
   distribution catalogs using their existing packaging owner. No duplicate
   runtime registry or active package copy in discovery paths.

CI/static tests cannot substitute for a real bot account and real network
acceptance. Until that evidence exists, report **source candidate**, not
consumer-ready or live connected.

## Durable Vault snapshot authority (KTELEGRAM-V2-02C)

The canonical Identity Vault resolves an internal channel credential snapshot
from its existing provider, credential and encrypted secret rows. The existing
`resolve_channel_secrets` API remains a compatibility projection of that single
read owner. No channel-specific secret store or migration is introduced.

The Vault locks the credential and provider rows using the existing personal
model-key access pattern, refreshes ORM state, rechecks tenant, provider,
status, expiry and secret parent ownership, and commits the existing access
audit before returning the snapshot. A deterministic, versioned equality
identifier covers tenant, installation, credential and provider IDs, current
durable update timestamps, exact requested secret types, secret row IDs and
SHA-256 digests of encrypted (not plaintext) values. Ordering is canonical.
Rotation, re-encryption and metadata updates conservatively change the version.
Neither version nor decrypted material belongs in ordinary logs or HTTP views.

This is a snapshot of the stored credential bundle, not a durable activation
or authorization grant. The SQL locks end at audit commit; later credential
changes remain possible. The existing registration claim does not yet record
this version, and existing registrations cannot be retroactively attested.
Before restart recovery, bind the exact snapshot used by the provider mutation
to its durable claim, fence the completion and recovery against rotation,
and reject legacy claims without sufficient version evidence. Matching
getMe/getWebhookInfo responses alone cannot verify the remote signing secret.
No new resume or provider mutation path is introduced here.

The host-bound `ChannelVaultSecretResolver.resolve_snapshot` now exposes
the single audited snapshot for trusted callers requiring generation evidence.
Do not separately resolve a version and a plaintext bundle, or fall back to
unversioned reads on snapshot failure. Existing transport mapping callers
remain compatible.

The existing disposable `tests/integration/test_plugin_vault_postgres.py`
scenario now exercises the channel snapshot under its restricted database
role. A paused access audit and independent PostgreSQL NOWAIT probes check
that both credential and provider rows remain locked, followed by canonical
rotation, cross-tenant denial, disabled-provider denial and failed-audit
checks. This is submitted test coverage, not a claim of passing live proof.

### Registration-binding prerequisite (KTELEGRAM-V2-02D)

Extend the existing registration claim rather than create a second ledger.
The claim must bind the exact audited snapshot used for the native POST,
not a separate preflight version read. Revalidate that generation at
completion and resume; keep unresolved claims and global bot ownership
fenced. Legacy claims without version evidence must remain ineligible for
restart authorization. An uncertain POST followed by a matching URL
does not independently attest the signing secret, even if the local
credential version matches: a pre-existing webhook can have that URL.
Distinguish provider acceptance of the exact secret-bearing mutation from
read-only reconciliation. A version field alone cannot upgrade uncertain
or legacy evidence to trusted restart proof.

Acceptance requires the existing channel secret-resolution and resolver test
suites plus real PostgreSQL concurrent read/rotation, provider disable and
audit rollback proof. The version contract is deterministic but is not a
monotonic database sequence; never interpret version order as freshness.

## Source verification commands

Run the targeted native transport and channel contract tests before relying on
integration CI:

```bash
pytest -q tests/extensions/test_telegram_channel_transport.py tests/extensions/test_channel_catalog_ui_contract.py
pytest -q tests/extensions/test_channel_host_lifecycle.py tests/extensions/test_channel_secret_resolution.py
pytest -q tests/architecture/test_plugin_store_api_shape_guards.py
python -m compileall src
ruff check src tests
```

For live SQL/RLS contention acceptance, use the existing disposable, dedicated
channel test database and follow the configuration documented in
`tests/integration/test_channel_claim_concurrency_postgres.py`. Never aim this
test at a production tenant database.

Treat missing GitHub Actions results for a rewritten branch as missing
verification, even when the old PR head was green. Only exact-head results
authorize merging.

## Provider-side verification boundaries

An operator may inspect Telegram Bot API `getWebhookInfo` using the
configured bot identity, but provider response data must be treated as
untrusted until it is authenticated by the existing host transport. The
operator must compare the reported URL with the expected HTTPS channel
webhook endpoint and confirm that outstanding provider errors are not
silently ignored. Never capture the bot token, full webhook URL containing
sensitive routing identifiers, or native message body in routine telemetry.

The existence of a public HTTPS URL is not itself proof of a valid webhook:
native authentication, the correct tenant connection, a linked actor, a
durably accepted inbox event, a governed ChatRuntime invocation, and a
matching Telegram send receipt are separate acceptance observations.

## Read-only native webhook inspection

The installed Telegram adapter now has a host-internal `inspect_webhook`
operation. It asks Telegram's official `getWebhookInfo` endpoint only after
the exact tenant connection has been locally activated. The method does not
register, delete, modify or replay a webhook. The result deliberately includes
only `registered`, `path_matches`, `pending_update_count`,
`provider_reported_error`, and `endpoint_origin_verified=false`.

The path comparison is scoped to Karen's existing
`/api/channels/webhooks/{tenant_id}/{connection_id}` route. It is **not**
a full configured-origin check. Provider evidence may be historical and is not
proof of a successful signed incoming webhook. Never translate these fields to
"connected" or "healthy" without host-side configured-origin matching,
RBAC-authorized presentation and an observed end-to-end message round-trip.

Telegram's returned URL, IP and diagnostic text remain private; they are not
placed in plugin health reports or ordinary logs. A failed or malformed
inspection denies with a generic error. The canonical Channels host will need
a separately authorized, read-only projection before these results can appear
in consumer UI. This slice intentionally adds no public endpoint.

## Governed operator provisioning API

An authenticated and verified administrative actor may request a **disabled**
Telegram connection through the existing Channels ingress:

`POST /api/channels/personal/operator/telegram/connections`

The body contains only `provider_account_id` (the operator's nonsecret
account label) and `credential_handle` in canonical
`vault://<lowercase-UUID>` form. Do **not** put the Telegram Bot API token,
webhook signing secret, tenant, actor, permissions, or activation flags into
the request body. The referenced credential must already be stored in the
canonical Identity Vault with the Telegram installation's required secret
types and tenant access controls.

The route derives tenant and user from the authenticated Karen session, issues
a fresh `channel.provision` plan via the canonical activation service, and
delegates all credential authorization and SQL creation to that service.
Successful HTTP 201 contains only `connection_id`,
`installation_id=telegram-bot`, `enabled=false`, `revision=1`,
and `operational=false`. It does not attach an owner, activate a bot,
register the Telegram webhook, or imply any provider delivery acceptance.

A 403 means provisioning was not authorized. Provider, database, Vault, or
unexpected response failures do not leak the credential handle or raw
provider error. A request can create no operational Telegram transport
without separate activation, live provider identity verification, webhook
registration, identity-linking, and full round-trip acceptance.

The path reuses the already registered Channels router and does not create
a parallel administrative service. Later operator UI should use this same
endpoint and display the returned disabled status without inferring health.

## Governed operator activation

After provisioning a disabled connection with its canonical Vault reference,
a verified channel operator may request **local activation only** using:

`POST /api/channels/personal/operator/telegram/connections/{connection_id}/activate`

The request body is `{"expected_revision": 1}` for a newly provisioned
connection. The API derives tenant, principal and one-action session context
from authenticated Karen state. It rejects foreign, mismatched, already
enabled, non-Telegram or stale-revision connections before asking
RuntimePolicy for `channel.activate`. ChannelHost retrieves the installed
canonical Telegram adapter, fixes the transport configuration to private
text chats, and invokes the existing ChannelActivationService rather than
starting a plugin in the route.

Successful activation runs the transport's live read-only Telegram bot
identity probe, then commits a tenant-scoped revision CAS. The response
contains connection ID, `enabled=true`, the committed revision, and
`provider_identity_verified_at_activation=true`. It explicitly reports
`webhook_registration_verified=false` and `live_connected=false`.
Those two false values are **verification states**, not assertions that
the external webhook is absent or that a provider failed.

Activation is not a remote `setWebhook` operation, a durable guarantee of
process-local adapter readiness across restarts, an account link or an
end-to-end delivery acceptance. The webhook's expected public origin must be
obtained from canonical deployment configuration before implementing any
provider mutation. There is no automatic Telegram retry or webhook
registration in this slice. Failure and revision conflicts never return a
token, provider response body, native URL or Vault reference.

## Governed local Telegram deactivation (KTELEGRAM-V2-02A)

The Telegram host forwards the operator's exact expected revision to the
existing locked activation service. A revision changed between ingress and
the service's durable read is rejected before starting the transport.

A verified channel operator may request ordinary local deactivation using
`POST /api/channels/personal/operator/telegram/connections/{connection_id}/deactivate`
with only a strict positive `expected_revision`. The existing host and
RuntimePolicy issue and revalidate `channel.deactivate`; the canonical
activation service performs the durable disable CAS before stopping the
process-local adapter. This operation requires an installed eligible host
and does not bypass unresolved registration claim or other SQL guards.

A success response identifies only the exact disabled connection and new
revision, with `provider_unlink_verified=false`,
`credential_erasure_verified=false`, and `live_connected=false`.
These are bounded evidence states, not assertions about remote cleanup.
No deleteWebhook request, bot ownership transfer, credential removal,
retirement request, or automatic resume is performed. Already dispatched
provider operations cannot be recalled.

A blocked or uncertain webhook registration claim must be reconciled
through existing authorized recovery; do not clear or bypass it. A
durably enabled connection whose host restarted is not automatically
resumed. Re-registration, safe revision reconciliation and credential
replacement remain separate acceptance slices, not implied by deactivation.

Verify the existing host lifecycle and personal channel API suites,
including exact revision forwarding, wrong tenant/connection/adapter,
policy denial, invalid persistence projection and masked failures.
Require exact-head CI and independent review before merging.

## Canonical public webhook origin (provider mutation prerequisite)

`KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN` is an optional, operator-controlled,
HTTPS origin in the canonical channel host settings. When the host is enabled,
a configured value must be a lowercase, canonical public DNS hostname with
no userinfo, port, path, query or fragment, for example
`https://hooks.example.org`. Loopback/local names, IP literals,
credential-containing or ambiguous URLs fail startup validation. No value
is inferred from incoming Host or Forwarded headers.

Omitting this variable is valid and leaves provider webhook registration
unavailable. Defining it does not activate any connection, create a webhook,
or prove Telegram can deliver to that origin. It is only a prerequisite for
a later explicit, RuntimePolicy-authorized `setWebhook` workflow that
constructs the exact tenant connection path, validates the effective HTTPS
deployment configuration, and independently reconciles Telegram's response.
Do not expose the configured origin as proof of a live connection.

## Explicit Telegram webhook registration

After an operator provisions and activates a Telegram connection, a separate,
privileged registration operation is available in the existing authenticated
Channels API:

`POST /api/channels/personal/operator/telegram/connections/{connection_id}/webhook`

The body contains only `{"expected_revision": 2}` for a newly activated
connection. The endpoint obtains tenant, user and one-action session scope
from Karen authentication, requests the dedicated
`channel.webhook.register` RuntimePolicy capability, then delegates through
ChannelHost to the installed Telegram adapter. No request may supply the URL,
token, signing secret, provider ID, tenant or arbitrary adapter.

Registration requires the previously validated
`KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN`. ChannelHost constructs the exact
`/api/channels/webhooks/{tenant_id}/{connection_id}` path and validates the
enabled connection and persisted revision before making the provider call.
The adapter obtains the bot token and signing secret from host-governed
Identity Vault. It sends Telegram `setWebhook` with the canonical URL,
`secret_token`, `allowed_updates=["message"]` and
`drop_pending_updates=false`. It then requires a successful
`getWebhookInfo` read-back with the exact URL.

A validated success response is limited to
`{"provider_registration_verified": true, "live_connected": false}`.
The latter is not a provider-disconnection claim; it means no end-to-end
ChatRuntime delivery was proven. A failed POST or uncertain read-back is
not treated as a successful registration. Because Telegram may accept a POST
before a network timeout or connection revision change, an ambiguous result
must be reconciled with read-only inspection; never blindly retry or claim
a remote rollback. Registration is explicit, not automatic at startup.

**Outstanding limitations:** A provider URL match does not prove the endpoint
is reachable with valid TLS, that inbound secret verification succeeds, that
the sender is linked and authorized, or that ChatRuntime produces a reply.
The current mutation uses process-local and optimistic revision checks; it
does not offer a durable distributed registration lease across independent
host replicas. Operators must avoid concurrent registration with credential
rotation and deactivation until a durable claim protocol is implemented.
Live acceptance remains mandatory.

## Durable provider-registration claim (KWA-01D)

The existing `SqlChannelRepository` now owns a tenant-scoped, durable
Telegram registration claim in
`public.channel_telegram_webhook_claims`. Claims are exclusive per
tenant/connection, versioned by the exact connection revision and a random
claim token, with a bounded expiry for *successful completion*.

Before any remote `setWebhook`, ChannelHost must acquire the claim using the
same PostgreSQL connection-row lock as the lifecycle owner. Concurrent,
stale, previously verified, expired, or uncertain claims do not authorize
a new POST. **Expiry is not a retry permission.** An interrupted worker leaves
a durable `in_flight` record that must be treated as unresolved.

A provider response or successful exact-URL `getWebhookInfo` read-back only
becomes a verified result after token-matched, unexpired SQL completion.
Timeouts, malformed provider responses, changed revisions, expired leases
and other uncertain outcomes must leave the claim `uncertain` or
`in_flight`. The database refuses connection enabled/revision updates
while either unresolved state exists. No provider URL, token, signing secret,
message body or personal data is stored in the claim ledger.

**Operational restriction:** This slice intentionally does not provide a
reconciliation/reset operation. A stale or uncertain claim blocks further
registration and lifecycle transitions until a separate, RuntimePolicy-
authorized read-only reconciliation and recovery path is implemented.
Do not bypass the SQL guard, delete the row manually, or silently retry
a potentially accepted remote mutation.

The claim is scoped to a Karen connection, not yet a globally verified
Telegram bot identity. Reuse of the *same bot token* in another tenant or
connection remains a separate provider-ownership fencing problem and is
not certified by this change. Do not run concurrent registrations for the
same Telegram bot through different connection IDs. Live signed inbound,
linked principal and provider-confirmed ChatRuntime reply still require
actual acceptance testing.

## Read-only registration reconciliation evidence

Authorized channel operators can inspect durable Telegram registration claim
state side by side with a fresh Telegram `getWebhookInfo` read-back:

`GET /api/channels/personal/operator/telegram/connections/{connection_id}/reconciliation?expected_revision=2`

The API requires an enabled, tenant-matching Telegram connection and a fresh
`channel.inspect` RuntimePolicy plan. The canonical repository reads the
tenant-RLS claim ledger without exposing its token. The canonical adapter
uses host-resolved Vault credentials and the configured public HTTPS origin
to compare the exact expected webhook URL against Telegram's live response.

Results contain only the claim state (`absent`, `in_flight`, `uncertain`,
or `verified`), whether its revision matches, whether the lease has
expired, whether Telegram reports any webhook, and whether Telegram reports
the exact trusted destination. They **always** report
`claim_released=false`, `reconciliation_authorized=false`, and
`live_connected=false`.

This endpoint **never** calls `setWebhook` or `deleteWebhook`, clears a
claim, extends its lease, deactivates a connection, or grants retry
authority. A matching URL is a provider observation, not proof of signed
inbound delivery or a provider-confirmed ChatRuntime reply. An uncertain
claim remains blocked even if Telegram currently reports the expected URL.
Durable recovery requires a separate guarded workflow with provider ownership
and cross-replica fencing proofs.

## Reconciliation consistency across remote reads

The host reads the tenant-scoped claim before contacting Telegram and reads it
again after the provider response, alongside a fresh enabled connection revision.
If the claim state, revision-match flag, expiry state, or persisted connection
changes, the inspection fails closed rather than combining stale SQL evidence
with a newer provider response. This has no side effects and never releases
an uncertain claim.

These two read-only checks do **not** create an atomic transaction with the
Telegram Bot API, prove unique ownership of the Telegram bot across tenants,
or authorize recovery. Claim release remains unavailable until independently
fenced provider ownership and durable recovery are implemented.

## Provider-verified global Telegram bot ownership

Telegram supports one configured webhook per bot token. A Karen connection
label or tenant-specific uniqueness constraint cannot prevent two different
tenants from configuring the same bot. The canonical registration workflow
therefore now performs a fresh, read-only Telegram `getMe` probe using the
trusted Vault credential and requires its positive numeric bot ID before
acquiring a webhook mutation claim.

A new globally unique `public.channel_telegram_bot_owners` registry stores
that numeric provider bot ID, owning tenant, connection, and connection revision.
No bot token, signing secret, provider URL, or user text is stored. Global
uniqueness is enforced by PostgreSQL even across tenant-scoped RLS contexts;
no conflicting owner's tenant identity is returned. Claim acquisition and
bot-identity reservation occur in the same database transaction. A duplicate
ID held by another connection aborts the transaction before `setWebhook`,
without leaving a partially acquired webhook claim.

The adapter re-resolves its Vault credential immediately before `setWebhook`
and verifies the provider's `getMe` identity again using the **same bot
token** it will use for the mutation. If a credential changed between the
original ownership reservation and the actual outbound call, the provider
mutation is refused and the durable claim remains unresolved. This rules out
silently registering a different bot after a credential rotation.

A repeat reservation for the *same* tenant, connection, revision, and numeric
bot ID is accepted only as an idempotent ownership check, not as permission to
reuse an existing webhook claim. Changing the credential to a different bot,
switching tenants, or using an older revision fails closed. Owner rows are not
automatically released when a claim expires, when a provider call is uncertain,
or when the process restarts. Foreign keys also restrict deleting a tenant or
connection while a bot ownership record exists, preventing implicit cascade
release without provider unlink evidence.

**Recovery is still separate:** bot ownership release or reassignment needs
durable evidence of provider unlink, credential revocation and a separately
authorized lifecycle transition. No admin UI action or external webhook
inspection may silently clear these rows. The unique owner guard does not
by itself prove a live signed inbound message or a successful AI reply.

## Bot ownership preflight for read-only recovery evidence

The authenticated Telegram reconciliation endpoint now requires the *current*
Vault-resolved Telegram `getMe` numeric bot identity to match an ownership
record in the globally unique `channel_telegram_bot_owners` ledger for the
same tenant, connection, and enabled revision. This lookup runs within the
canonical tenant-RLS repository. A foreign or absent owner is a denial,
not a provider URL diagnostic.

After the external `getWebhookInfo` read, the host rechecks both the
connection/claim snapshot **and** the current provider bot identity and
ownership. A credential rotation or owner transition during observation
invalidates the response. Successful evidence includes
`bot_identity_owner_verified=true`, but still always returns
`claim_released=false`, `reconciliation_authorized=false`, and
`live_connected=false`.

This is only a prerequisite for future governed recovery. It does not grant
a claim reset, authorization to revoke ownership, remote `deleteWebhook`,
or a proof of signed inbound message processing.

## Explicit, verified-only recovery of expired uncertain registration

The canonical operator endpoint

`POST /api/channels/personal/operator/telegram/connections/{connection_id}/reconciliation/verify`

accepts only `{"expected_revision": 2}`. It requires an authenticated,
active verified operator and a fresh `channel.recover` RBAC, RuntimePolicy
and action-gate decision. The trusted host checks the enabled tenant-scoped
Telegram connection, exact revision, and durable claim. Only an **expired
`uncertain`** claim is eligible for provider verification. An expired
`in_flight` claim is eligible only for SQL quarantine, as described below.
An unexpired, absent, or previously verified claim is not promoted.

The canonical adapter resolves one bot token from the host-governed Vault,
performs read-only `getMe` and `getWebhookInfo` using that **same token**,
and requires Telegram to report the exact configured HTTPS origin,
tenant ID and connection ID. The host verifies the connection and claim
still match, then reads the globally unique bot-owner ledger for the
provider-verified numeric identity. SQL independently checks the tenant,
enabled connection and revision, bot-owner record, expired lease, and
`uncertain` state as one conditional update to `verified`.

On success, the response is strictly
`{"claim_verified":true,"claim_released":false,"bot_ownership_released":false,"live_connected":false}`.
This is **provider-registration reconciliation**, not proof of signed
inbound messages, successful model execution or delivery of an outbound
reply. It never issues `setWebhook`, `deleteWebhook`, retries an unknown
POST, deletes a claim, changes the owner, or erases credentials.

### KTELEGRAM-V2-02D1: abandoned claim quarantine

The same authorized recovery endpoint can atomically transition an expired
`in_flight` claim to `uncertain`. This path requires the matching enabled
Telegram connection revision and its retained global bot owner. It does
not require an active adapter or configured public webhook origin and makes
no provider call. The response is strictly
`{"claim_verified":false,"claim_released":false,"bot_ownership_released":false,"live_connected":false}`.
A false verification result here means quarantine committed, not provider
acceptance. A concurrent winner or stale transition is reported as unverified.
A separate authorized call is required for any read-only provider recovery.

The claim token and owner remain unchanged; late completions cannot promote
an already quarantined claim. An expired lease alone does not authorize a
retry, ownership release, or credential-bound runtime attestation. A matching
provider URL also does not prove the exact registered signing secret.
The real PostgreSQL claim-concurrency suite covers quarantine races, stale
scope, late completion and continued mutation/lifecycle denial. Execution
and independent review are required before acceptance.
No cross-tenant bot ownership transfer is provided. An external operator
could change Telegram's webhook after any observation, so real inbound
and outbound acceptance remains mandatory before declaring the channel live.

## Operator-recovered inbound backlog

Telegram's signed native webhook ingress acknowledges a message only after
durable admission. If the process-local worker is unavailable or at capacity,
SQL retains the receipt; the HTTP response does **not** mean a model answer
was executed or delivered.

Karen already has a canonical tenant-RLS pending/expired inbox reader,
atomic `claim_inbound` lease, authorized ChatRuntime execution service,
and outbound delivery worker. Operators may now invoke this existing recovery
path through the authenticated Channels API:

`POST /api/channels/personal/operator/telegram/connections/{connection_id}/inbox/recover`

The body contains only `{"expected_revision": 2, "limit": 100}`.
`limit` must be between 1 and 100 inclusive. The endpoint derives tenant
and operator identity from the authenticated session, verifies a currently
enabled Telegram connection and exact revision, and obtains a fresh
`channel.recover` RuntimePolicy authorization. ChannelHost independently
rechecks authorization and revision before reading the SQL inbox. A second
connection read after discovery rejects lifecycle changes before scheduling.

Only the bounded, previously committed and eligible receipts enter Karen's
existing `ChannelInboxWorker`. The worker must still acquire its own atomic
SQL claim, revalidate linked sender/principal, invoke the canonical
ChatRuntime, commit the delivery outbox under the active lease, obtain a fresh
outbound authorization, and receive a provider result.

The response contains `scheduled_count` plus
`execution_verified=false`, `provider_delivery_verified=false`,
and `live_connected=false`. Scheduling is not a model or transport success.
No incoming body, sender, provider URL, token, alternate plugin, or model
routing choice can be supplied to this endpoint.

This is **not automatic startup replay**. It cannot rescue a disabled
connection, revoked principal or identity binding, uncommitted message, or
ambiguous outbound delivery. Idempotent SQL claims continue to prevent
concurrent recovery workers from executing the same inbox receipt twice.
An observed signed inbound-to-provider-confirmed outbound round trip remains
a separate live acceptance gate.

## Full-path acceptance evidence, not transport optimism

The offline regression in
`tests/extensions/test_telegram_channel_transport.py::test_signed_telegram_http_to_runtime_and_provider_outcome`
bridges the real installed Telegram adapter, public FastAPI webhook,
canonical ingress, supervised inbox worker, ChatRuntime execution service,
delivery authorization, and adapter provider-response interpretation.
Its SQL and HTTP provider boundaries are controlled test doubles. It proves
application wiring and rejection semantics, **not** PostgreSQL durability,
a reachable deployed webhook, or observed delivery to a real Telegram account.

Live channel acceptance is a separately operated, consented round-trip on
one enabled tenant-owned connection and one verified, linked private chat:

1. Record the exact deployment revision, tenant and connection identifiers,
   current connection revision, bot-owner verification and reconciled webhook
   URL. Redact credentials, chat IDs, message text and webhook secrets.
2. Submit a single unique test nonce from the linked Telegram account.
   Observe a provider-authenticated webhook, durable inbox admission, one
   atomic inbox claim, active principal/binding check, and ChatRuntime
   execution with the same correlation and inbox identifiers.
3. Observe a model/tool/plugin/agent/workflow response from the canonical
   ChatRuntime, with no degraded or emergency response misrepresented as AI.
   Verify its lease-fenced SQL outbox commit and fresh outbound authorization.
4. Observe Telegram's HTTP success with an actual message ID and exact
   destination chat from the host-bound adapter. Verify the finalized SQL
   outbox state is `sent`, not merely `accepted` or `scheduled`.
   A provider send acknowledgement is **not** a Telegram read receipt.
5. Re-deliver the same webhook update and verify exactly one ChatRuntime
   execution and no duplicate Telegram send. Separately submit an invalid
   secret and verify HTTP denial with no DB admission or execution.
6. Record outcome, timestamp, deployment SHA, redacted correlation/inbox/
   delivery references, and precise observed provider message ID through
   access-controlled evidence storage. A timeout, HTTP 429, missing message
   ID, revision change, or revoked binding fails the acceptance gate and
   must never trigger a blind retry of an ambiguous outbound send.

No fixture, offline test or operator scheduling response may set
`live_connected=true`. Keep the live-readiness claim
unverified until the deployed provider round trip and durable SQL evidence
are both independently observed.

## Activation credential continuity (KTELEGRAM-V2-01)

A process-local Telegram activation binds the exact tenant, connection revision,
credential reference, bot token and webhook secret observed at successful
provider identity verification. Only a process-local keyed digest of the
credential bundle is retained; plaintext is obtained from the existing audited
Vault resolver for each operation. This digest is not a new credential store
or durable bot-ownership authority.

Native authentication, delivery and provider inspections/mutations that resolve
credentials must reject drift before native work. The adapter rechecks its
activation generation after the asynchronous Vault read, so a stopped
activation cannot authorize a new provider call from that read, even if the
same credentials are subsequently reactivated. A pending start is scoped to
the tenant, connection and revision and is invalidated by stop, initialize
or shutdown. A late Vault or provider identity response cannot publish a
revoked activation or overwrite a newer attempt. Parallel starts of the
same key and host-service rebinding during startup are rejected. A changed bundle is not accepted
by another start at the same active revision. Rotate credentials through a
separately authorized lifecycle transition and fresh activation; do not edit a
running credential and assume the webhook or bot is still verified. An already
dispatched provider request cannot be recalled by this local check.

Local running state alone is not fresh provider or Vault evidence. Restart,
credential reconciliation, deactivation, and controlled credential replacement
need their own verified lifecycle journeys. This change does not enable generic
plugin execution, alter durable bot ownership, or certify live delivery.

Regression evidence required: existing Telegram transport suite, including
same-revision bot token, webhook secret and handle drift, new-revision
activation, and stop during Vault resolution. Exact-head CI and independent
review are required before merging.

### Restart recovery prerequisite (KTELEGRAM-V2-02B)

An enabled connection after process restart is not an active transport.
The existing process-local credential digest is intentionally not durable.
The existing registration claim and numeric bot ownership records must
match the persisted connection revision. Telegram getMe and getWebhookInfo
can attest the bot identity and configured destination with one resolved
token, but getWebhookInfo does not attest the registered webhook signing
secret. Existing recovery methods require an already active transport.

Do not call ordinary start as a substitute for resume, or mark a restarted
connection active merely because the bot and URL match. Audit the existing
Vault credential version/rotation contract and durable registration
evidence before implementing a staged, separately authorized resume that
publishes local activation only after evidence is verified. The design
must address stale or uncertain claims without automatically issuing
setWebhook, releasing ownership, bypassing database guards or exposing
credentials. A verified registration at an older revision is not a
fresh claim. No restart endpoint or live-connectivity claim is added by
the activation-generation correction.

Regression tests additionally cover startup interrupted by stop,
initialize or shutdown at either the Vault or provider boundary,
same-credential stop/restart during an outstanding Vault read, stale
start completion, duplicate startup and host-service rebinding.

### First-class channel development sequence (proposed, not acceptance)

Reuse the installed manifest, ChannelHost, identity links, RuntimePolicy,
ChatRuntime and durable inbox/outbox. Do not grant a transport independent AI
or tool execution. Audit each owner and current journey before implementing
each slice.

| Slice | Outcome and acceptance gate |
| --- | --- |
| KTELEGRAM-V2-01 | Credential continuity and exact-head regression proof. |
| KTELEGRAM-V2-02 | Audit operator onboarding, authorized deactivate/rotate/reconcile/restart and identity link/revoke journeys; close proven gaps through ChannelHost. |
| KCHANNEL-CANON-03 | Audit shared channel inventory, typed readiness and Comms Center journeys; show only backend-evidenced lifecycle and delivery states. |
| KCHANNEL-CANON-04 | Audit text limits and implement capability-aware rendering, durable ordered multipart delivery and partial/unknown outcomes through the shared outbox; never retry ambiguous sends blindly. |
| KTELEGRAM-V2-05 | Audit conversation continuity, memory, tools, agents and jobs through canonical ChatRuntime; verify cross-surface identity, tenant isolation and source provenance. |
| KTELEGRAM-V2-06 | Add capability-gated native progress, formatting, commands and interactive controls; bind callbacks and approvals to scoped actor, action and expiry. |
| KCHANNEL-CANON-07 | Audit shared attachment ingestion and artifact delivery before adding Telegram voice, image and document support. Bound file sizes, validate types, quarantine untrusted content and preserve authorization. |
| KCHANNEL-CANON-08 | Audit opted-in agent and automation notifications, recipient binding, cancellation and delivery evidence. |
| KTELEGRAM-V2-09 | Real PostgreSQL, deployed HTTPS, linked bot round trip, revocation, restart, recovery, browser and independent review acceptance. Publish only proven capabilities. |

Telegram private chat remains the initial scope. Group access, business-account
operation, richer native streaming and provider-specific capabilities require
separate threat models and evidence. Provider API support is not proof that
Karen currently supports a feature; manifest flags must follow implementation
and tests. Never represent a Bot API send acknowledgement as read/delivery
evidence. The current platform's private text scope remains unchanged.

### Multi-await provider operation activation fencing

Registration and recovery now retain the exact process-local activation
proof across provider awaits. A stopped or replaced activation cannot
initiate `setWebhook` after a delayed identity response, issue the next
read-back after revocation, or publish a successful result from a revoked
generation. The same credential bundle after restart is not the same
activation. An already dispatched provider request cannot be recalled;
registration remains uncertain if revocation occurs after dispatch. This
is local lifecycle fencing, not durable claim or Vault-generation attestation.
Regression coverage exercises stop, shutdown, initialize, same-credential
restart, identity, mutation and read-back interleavings. Exact-head CI and
independent review are required before acceptance.

## KTELEGRAM-LOCAL-01 readiness projection slice (2026-12-02, SOURCE_CANDIDATE)

- Local branch `local/kiq-a03f` merged with origin/main `957fc1f0ca19966a879e9e602b95db7c0bc645b6` (merge `69d1599cb`, pushed). Telegram transport PRs #1465–#1472 are now in this branch's baseline. Channel gate set at baseline: 765 passed across the telegram/channel extension suites and plugin-store shape guards without dedicated test DSNs (DSN-gated concurrency integration skips without `CHANNEL_TEST_DATABASE_URL`). No real Telegram account, network round trip or browser acceptance exists yet; every acceptance item above remains NOT_RUN and nothing here is consumer-ready or live connected.
- **Implemented (source candidate):** orthogonal readiness projection for the enrollment journey, reusing existing owners only. `SqlChannelRepository.inspect_telegram_readiness_evidence` reads one tenant-RLS scope with connection lifecycle row, current registration claim state (absent/in_flight/uncertain/verified with revision match and expiry), durable bot-ownership existence, active linked identity count and the latest completed inbox-to-outbox lineage (correlation, inbound status, outbound terminal status, provider send-receipt presence). `TelegramReadinessService.project` composes those facts into orthogonal fields and a derived connected stage that additionally requires an enabled host and available canonical installation. New operator route `GET /api/channels/personal/connections/{id}/telegram-readiness` issues a `channel.inspect` RuntimePolicy plan and fails closed: the response contract (`TelegramReadinessEvidenceResponse`) rejects any connected claim lacking the full host/provider/ingress chain, rejects a polling ingress-mode claim (no polling implementation exists), rejects contradictory round-trip evidence, forbids extra fields and never carries credentials, claim tokens or bot identifiers. The projection performs no provider request; `provider_live_verified` is constant false and every field is labeled `host_persisted_lineage_only`.
- **Tests:** new `tests/extensions/test_channel_readiness_projection.py` (14 cases: missing/foreign denial, disabled host, unavailable installation, full connected chain, stale-revision claim, expired claim, ownership without registration, durable round-trip lineage, fail-closed invalid claim/revision, contract validators). Full gate set after the slice: 1792 passed, 1 documented DSN skip across `tests/extensions/` plus plugin-store shape guards. No acceptance predicate weakened; no production default changed; host stays disabled by default and polling remains unimplemented.
- **Outstanding for KTELEGRAM-LOCAL-01:** readiness UI journey in `ChannelsSettings.tsx` (install → enroll → activate → link → test message, one vertical slice); P0-B durability fixes (credential-bound provider mutation via `channel_telegram_webhook_claims` extension, same-owner revision rollover repairing migration 55 `ON CONFLICT DO NOTHING`, global runtime bot ownership, resume/rotation/deactivation separation); P0-C local-first long-polling ingress (mutually exclusive with webhook, single durable lease per global numeric bot ID, offset advance only through the safely processed prefix, 409 stops without stealing, never `drop_pending_updates`, manifest stays silent until implemented and verified); PostgreSQL 17.6 vs `supabase/config.toml` 15 reconciliation; persistent `KARI_JOB_ENC_KEY`; then the real bot network acceptance matrix with recorded correlation IDs. Production HOLD.
- **Readiness UI slice (2026-12-02, SOURCE_CANDIDATE):** `ChannelsSettings.tsx` now mounts a `TelegramReadinessPanel` for admin operators on Telegram connections. The panel fetches `GET /api/channels/personal/connections/{id}/telegram-readiness` on explicit operator action, parses the response with a strict exact-key contract (rejecting connected claims without the full evidence chain, polling mode claims, contradictory round-trip lineage and extra fields), and renders orthogonal durable facts with honest labels: connected status marked "durable evidence" with an explicit no-live-provider-check note, host/transport/connection/credential-reference/bot-ownership/claim-state/ingress-mode/link-count/round-trip rows, and a derived next-step hint chain (activate → register webhook → verify uncertain registration → /link → test message) that only ever names the next operator action, never a status claim. No mock or demo data path exists. Frontend gates at this slice: targeted Vitest `tests/settings/telegram-readiness.test.tsx` 9/9 (evidence projection, connected-only-with-chain, polling rejection, 403 handling, non-admin hiding, full journey hints), full `tests/settings/` 172 passed, `ci:forbid-mocks` clean, `tsc --noEmit` clean, `next build` succeeded. Backend and UI remain source candidates; real Telegram network acceptance is still NOT_RUN and the connected stage is reachable only through durable verified evidence.
- **P0-C local-first long-polling ingress (2026-12-02, SOURCE_CANDIDATE):** Telegram updates can now enter the SAME durable tenant-RLS inbox without any public webhook surface, for local deployments that cannot expose an HTTPS endpoint. The transport is a governed host-owned `asyncio` loop started only through `ChannelHostServices.start_telegram_polling` with a minted `channel.polling.start` policy plan (new canonical actions `channel.polling.start`/`channel.polling.stop` in the activation whitelist): it requires the exact enabled Telegram connection revision, re-verifies the live token against the durable global bot owner (B3 semantics) with one coherent Vault snapshot, and — for the webhook→polling switch — first obtains a CONFIRMED remote `deleteWebhook` before durably releasing the registration claim (`release_telegram_webhook_transport` deletes only the claim row; ownership, identity bindings and credentials are retained, so the same bot continues under polling). Exclusivity is structural: migration `20261202120000_81_telegram_polling_lease.sql` adds `channel_telegram_polling_leases` keyed by the same global `provider_bot_id` (one poller worldwide per bot; tenant-scoped RLS where every write can only carry the acting tenant; no tokens, secrets or URLs), and `acquire_telegram_polling_lease` enrolls/rolls the owner row (foreign bot or tenant → full rollback denial), refuses any verified webhook claim, and refuses a LIVE foreign lease as a graceful denial that is never stolen (matching provider 409 semantics) while an expired lease or the same connection at a strictly higher revision may take over. The loop is double-fenced (adapter activation generation + lease heartbeat joined against the enabled connection at its revision): a provider 409 or any fence loss stops it immediately with a redacted log, never a retry-into-conflict. Polled provenance is honest: the adapter's activation-fenced, Vault-resolved `poll_updates` (getUpdates with `allowed_updates=["message"]`, bounded limit/timeout, `drop_pending_updates` absent from this protocol path) is the authenticator, and `ChannelIngressService.route_polled_updates` applies the same manifest/canonical-adapter/tenant checks and the same idempotent durable admission, link-proof routing and worker scheduling as webhooks. Offset discipline: the lease's durable `last_offset` advances only through the safely processed prefix — deterministic non-storable updates (malformed, oversized, unsupported kinds, rejected link proofs) are skipped with redacted logs, a nondeterministic admission failure stops the prefix before that update so the provider redelivers it, and every completed cycle doubles as the lease heartbeat so a quiet bot never idles its lease away. A fresh acquisition starts at provider-newest (`offset=-1`, backlog skipped and reported honestly — never `drop_pending_updates`), and restarts resume from the persisted offset. Config stays disabled by default: `KAREN_TELEGRAM_POLLING_ENABLED` (default false) and `KAREN_TELEGRAM_POLLING_LONG_POLL_SECONDS` (0..50, must fit inside the HTTP timeout) are operator opt-ins; the fail-closed API routes `POST /api/channels/personal/operator/telegram/connections/{connection_id}/polling/start|stop` mirror the registration contract (pre-policy connection guards, `extra="forbid"` models, honest `lease_released=False` reporting for a lease this host no longer owns after a restart). Process shutdown cancels all loops, each releasing its own lease. Test evidence: adapter gates (activation required, exact request shape, first-sync offset, conflict-409 as a stop signal, non-200/malformed/network failures closed without token leakage, 144 transport tests); repository gates for the acquire fence/steal SQL, poller-fenced advance/release, redacted lease inspection and claim-only transport release (94); ingress gates for durable admission parity, deterministic-skip vs denied-prefix semantics, link routing and foreign/canonical refusals (33); host lifecycle gates for enabled/revision/connection denials before any lease, owner-mismatch refusal, webhook-revocation-before-switch, conflict-lease denial, loop singleton, durable-heartbeat verification, safe-prefix offset advance and fence-stop with lease release, and honest stop flags (105); API route gates (160); real-PostgreSQL integration proves verified-claim exclusion, claim-only release with ownership retention, fresh/self-renew/takeover lease semantics, durable offset persistence, foreign-bot and live-foreign-lease denials, poller-fenced release, disabled-connection fence loss and gated transport release on the existing rollover sequence; full `tests/extensions/` plus plugin-store shape guards: 1849 passed. Real Telegram network acceptance remains NOT_RUN; Production HOLD.
- **P0-B4 governed bot unlink separation (2026-12-02, SOURCE_CANDIDATE):** completing the identity-continuity story of P0-B3, changing the Telegram bot on an enrolled connection now has exactly one governed journey that is structurally separated from deactivation, resume and credential rotation: `ChannelHostServices.unlink_telegram_bot` requires the connection to be DISABLED at the exact expected revision and a new `channel.unlink` policy action (added to the canonical `Permission` enum, inheriting admin/super-admin; whitelisted in the activation service so a plan can be minted), resolves one coherent Vault snapshot, performs an advisory best-effort `deleteWebhook` directly against the provider from the host-injected bundle (operating outside activation by design — the connection is disabled, so no digest fencing applies; `drop_pending_updates` stays hardcoded `False` and provider non-acknowledgement or any failure is tolerated and logged as `channel.telegram.unlink.delete_webhook_uncertain`, never retried into a destructive loop), then releases the durable owner row and the claim row in ONE tenant-scoped SQL transaction (`release_telegram_bot_ownership`: gate = telegram connection disabled at the exact revision FOR UPDATE; the gate cannot be passed with an active or stale-revision connection, a failed durable release raises "release unverified" and can never report an unlink). The result reports honest flags — `bot_ownership_released` (always True on success), `claim_released`, `provider_delete_webhook_acknowledged` (False when the provider call was uncertain) — and the endpoint never revokes user identity bindings, never erases credentials and never frees ownership implicitly: only this journey deletes the global `provider_bot_id` reservation, after which a fresh enrollment with a different bot is possible. The fail-closed API route `POST /api/channels/personal/operator/telegram/connections/{connection_id}/unlink` mirrors the registration contract: connection is re-read and refused before any policy plan unless it is the exact disabled Telegram revision, the plan is minted with action `channel.unlink`, responses are `extra="forbid"` models with no identifiers, handles or secrets. Test evidence: adapter gates prove deletion runs without an active activation from a validated bundle with `drop_pending_updates: False`, rejects missing/invalid bundles before any provider call, and fails closed on non-proof responses (131 transport tests); repository unit gates cover the SQL gate shape (FOR UPDATE, disabled, exact revision, telegram-only), denial without release, honest idempotent flags and invalid-scope ValueError (87 passed); host lifecycle gates cover the success contract (plan action, bundle injection, exact-revision release call, honest flags), denial of enabled/stale-revision/non-Telegram connections BEFORE policy minting, unbound-owner denial, provider-uncertainty tolerance and release-failure RuntimeError (100 passed); API route gates prove plan minting with `channel.unlink` and pre-policy 403 for active connections (157 passed); real-PostgreSQL integration proves the gated release on the four-revision rollover sequence — enable/disable fencing, atomic owner+claim deletion, durable owner reading as absent afterwards, honest idempotent re-release flags, and a fresh enrollment with a different numeric bot reclaiming the freed global id (full file passes on a fresh disposable container, since removed); full `tests/extensions/` plus plugin-store shape guards: 1817 passed. Real Telegram network acceptance remains NOT_RUN; Production HOLD.
- **P0-B1 credential-bound provider mutation (2026-12-02, SOURCE_CANDIDATE):** every Telegram webhook mutation claim is now durably bound to the exact Identity Vault credential generation the host resolved for the whole identify/register/complete sequence, closing the gap where a mid-flight Vault rotation could leave a `verified` SQL claim describing a webhook whose remote secret no longer exists. Canonical migration `20261130100000_80_telegram_claim_credential_binding.sql` adds `credential_snapshot_version` (NOT NULL, empty default that can never match a resolved generation, so any pre-existing claim can only ever complete as unverified and must be re-registered). The host resolves one coherent `ChannelCredentialSnapshot` (via the existing `ChannelVaultSecretResolver.resolve_snapshot`, no second secret store) and injects the same bundle into `identify_bot` and `register_webhook`; the claim records `snapshot.version`; `complete_telegram_webhook_registration` and `verify_uncertain_telegram_webhook_claim` are SQL-fenced to that exact version (rotation mid-flight leaves the claim in flight until expiry and the existing quarantine path, never a verified state); recovery explicitly denies a claim from a rotated credential with "re-registration required" instead of verifying against a newer generation; `inspect_telegram_webhook_claim` reports an orthogonal `claim_credential_version_matches` fact consumed by the reconciliation observation contract. The Telegram adapter accepts an optional host-injected bundle through the SAME validation and activation-digest fencing as Vault-resolved secrets (a changed generation is still refused; no credential ever enters logs or responses) and every repository method rejects an empty or non-string generation before SQL. Quarantine remains a SQL-only, generation-agnostic transition that attests nothing. Test evidence: real-PostgreSQL integration (disposable container, since removed) proves durable per-claim version storage, wrong-generation completion leaving the claim in flight, wrong-generation recovery refusal with same-generation success across the rollover sequence (four revisions, four generations); repository unit gates updated with generation-binding and unbound-generation rejection cases (81 passed); host lifecycle gates cover bundle-injected registration/reconciliation/recovery, an explicit rotated-credential denial, and updated observation contracts (94 passed); full `tests/extensions/` plus plugin-store shape guards: 1799 passed. The readiness projection contract is unchanged. Real Telegram network acceptance remains NOT_RUN; Production HOLD.
- **P0-B3 global runtime bot ownership (2026-12-02, SOURCE_CANDIDATE):** the durable `channel_telegram_bot_owners` row is now the runtime source of truth for bot identity continuity, not just a registration-time reservation. `SqlChannelRepository.inspect_durable_telegram_bot_owner` reads the globally recorded numeric bot for one tenant connection under tenant RLS (host-internal only; the identifier never enters an HTTP response; a missing row is fresh enrollment, not failure). `ChannelHostServices.activate_telegram_connection` requires the canonical identity capability, runs the authorized activation as before, then immediately verifies the live provider identity through `identify_bot` (Vault-resolved, activation-digest-fenced) against that durable owner: a live token resolving to any other numeric bot is denied with an explicit "unlink and re-enroll" instruction, and a failed or invalid identity read denies activation rather than leaving an unverified channel standing. The reversal is fenced and durable — local adapter stop plus `set_connection_enabled(enabled=false)` CAS at the activated revision, logged with redacted error types when either leg fails — and is deliberately an enforcement rollback, not an operator `channel.deactivate` action, so no policy plan is consumed or required to undo a failed safety check. Changing bots therefore requires the governed unlink/re-enrollment journey; a silent Vault token swap can no longer hijack an activated Telegram connection. Fresh enrollment (no durable owner) and the matching-owner path are both proven; deactivation semantics and unlink separation remain with P0-B4. Test evidence: repository unit coverage for the new reader, host lifecycle gates for mismatch reversal (stop + durable disable at the activated revision), identity-read-failure reversal, matching-owner acceptance, missing-capability denial, and unchanged cross-tenant/non-Telegram refusals (98 passed); real-PostgreSQL integration proves the durable owner read returns the globally owned bot for the owning tenant and absent evidence for a foreign tenant across the four-revision rollover sequence; full `tests/extensions/` plus plugin-store shape guards: 1803 passed. Real Telegram network acceptance remains NOT_RUN; Production HOLD.
- **P0-B2 same-owner claim rollover (2026-12-02, SOURCE_CANDIDATE):** repaired the migration 55 defect where `ON CONFLICT (tenant_id, connection_id) DO NOTHING` on `channel_telegram_webhook_claims` made every future registration claim return None once a stale `verified` claim existed at an older connection revision, permanently bricking the enrollment journey after any revision bump. `SqlChannelRepository.claim_telegram_webhook_registration` now issues one atomic `INSERT ... ON CONFLICT (tenant_id, connection_id) DO UPDATE` guarded by `state = 'verified' AND connection_revision < EXCLUDED.connection_revision` (returning `claim_token, (xmax = 0) AS inserted`), so a rollover can only ever displace a verified claim at a strictly older revision; in_flight/uncertain claims keep refusing re-entry unchanged and the lifecycle guard trigger structurally prevents revision bumps while such claims exist, so a rollover is reachable only from a verified claim. The fresh-insert path keeps the existing ownership insert or same-owner idempotent select; the rollover path performs one atomic `UPDATE channel_telegram_bot_owners SET connection_revision` for the same provider bot, tenant and connection at a strictly older revision, and any foreign-bot substitution or stale-revision race yields zero rows → `PermissionError` → full transaction rollback (claim and owner remain at their prior revisions and tokens). No schema migration was required; the SQL-only fix is confined to the canonical repository and no host/service contract changed. Test evidence: real-PostgreSQL integration `tests/integration/test_channel_claim_concurrency_postgres.py` (disposable `postgres:17-alpine` container on a loopback port, since removed) now covers verified-claim rollover with token rotation and owner revision roll, same-revision denial, foreign-bot substitution denial with rollback proof, uncertain quarantine, `verify_uncertain_telegram_webhook_claim` recovery and a subsequent rollover; the suite passes in both file orders and on repeated runs against a persistent database after fixing the test's own re-run hygiene (complete table/function drop list with `CASCADE`). Repository unit gates updated to the new contract with two new rollover/denial cases: `tests/extensions/test_channel_delivery_repository.py` 77 passed, full `tests/extensions/` 1782 passed. The migration 55 SQL itself is unchanged in the canonical chain; consumers are the same `host.py` registration flow. Real Telegram network acceptance remains NOT_RUN; Production HOLD.
