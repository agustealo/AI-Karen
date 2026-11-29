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

## Acceptance and sequence

1. Audit current registry capability provenance and all inference callers; distinguish declared, wired, reachable and proven.
2. Define schemas in existing response contracts; bind them in the existing assessment execution path. Preserve strict parsers and authorization. Test both premise and research judgments, unsupported endpoints, malformed responses and binding mismatches.
3. Verify actual HTTP schema propagation and genuine Ollama execution using original provider/model and budget; demonstrate nonstream and buffered-stream consumer paths and durable receipt integrity. Do not weaken gates to accommodate small models.
4. Reconcile competing transports only after dependency and compatibility audit. Record exact revision, commands, results and blockers in the existing execution ledger. Fresh exact-head CI and live acceptance are required; merge is not deployment.

## Upstream references

- https://docs.ollama.com/api/openai-compatibility
- https://docs.ollama.com/capabilities/structured-outputs
- https://github.com/agustealo/AI-Karen/pull/1432
