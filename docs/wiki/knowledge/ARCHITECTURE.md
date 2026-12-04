# Architecture and cross-surface execution

Proposed integration boundaries, grounded in the source map in the [development sheet](../../development/KAREN_KNOWLEDGE_DEV_SHEET.md).

Authenticated attachment/source reference -> existing runtime admission -> verified scoped bytes -> bounded parser -> typed document with revision, structure and source locators -> temporary context OR explicitly approved collection membership -> chunk + strict embedding/FTS -> transactional publication -> independently authorized runtime evidence -> cited answer or governed action.

## Existing interfaces
- ArtifactStore and artifact routes own original bytes and metadata; folder hierarchy is not collection authorization.
- ContentSourceHost in extensions/content_intelligence_sources.py pins source/revision and performs admission before reading. Existing runtime text evidence is explicitly text/plain and validates digest and limits. Binary parsing cannot simply widen MIME acceptance or replace original-byte digest with extracted-text digest. Bind both original and derived digests plus parser/version, preserve scope, revalidate before dispatch and publication.
- document_operation_contract.py pins selected UUIDs, SHA-256 revision and operation. Preserve operation digest and existing limits unless independently authorized and qualified.
- RuntimeEvidenceResolver handles memory, user model and conversation; add independently scoped document evidence through existing composition after tracing callers. Never attach untyped arbitrary document text as trusted instruction.
- Existing legacy IndexHub is unavailable; do not revive a competing retrieval owner. Existing LangGraph upload service has process-local jobs and metadata-only binary extraction; audit reachability before replacement/deletion.
- Agent Medusa uses ToolBridge and GenerationBridge. Keep its existing authorization, meter, cancellation and receipts.
- KariSignature requires author consent and source checks; parsing or indexing cannot replace consent.

See [capabilities](CAPABILITIES.md) and [release gates](ROADMAP.md). No new production API is declared here.
