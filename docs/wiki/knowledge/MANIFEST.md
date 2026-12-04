# Knowledge subsystem manifest

Status: proposed architecture; inherits parent manifest and existing runtime contracts. No permission, dependency or runtime registration is granted by this document.

## Invariants
1. One original file authority: ArtifactStore. One canonical schema owner: Supabase migrations. No independent storage/index service.
2. One document processing boundary: qualify Docling as the advanced parser; reuse lightweight deterministic parsing for eligible simple formats. Crawl4AI owns governed web acquisition. No unnecessary double parsing.
3. Separate conversation-only context, durable knowledge and cognitive memory. Explicit collection membership; no automatic long-term indexing, training or persona learning from uploads.
4. Model Runtime owns governed inference/embeddings. No hash, zero or incompatible vectors published as semantic-ready. Use PostgreSQL FTS and pgvector with source revision and embedding-space identity.
5. RuntimePolicy owns authorization, CORTEX intent, ChatRuntime evidence composition, existing execution gate actions; parser cannot grant rights. NeuroRecall keeps memory semantics; reuse domain-neutral ranking without masquerading document chunks as memories.
6. Shared document evidence contracts across chat, agents, search and plugins. File Explorer owns file navigation; Content Intelligence consumes authorized bounded evidence. Persona/style consent is separate.
7. Docker-only supported provisioning, CPU baseline, independent ARM proof, local verified model assets, no hidden download or hosted parsing, isolated resource-bounded processing. No extra public service, arbitrary code execution, or separate runtime by default.
8. License eligibility applies to code, exact model revisions, native binaries, OS packages and actual redistribution bundles. Unknown terms are not approved. No full LlamaIndex, Docling Serve/Graph/Agent/MCP or duplicate worker by default; measured gaps only.
9. Real stage receipts, provenance, immutable revisions, atomic publication, cancellation, retry, revocation and deletion. UI reflects backend truth; no fake ready or progress.
10. Source-first maintenance, exact-head executable acceptance, no bypass of gates. Initial qualification harness is not production support.

The [development sheet](../../development/KAREN_KNOWLEDGE_DEV_SHEET.md) contains the detailed decisions and unresolved audits. Changes to these invariants require reviewed ADR and proof.
