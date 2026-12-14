# KAPI-01B.3B — Legacy cache retirement and quarantine

Candidate. Base `3803abaa014961a092df59f536f77e02f8d82d44`. Production hold unchanged.

## Evidence

#1568 exact head 968307a0a43cfc0cd64fbfab7d5a22ff80cb6809:
Main Quality run 49266804786, backend job 151574537397, census step 5
passed. Checked-out merge revision c888dfbe4c67a56093bb07d31621fe4b94ffa485.
Reviewed the entire selected-symbol output (212 lines including header and
footer). TokenValidationCache, ProviderHealthCache, RequestDeduplicator,
their factories and aggregate cleanup/stat helpers have no tracked source,
test or configuration references outside their owner; documentation and
census patterns are not callers. Remove those unused classes and factories.
Retain MemoryCache because services/audit/deduplication.py uses it. Retain
IntelligentResponseCache/get_response_cache while #1565 remains unmerged.
ConversationService imports get_cache_service without a single use in its
source; remove the unused import only. Do not remove conversation sessions.

Census identified actual import/construction edges from optimization/
integration_orchestrator.py and orchestration/reasoning_preservation_layer.py
to integrated/smart cache. Core convergence test explicitly requires the
integrated module path. Do not delete those modules or claim live wiring
absence. Integrated wrappers call get_cached_response/cache_response,
which SmartCacheManager does not implement. Further caller/lifecycle work
required. No replacement wrapper or parallel authority introduced.

## Quarantine

SmartCacheManager previously opened smart_cache.pkl with pickle.load,
wrote response and usage-pattern data to disk and compressed response
objects into pickle bytes without a demonstrated decode contract. It
also fabricated predicted responses for warming. Disable legacy disk
save/load (return false), predicted warming (zero entries), and pickle
compression (zero entries); remove executable serialization imports and
prediction helper. Keep public signatures and existing memory management
for compatibility. No files are opened, migrated, overwritten or deleted;
cache directory is no longer created on construction. Legacy files remain
untouched for authorized local disposition. Do not restore them with pickle.
No claim of safe remaining semantic reuse or integrated wrapper behavior.

## Proof and limits

Existing Main Quality runs five new quarantine regression tests. Exact-head
CI and independent review pending. No live Docker/DB/Redis proof. No
untracked/external/dynamic consumer absence claim. Git reference scan
is lexical evidence, not a complete import graph. Retired helpers have
no tracked direct references; external consumers could require migration.
Remaining generic SQL/Redis result cache and legacy optimization callers
must be traced before their retirement. No persistent data deleted.
