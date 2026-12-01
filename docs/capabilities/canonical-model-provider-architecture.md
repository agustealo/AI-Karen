# KMODEL-CANON: Canonical model provider architecture

Status: architecture decision; implementation and live acceptance remain gated. Production deployment HOLD.

## Authority and execution

CORTEX recommends; RuntimePolicy authorizes; ChatRuntime orchestrates; ExpressionGateway admits eligible engines; Model Runtime owns registry, routing, discovery, health and capabilities; canonical provider execution owns compatible HTTP transport. ResponseValidator validates application judgments. No second inference runtime or provider registry is permitted.

## Compatible providers

Reuse the OpenAI-compatible transport for Ollama, OpenAI, vLLM, LM Studio and other endpoints when their actual protocol and capabilities permit. Provider-specific inventory, installation, removal, health and discovery adapters remain appropriate. Provider names alone do not establish feature compatibility. Do not delete existing paths before tracing callers, config, deployment and tests.

## Structured inference

Response contract → ExpressionTask.response_schema → ExpressionGateway → OpenAICompatibleEngine → canonical provider execution → HTTP response_format → provider → strict application validation.

Require endpoint structured_output capability. Reject incompatible engines, unsupported structured streaming and invalid schemas before dispatch. Never silently downgrade to unconstrained generation. Preserve original authenticated scope, policy issuer, model identity, execution meter, duration, external destination restrictions and attribution. Do not log candidate content or secrets. A schema-valid response is not proof of semantic correctness; independently validate evidence identities, labels, completeness and candidate binding. Conditional premise support is not independent factual verification.

## Source baseline

PR #1432, inspected revision d20b696f3610a61a6684358edf3bd16f2466f637: core/expression/contracts.py, core/expression/gateway.py, core/expression/engines/openai_compatible_engine.py and core/model_runtime/provider_execution.py contain the structured task and transport path. core/runtime/chat_runtime.py assessment consumer does not yet supply response_schema at that revision. services/response/response_contracts.py owns the typed assessment bindings; response_validator.py owns strict judgment acceptance. Paths are relative to src/ai_karen_engine/. This is a source observation, not live execution proof.

## KIQ-A03E3C: Semantic qualification boundary (design, not implemented)

Source audit at a2f9c56f6844178a7ab9a333312fbffbb8ab83ae: ProviderRegistryService owns endpoint registration, capability resolution and registered model names. Its opaque registration identity fences endpoint replacement and observed destination drift within the process. It is not a durable model revision, a weight digest, a qualification receipt or an authorization grant. ModelInfo.capabilities and metadata are registration inputs, not observed semantic evidence. get_registered_models/is_model_available compare names; discover_openai_compatible_model_ids returns IDs only. None of these observations establishes immutable model identity.

Live evidence: Ollama runs 46347355482 and 46348676410 passed ordinary authenticated settings-to-default inference with qwen2.5:1.5b-instruct-q4_K_M, but the existing three-case semantic calibration failed missing_information (expected insufficient_evidence; observed supported then contradicted). Both runs passed direct_support and explicit_conflict. Do not promote these results to general model qualification or independent verification. Retain the exact calibration cases and strict acceptance; positive durable verification was not reached.

Design requirements: reuse Model Runtime inventory and eligibility ownership, not a parallel registry. Audit existing provider-specific revision/digest discovery and durable evaluation evidence owners before choosing a persistence contract. Bind any future qualification to actual endpoint/credential scope, exact observed model revision, engine, assessment contract and evaluation suite versions, material inference configuration and evidence freshness. Only a governed evaluation publisher may establish qualification; caller-supplied metadata, configured hints, model names, health, protocol compatibility and a schema-valid judgment cannot grant it. Fail closed for absent, failed, stale or mismatched qualification. Preserve ordinary chat availability. An alternate assessment target requires original policy authorization, scope, destination checks and shared meter; never silently switch models or grant execution from a qualification receipt. Qualification does not replace candidate-bound validation or establish factual truth.

Outstanding: identify existing revision and evaluation persistence owners; prove publication authority, invalidation, tenant isolation, admission and fallback with adversarial tests and real execution. No qualification runtime, schema migration or durable store is introduced by this decision.

## Acceptance and sequence

1. Audit current registry capability provenance and all inference callers; distinguish declared, wired, reachable and proven.
2. Define schemas in existing response contracts; bind them in the existing assessment execution path. Preserve strict parsers and authorization. Test both premise and research judgments, unsupported endpoints, malformed responses and binding mismatches.
3. Verify actual HTTP schema propagation and genuine Ollama execution using original provider/model and budget; demonstrate nonstream and buffered-stream consumer paths and durable receipt integrity. Do not weaken gates to accommodate small models.
4. Reconcile competing transports only after dependency and compatibility audit. Record exact revision, commands, results and blockers in the existing execution ledger. Fresh exact-head CI and live acceptance are required; merge is not deployment.

## Upstream references

- https://docs.ollama.com/api/openai-compatibility
- https://docs.ollama.com/capabilities/structured-outputs
- https://github.com/agustealo/AI-Karen/pull/1432
