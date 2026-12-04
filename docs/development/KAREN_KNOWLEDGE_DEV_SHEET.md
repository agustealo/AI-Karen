# KKNOW | Karen Knowledge: authority, lifecycle and Docker delivery

Status: PROPOSED / source audit; no runtime implementation, test pass or release claim.
Baseline: main@ed02bc348f967cabfe9e8955572150696a61b9dd.
Parent contracts: [Project manifest](PROJECT_DEV_MANIFEST.md), [Architecture](ARCHITECTURE_AUTHORITY.md), [Consumer experience](CONSUMER_EXPERIENCE_CONTRACT.md), [Search architecture](../wiki/intelligent-search/01_ARCHITECTURE_OWNERSHIP.md).

## Product mandate
First-class Knowledge workspace across Chat, Intelligent Search, agents and Library. Add existing artifacts, files/folders, permitted websites and eventually authorized connectors; search/read/ask within selected collections; inspect citations; refresh, retry, export, revoke and delete. Docker Compose is the supported provisioning and deployment path; no host Python, OCR installation, separate vector database administration or mandatory hosted parser.

## Source audit and reuse decisions
| Source | Observed at baseline | Decision |
| --- | --- | --- |
| src/ai_karen_engine/services/database/repositories/artifact_store.py | Canonical artifact identity, owner/tenant, digest, conversation binding, upload/download and folder contracts | Reuse binary authority; no duplicate bytes per collection by default |
| src/ai_karen_engine/api_routes/artifacts.py | Authenticated upload, trusted principal, lifecycle and owner checks | Reuse eligible ingress; audit binary attachment admission before broadening |
| supabase/migrations/20261125040000_77_artifact_folder_foundation.sql | Owner-scoped folders and mutation fences | Reuse organization; folders are not grants or knowledge collections |
| src/ai_karen_engine/tools/documents/documents_tool.py | Basic PDF text, DOCX paragraphs, HTML extraction, rudimentary Markdown | Trace callers; converge parsing behind one governed adapter; do not remove authoring dependencies prematurely |
| src/ai_karen_engine/services/tooling/internet_capability_service.py | Governed discovery/crawl, ranking and article persistence | Reuse acquisition and explicit promotion to knowledge |
| src/ai_karen_engine/services/search/article_document_service.py | Scoped saved articles | Reuse source references; saving is not indexing |
| src/ai_karen_engine/services/knowledge/index_hub.py | Retired compatibility surface, explicitly unavailable | Do not revive as another index owner |
| src/ai_karen_engine/api_routes/knowledge/knowledge.py | Knowledge search delegates to legacy organizational routing/IndexHub | Trace registration/callers; reconcile existing ingress with canonical service; no competing public route |
| src/ai_karen_engine/core/memory/retrieval/retrieval_router.py | STM/graph MemoryEntry candidates, not document ingestion | Reuse domain-neutral primitives; never disguise document chunks as memories |
| src/ai_karen_engine/core/memory/retrieval/neuro_recall.py | Memory candidate selection, ACL, ranking/fusion | Preserve memory semantics; audit reusable ranking and runtime evidence contracts |
| src/ai_karen_engine/core/model_runtime/embedding_manager.py | Legacy methods can emit simple/hash/zero fallback vectors | Require strict provenance-bearing semantic embedding contract; no fallback vectors labeled semantic-ready; audit cache scope |
| src/ai_karen_engine/services/job_service.py | Durable multi-step automation service | Audit existing worker/claim/checkpoint infrastructure; do not introduce another generic job runtime |
| requirements.txt | Crawl4AI, LangGraph, PyMuPDF, PyTesseract, docx2markdown; no Docling or LlamaIndex declaration | Dependency candidates only; resolve and test before installation |
| Dockerfile; docker-compose.yml; deploy/compose/docker-compose.prod.yml | Existing build targets, model mounts, API/web deployment, optional training worker | Reuse container build/config patterns; verify CPU/ARM and production overrides; training worker is not assumed to be ingestion worker |

## ADR KKNOW-01: local document processing, native retrieval
Proposed: Docling for advanced conversion/layout/OCR/table understanding and native hierarchical/hybrid chunking. Use lightweight existing converters for simple input only where measured and behind the same contract. Crawl4AI owns governed web acquisition. Parsing output is inert structured content, never instructions or permission. Use existing Model Runtime for embeddings, PostgreSQL/pgvector/FTS for durable retrieval, reusable ranking primitives and ChatRuntime for context and synthesis. LangGraph only for genuinely branching/resumable work. LlamaIndex integration is optional, separately installed; do not add the llama-index umbrella, independent vector stores, agents, embedding defaults or LLMs. Consider llama-index-core or narrow transforms only after a benchmark demonstrates a missing capability with acceptable dependency/image/security cost. No hosted parsing requirement. References: https://docling-project.github.io/docling/concepts/chunking/ and https://docling-project.github.io/docling/usage/advanced_options/ .

## Authority and data boundaries
- ArtifactStore owns original bytes and artifact lifecycle. Knowledge owns collection membership, source revision, typed parsed documents, chunk provenance and index publication. Schema authority remains supabase/migrations. Exact tables and interfaces require a complete schema/caller audit before implementation.
- NeuroVault/MemoryFormation own memory mutations. NeuroRecall owns memory selection; reusable domain-neutral retrieval/ranking may serve documents without converting them to MemoryEntry. ChatRuntime composes independently authorized memory and document evidence. Disabling memory must not disable explicitly authorized document retrieval. Knowledge contents do not become personal facts automatically.
- RuntimePolicy owns scope, eligibility and approval; CORTEX decides intent/capability, never grants. Existing execution gate and runtime execute. Parser does not download URLs, authorize, persist or route models. Govern web acquisition and connectors separately, pass verified bytes to parser.
- Distinguish private owner, project membership and explicitly shared ACL. Project scope requires a verified existing project authority or a separately accepted scope design, never trust client IDs. Folder membership is not ACL. Enforce scope at source admission, job claim, every retrieval, prompt dispatch, citation read and publication. No external provider receives private data unless policy permits.
- Source record binds canonical artifact ID or authorized URL and observed final URL, content digest, retrieval/upload time, media type, immutable revision, parser/config and chunker versions, source locators and access revision. Chunk identity includes source revision and stable locator; embedding identity includes real model/revision/dimension and normalization. Do not mix embedding spaces.
- A collection is a logical membership, not a duplicated file store. Dedupe within authorized scope only; no cross-tenant existence leaks. Remove membership independently of deleting underlying source. Revocation/deletion invalidates derived content, vectors, FTS, graph references and caches; preserve valid independent memberships under policy. Explicit export includes allowed originals and provenance, not foreign metadata.
- Source text remains untrusted; safe Markdown renderer, no raw executable HTML; no remote images or arbitrary parser network fetches. Citation carries revision/page/section/table/row/line where supported, exact source excerpt; distinguish missing locator.

## User intent and consumer experience
Attachment use choices: conversation only (default non-library, bounded context and retention governed by existing attachment policy); project knowledge (explicit project and membership); my knowledge library (explicit collection). No automatic permanent indexing from ordinary attachment or web search. Temporary document context may use bounded ephemeral retrieval without persistent library membership. Explain retention honestly: conversation-only does not imply immediate deletion of chat artifacts. Explicit promotion reuses source reference and checks ACL.
Library supports add/upload/import, search, scoped Ask Karen, source reader and citations, status/filter, refresh/retry, export/remove and access controls. Shared collections follow policy and authorized principals. No inert controls or fake counts. Agents/Search/Chat use the same contracts, not independent indexes or uploads. Preserve accessible navigation, keyboard, loading/empty/failure and responsive states.

## Indexing lifecycle
Admit -> acquire/verify source -> parse -> chunk -> embed -> validate -> publish -> verify searchable. Persist stage receipts, actual counts, safe error codes, timestamps, revision, lease/attempt and cancellation. Distinguish queued, running, blocked, failed, cancelled, searchable lexical-only and semantic-ready. Progress based on observed stages and known totals, not timers. Keep prior authorized revision until successful replacement; atomically publish complete validated generation; fence stale worker leases and revoked sources. Never publish incomplete or fallback/hash/zero embeddings as semantic-ready. Failed embeddings may permit explicit lexical-only state with genuine FTS evidence. Changed parser/model/config triggers controlled reindex, not silent mixing. Idempotency binds actor/scope/source/revision/options; crash/retry/replay does not duplicate published chunks. Cancel and restart preserve durable receipts; stage temporary files cleaned. No automatic indexing of arbitrary folders, domains, connectors or source links.

## Docker deployment requirements
- Existing root Compose and supported production Compose overlay are deployment owners. Integrate through reviewed image targets/profiles; no separate install script requiring host Python, Java, OCR, browser or vector DB. Docker/Compose and supported host hardware/driver prerequisites remain explicit. Provision existing local Supabase/PostgreSQL stack using its existing authority; do not create a second database instance. Initial image/model acquisition may need network; offline parsing, indexing and retrieval must work after provisioning. Web imports still require approved network access.
- Prefer library adapter plus bounded isolated processing worker; reuse existing durable claim/dispatch authority where eligible. A dedicated private container only if isolation/resource evidence requires it; no public parser API, Docker socket, host filesystem traversal, generic queue or extra Redis instance. No implicit host GPU requirement. Use existing model asset root/config and immutable verified model artifact manifests; prefetch via authorized setup/model management, mount read-only into parser, no implicit first-use downloads or remote code. Separate parser assets from model inference registry entries as appropriate without creating competing inventory. Enforce dependency lock/versions, license and supply-chain checks, platform image build and actual SDK imports. No assumed latest SDK compatibility.
- CPU baseline; verify linux/amd64 and linux/arm64 independently, native OCR/layout dependencies, RAM/CPU/temp disk limits, headless libraries, cancellation and timeout. GPU optional after compatibility proof. Non-root worker, restricted network, read-only root where supported, bounded scratch, no secrets in parser inputs; prevent zip bombs/path traversal, encrypted/unsupported docs, excessive pages/pixels, MIME spoofing and hostile PDFs. Worker receives authorized scoped references/bytes through existing contracts; no broad mounts or privileged service.
- Existing storage persists original objects, indexed revisions and model assets across restart. Health distinguishes dependency import, asset availability, worker readiness, DB schema, semantic readiness and current job status. No healthy status inferred from container running. Existing metrics/audit with redaction. No external hosted parsing or vector service required.
- Verify actual canonical Compose commands and resolved config for CPU and supported ARM targets before publishing setup instructions; do not treat example compose commands as executed.

## Delivery slices / evidence ledger
All below NOT_RUN unless explicit source audit noted. No dependencies, runtime code or schema changed by this contract.
| Slice | Deliverable and exit proof |
| --- | --- |
| KKNOW-01A | Source/ownership audit (initial sources above inspected); trace full artifact, project, attachment, strict embedding, FTS/vector, runtime evidence, job and knowledge route callers; reconcile open PRs and docs; identify canonical extension points |
| KKNOW-01B | Docling SDK/image qualification: pinned dependency resolution, CPU and ARM actual builds/imports, offline asset install, bounded isolated parse, fixtures for digital/scanned PDFs, tables, DOCX/XLSX/PPTX/HTML/MD/TXT; compare extraction fidelity and resource usage to existing converters; no blanket library removal |
| KKNOW-02 | Typed source/collection/chunk/provenance and durable indexing contracts; migrate via canonical Supabase schema only after inventory; real PG transactional publish/retry/revocation/ACL proof |
| KKNOW-03 | End-to-end artifact -> parser -> chunk -> strict embedding -> FTS/vector -> authorized cited answer; actual model and DB; no fake semantic fallback |
| KKNOW-04 | Library UI and existing attachment controls; signed-in browser journey upload/use-only/promote/search/cite/retry/delete; truthful statuses, keyboard, responsive |
| KKNOW-05 | Crawl4AI website acquisition -> shared ingestion; bounded sitemap and refresh policy, robots/egress, source revision and idempotent reindex |
| KKNOW-06 | Authorized project/shared/agent/connector use, source-bound exports and revocation; no unproven grants |
| KKNOW-07 | Production Compose first boot/restart, offline query, ARM/CPU resource benchmarks, security, restore/deletion and target-host acceptance |

Acceptance requires real parser output with page/table/heading fidelity, source-backed retrieval across paraphrases and exact terms, model outage with honest lexical degradation, unauthorized collection/tenant/project denial, stale/revoked source rejection before publication, no memory pollution, index retry/restart continuity, source change/delete fences, isolated parser hostile-input tests, and real signed-in journeys. Record revision, commands, image/platform, fixture and metrics. Mocks cannot certify real parser/model/PG/browser. No production release until exact-head gates and deployment acceptance. No threshold or gate weakening.


## KKNOW-01A.1: First-class Document Intelligence and commercial qualification (2026-12-04)
Reverified main ed02bc348f967cabfe9e8955572150696a61b9dd. Open #1482 (plugin deadlines), #1483 (this plan), #1484 (OpenSandbox docs). No assumed merge or deployment. Source audit and upstream capability review only; all proposed integration acceptance NOT_RUN.

### Consumer convergence
| Inspected consumer (under src/ai_karen_engine) | Observed implementation | First-class integration |
| --- | --- | --- |
| extensions/plugins/content-intelligence/{handler.py,engine.py,plugin_manifest.json} | v0.2.0 stateless analyze/search/compare, bounded invocation text, persistent_index=false, llamaindex_enabled=false, no memory/user-data/network permissions; disabled by default | Reuse useful deterministic operations via host-authorized parsed evidence; add section/table/revision comparison; no direct file grants or independent index |
| core/runtime/document_operation_contract.py | UUID + SHA-256 revision selection, max 12 references, bound operation digest | Extend typed operation/selection contracts after caller audit; preserve replay and deadline fences |
| extensions/plugins/file-upload/handler.py | Admission-only, transfer_available=false, direct run/hook denies | Host remains upload/storage authority; prove binary admission, no plugin bypass |
| File Explorer / ArtifactStore / folder migration 77 | Existing file organization and artifact references | Reuse source viewer/actions; collections reference files, folders are not ACLs |
| core/runtime/chat_runtime.py; core/runtime/evidence_resolver.py | Attachment admission and attached-document intent; evidence resolver handles memory/user-model/conversation | Independent document evidence domain through existing runtime; no MemoryEntry coercion, no widening fallback |
| core/langgraph_orchestrator/context/file_upload_service.py | Local filesystem, in-memory jobs, binary metadata-only extraction and text keyword lists labeled indexed | Transitional candidate; trace callers before migration/retirement; do not extend a second ingestion owner |
| services/artifact_writing_style_source_authority.py; services/formatting/karisignature_sample_analysis.py; services/persona/persona_service.py | Artifact ownership/digest + separately issued consent and live rechecks, style proposal and persona authority | Supply authorized faithful sample text; indexing consent is NOT style analysis, imitation or use consent; no automatic persona mutation |
| agent_medusa/specialists/{researcher_specialist,analyst_specialist}.py | Governed ToolBridge web_search and GenerationBridge, receipts required | Add scoped document/collection evidence via existing bridges/plan/meter; no agent-owned parser/index or direct actions |
| Intelligent Search / article service | Crawled article and evidence references | Explicitly promote source revision; linked PDFs via governed acquisition; avoid duplicate parsing of HTML |
| Channels/connectors/automation | Existing authorities; document path not proven here | Later authorized attachment import and document-triggered workflows; no silent ingestion/action |
| OpenSandbox #1484 | Open proposal only | Evaluate shared isolation contract, no arbitrary code execution dependency for parsing |

### Docling capability profiles
Choose smallest released, pinned SDK/extras after dependency resolution. Upstream docling-slim packaging is a candidate; verify exact release extras/wheels/APIs. Keep versioned DoclingDocument internally where useful; expose Karen-owned stable structured document/evidence contract, safe Markdown and source locators.
| Profile | Capabilities and admission |
| --- | --- |
| Basic/default | Embedded PDF text, headings/reading order, DOCX/PPTX/XLSX/HTML/MD/TXT, Markdown/JSON, hierarchical and tokenizer-aware hybrid chunks; test format-specific locator fidelity |
| Advanced standard | OCR scanned PDFs/images, layout, table fast/accurate, cell/page coordinates and confidence where supported; select by quality/intent; preserve originals and uncertainty |
| Selective enrichment | Code/formulas, figure classification/descriptions, VLM parsing, chart-to-table/summaries where released; bounded local model eligibility and provenance; remote services/external plugins off by default; generated chart code inert |
| Specialized formats | Email EML/MSG, ICS, EPUB, LaTeX, JATS, USPTO, XBRL, iWork, media transcripts where supported; qualify separately; existing speech/media and connector authorities take precedence |
| Structured extraction | Karen-owned versioned schemas for invoices, receipts, forms, contracts, statements; reviewable values with units, row/page citations, deterministic validation, no consequential action without separate authorization |
| Graph candidates | Evaluate Docling Graph schema-directed extraction only; validated proposals feed existing PostgreSQL graph/evidence authority, no separate graph DB or automatic fact publication |
| Optional ecosystem | docling-serve/MCP/agent/skills/pipelines/jobkit, docling-rs, LlamaIndex Core: no default installation. Consider narrow measured gap only, audit runtime/worker/retrieval duplication and licenses |

### Proprietary product use cases (proposed)
Private document analyst: exact citations, page/table reader, semantic and exact search, cross-document and revision comparisons. Enterprise knowledge packs: scoped SOPs, policy manuals, product docs and offline deployments; policy docs are evidence, not runtime permission. Business intake: validated invoices/receipts/estimates, draft records, explicit action approval, no automatic payment. Contract/compliance review: clauses, deadlines, conflicting revisions and missing terms, no automatic signature or legal certification. Engineering/research: code/formulas, technical specifications, figure/chart evidence and source-backed claim comparisons; no execution of extracted code. KariSignature: consented style samples and brand guide reference, with separate style-use grants. Agent work: source-bound draft reports and validated structured artifacts, receipts and cancellation. Confidential deployments: local processing, scoped data, revocation and air-gapped operation after provisioning; no unearned compliance certification. Content rights/privacy separate from parser license.

### Commercial licensing and distribution gate
Root LICENSE is MPL-2.0; LICENSE-commercial.txt offers separate paid commercial terms. File-level MPL obligations apply to covered distributed files unless valid alternative grant applies. Commercial template does not establish contributor relicensing rights or grant third-party rights. Verify contributor rights chain, executed agreements and contact placeholder with owner/counsel.
| Component | Preliminary upstream license / decision |
| --- | --- |
| Docling, Core, Parse, docling-ibm-models code | MIT; commercially compatible in principle with notices; exact wheels/native/data licenses pending |
| Docling Graph; LlamaIndex Core | MIT; optional only, individual integration licenses/dependencies reviewed |
| docling-project/docling-models | Card lists CDLA-Permissive-2.0 and Apache-2.0; map each exact artifact and revision to applicable license, preserve required terms |
| Granite-Docling 258M | Apache-2.0 model card; candidate only, pin and review actual weights/tokenizer |
| Other OCR/VLM/layout/table/chart models, language packs | Unqualified; upstream includes models with modified OpenRAIL-M terms; deny unknown/restricted commercial eligibility until reviewed |
| Existing PyMuPDF/MuPDF | AGPLv3 or commercial; requirements.txt declares pymupdf; proprietary release gate until actual bundled dependency/callers and commercial rights or compliant replacement reviewed. No assertion of existing infringement. Docker isolation is not a license exemption. |
| Existing Crawl4AI | Upstream Apache-2.0 with attribution language; inspect exact 0.8.6 license/NOTICE and comply |
| Existing chunkr_ai, docx2markdown, OCR/PDF/Office/media | Trace actual callers, resolved versions, service terms and dependencies; do not assume license or retire before proof |

Require per-profile resolved Python + OS/browser/native dependency SBOM, model hashes/revisions/tokenizer/data license inventory, notices, required source offer, use/redistribution/hosted-use policy decisions, deny unknown license by default. Review actual CPU/ARM/GPU images and offline bundle; counsel review for commercial distribution; no blanket legal clearance. Preserve third-party ownership/notices and customer data rights.

Upstream sources checked 2026-12-04:
- https://github.com/docling-project/docling ; https://github.com/docling-project/docling-core/blob/main/LICENSE ; https://github.com/docling-project/docling-parse/blob/main/LICENSE ; https://github.com/docling-project/docling-ibm-models/blob/main/LICENSE
- https://docling-project.github.io/docling/getting_started/installation/ ; https://docling-project.github.io/docling/usage/supported_formats/ ; https://docling-project.github.io/docling/usage/enrichments/ ; https://docling-project.github.io/docling/reference/pipeline_options/ ; https://docling-project.github.io/docling/usage/model_catalog/ ; https://docling-project.github.io/docling/concepts/chunking/ ; https://docling-project.github.io/docling/usage/advanced_options/
- https://github.com/docling-project/docling-graph/blob/main/LICENSE ; https://github.com/run-llama/llama_index/tree/main/llama-index-core
- https://huggingface.co/docling-project/docling-models ; https://cdla.dev/permissive-2-0/ ; https://huggingface.co/ibm-granite/granite-docling-258M
- https://pymupdf.io/licensing ; https://www.mozilla.org/en-US/MPL/2.0/FAQ/ ; https://github.com/unclecode/crawl4ai/blob/main/LICENSE

### Revised execution gates (supersede earlier ordering where different)
1. KKNOW-01B.0: finish caller/registry and ownership trace, resolve exact SDK/profile dependency/asset inventory and license risks. Audit PyMuPDF, Chunkr, legacy file upload and actual extraction paths; reconcile #1482/#1484 without duplicating.
2. KKNOW-01B.1: qualify smallest Docling CPU image and selected offline OCR/layout/table assets; independent ARM build/run. Reconcile existing torch==2.8.0+cpu and CUDA build profiles; no second torch stack or blanket upgrades. Isolated bounded parsing with no network or source mutation. Measure startup, latency/throughput, peak RSS, image and model storage.
3. KKNOW-01B.2: compare native chunks and advanced enrichments to labeled fixture baseline: reading order, headings, table headers/cells, OCR, code/formula, locators, chart numbers, failure detection; hostile inputs, resource caps, actual cancel/termination. Prespecify thresholds before evaluation.
4. KKNOW-02/03: canonical scoped source/collection revisions, one durable claim path, strict real embedding plus FTS/vector and cited runtime evidence. No false semantic fallback, memory pollution or duplicate stores.
5. KKNOW-04: signed-in attachment-only analysis and explicit promotion, Knowledge/File Explorer/Content Intelligence integration; truthful stage receipts, accessible source viewer and compare.
6. KKNOW-05/06: web, agents, project/shared/connector and separately consented persona/style use; live ACL and revocation at inference/publication; separate read/index/style/action eligibility.
7. KKNOW-06B: advanced proprietary workflows and specialized formats as independently qualified vertical slices, validated outputs and explicit approval for consequential actions.
8. KKNOW-07: exact-head Docker production CPU/ARM, offline restart/reindex/restore/delete, real browser and per-profile licensing/redistribution evidence; no release claim before gates.

Evidence: pinned source inspection and upstream documentation/license review only. Caller completeness, resolved dependency lock, model manifest, container build, benchmarks, migration, actual inference, browser and legal sign-off remain NOT_RUN. No runtime/dependency modifications in this planning PR.

## KKNOW-01B.0 / 01B.1a advancement (2026-12-04)

[Wiki and manifest](../wiki/knowledge/README.md) established; [continuity](../wiki/knowledge/CONTINUITY.md) owns the active checkpoint. Current source confirms ContentSourceHost runtime attachment evidence is text/plain with original-byte digest verification, not arbitrary binary support. Existing plan and operation digest fences remain intact. Docling Slim 2.152.0 chosen as a published qualification candidate (not latest or production approved); upstream metadata and wheel digest recorded in continuity. Added isolated model-free Markdown/table/hierarchical-chunk Docker fixture and scoped proof workflow. Actual execution NOT_RUN at authoring; local Docker unavailable and GitHub clone DNS failure observed. No changes to production dependency profiles, runtime, migrations or global manifest (overlap with #1484). Next inspect exact-head CI and resolved dependency inventory before PDF/OCR, ARM and license qualification.

## KKNOW-01B.3: merged foundation, native PDF and retirement gate

PR #1483 merged at c0b17153e960b0533fd8aea6e633d8bc365fa30c, exact head 36e9ff4708877edeca04563ed5f15b7ce03aee5c with Main Quality, DEV_FAST, isolated Markdown and independent review passed. Main post-merge quality pending at inspection. New isolated native digital PDF fixture and tracked reference inventory added, NOT_RUN at authoring. Pinned upstream NativePdfFormatOption and format-pdf extra include docling-parse and pypdfium2; no model extras. Test exact page text, coordinates, spans, page/byte limits and image-only no-native-text, plus absence of MuPDF Python modules/packages in candidate only. Full production dependency/registry/binary audit remains open; PyMuPDF retained pending proof. Global manifest registered without overwriting Workspace section. See [continuity](../wiki/knowledge/CONTINUITY.md) for receipts and next steps.

## KKNOW-01B.3 native PDF and MuPDF retirement

Prior candidate d2675fdcb986e17961b3ad499485c4235db2362e passed native PDF, Markdown and reference inventory (workflow 47390752721; actual checkout e59c65d6d108ef7c39a931bb41e2f3b98662246d, identical source tree). The 19 tracked MuPDF references identify only the root runtime declaration as a direct production dependency. Remove that declaration on candidate branch, require positive-controlled reference audit and actual first-boot API image pip check plus named package/module/OS/native-library absence check. See [continuity](../wiki/knowledge/CONTINUITY.md) for measured results and remaining gaps. No automatic commercial approval, no blanket dynamic or transitive absence proof, no other parser replacement. New-head execution and ARM/distribution acceptance pending.

## KKNOW-01B.6: Retirement acceptance and Office fixture

#1487 merged at b7301d8cb720ec0e7a4bd8da4a68b35e39ad1d4b. Actual prior-head production API image had 299 Python distributions, no named MuPDF artifacts, pip check and first boot passed. Full acceptance and independent review passed; postmerge and ARM remain separate evidence. The Office qualification profile reuses the existing fixture harness with exact candidate format-office extra, authored Word/Excel/PowerPoint fixtures, independent structure and provenance expectations, byte caps, unchanged bytes and offline resource-bounded execution. No production dependency or runtime changes. See [continuity](../wiki/knowledge/CONTINUITY.md). Office execution NOT_RUN at authoring.
