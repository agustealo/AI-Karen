# Responsibility map

These are design boundaries. Trace the active caller, registry, policy, execution, persistence and tests at the working revision before asserting reachability.

| Responsibility | Start the source search here |
| --- | --- |
| Selection and authorization | CORTEX recommends, RuntimePolicy authorizes, ActionExecutionGate governs actions |
| Conversation and inference | ChatRuntime coordinates, Model Runtime owns providers and fallback |
| Delegation | Agent Medusa coordinates agents |
| Memory | MemoryFormation selects writes, NeuroVault manages persistence, NeuroRecall retrieves |
| Storage | PostgreSQL and pgvector own durable retrieval, Redis handles scoped transient state |
| Schema and web search | supabase/migrations/ owns schema changes, SearXNG handles web search |

Trace tenant and actor through every effect. Keep API handlers thin and UI state grounded in backend results. Record mismatches in the relevant domain ledger.
