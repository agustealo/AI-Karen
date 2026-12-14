# KAPI provider identity — Ollama configuration/endpoint convergence

Source baseline `56ece3a3694c7a1733efb7e181d574e74d22d0c5`. Production HOLD unchanged. This slice is independent of #1564 transport snapshot enforcement and #1551 mutation authorization.

The persistent provider config defines `ollama`; the canonical runtime endpoint is `ollama-local`. The execution resolver previously looked up each identity literally, then defaulted unconfigured local endpoints to enabled. Consequently the endpoint identity could bypass the persisted disabled flag at resolver acquisition. Retain both external/runtime IDs; bind the existing local execution spec to the `ollama` config identity. Reuse that mapping for config reads and configured-state projection. Explicitly config-bound identities fail closed when the record is absent; separately configured aliases fail closed rather than silently choosing an authority. Unmapped host-only local endpoints retain existing registration behavior.

Acceptance candidate: `pytest tests/core/model_runtime/test_ollama_execution_mapping.py -q` (already included in Main Quality Gate). Tests exercise persisted enable/disable/re-enable and manager restart, missing record, conflicting alias, and preserved runtime IDs. Tests authored; no local execution or live inference claim.

Outstanding: registry endpoint objects and already acquired adapters may retain stale state; this is resolver metadata, not a fresh wire admission grant. Reuse the mapping in subsequent current-configuration eligibility checks, trace legacy adapter acquisition, fallback and all canonical transports. Cross-process durable reload, alias registration reservation, cancellation, and real enable/disable inference journeys are not established. No new registry, policy or persistence owner.


## Current canonical HTTP admission

The existing JSON and SSE paths share provider header construction and each has a final HTTP client handoff. Reuse the resolver's bound enablement decision at both points for Ollama runtime endpoints. An already-acquired enabled endpoint cannot start a new request when the current in-process configuration is disabled, missing or ambiguous. Lookup errors fail closed with a redacted internal code. This is not a grant, network authorization, provider health failure or a replacement for #1564's explicit snapshot check. No additional cache or listener.

Regression candidates use the actual persistent manager and captured endpoint objects across disablement and reload, all four transport modes, and mutation after client entry but before stream handoff. Unbound host endpoint behavior is preserved. No local tests executed. #1564 touches the same transport module at separate hunks; reconcile and require fresh integrated evidence after either merges. Remaining boundaries: registry fallback filtering, custom endpoint identity admission, already acquired compatibility adapters, independent worker freshness, and work already handed to the server. No production activation.

## Registry selection and observed health retirement

Project the configuration-bound Ollama decision through existing endpoint reads/listings and status, including compatibility aliases, without mutating the original registration. Preferred and automatic candidate selection exclude disabled projections. Observed disablement retires existing health identity; re-enablement receives a fresh token. Missing configuration/lookup errors fail closed. This does not detect unobserved transitions, cross-worker changes or calls through previously acquired legacy adapters. The existing mapping regression suite covers restart, fallback, status, listing and health token behavior. Authored, not locally tested.

## Live probe dependency prerequisite

Run 49265039547 stopped during KCHAT-SEC-04 before semantic calibration with a redacted ProviderExecutionError. Source audit shows the host probe installed HTTP/schema packages alone while the new config import requires YAML and dotenv plus base config dependencies. Use a focused requirements/ci profile in both live workflow jobs and test the actual canonical configuration lookup before daemon execution. This is a likely cause, not confirmed by the redacted failure. Trigger live acceptance on bound configuration or dependency changes. Cancellation, attribution and semantic assertions remain unchanged.

## Retained compatibility adapters

The existing HTTP enablement guard now accepts the bound provider identity and is reused by the Core compatibility client and legacy SDK adapter. Raw-client locality denial still precedes enablement; SDK generation, streaming, embedding and model-list retry attempts recheck immediately before the SDK invocation. The legacy generation-based health probe checks enablement before its request; it is not converted into a governed inference path by this slice. Legacy registry fallback checks bound Ollama enablement before the credential-free shortcut, and fixes the provider name on bound adapter construction to prevent an init override from erasing that identity. Regression candidates exercise retained references, disabled generation/embedding/health, denial before a retry, and legacy fallback. SDK direct access, alternative provider names, cross-worker consistency, general provider authorization and in-flight work remain separate. Tests authored; no local or live test execution claimed.
