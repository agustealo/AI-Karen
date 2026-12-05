# Delivery and proof gates

All runtime acceptance NOT_RUN. Follow [manifest](MANIFEST.md) and [continuity](CONTINUITY.md).

| Slice | Exit evidence |
| --- | --- |
| 01A | Live source/owner map; unresolved registry/caller gaps documented |
| 01B.0 | Exact candidate release metadata, actual resolved dependencies and license inventory; audit current PyMuPDF/Chunkr/legacy callers |
| 01B.1a | Merged #1483: real Markdown/table/native chunk fixture passed; no production acceptance |
| 01B.1b-native | Merged #1487; isolated native PDF page/box/span, limits and image-only fixture passed |
| 01B.1b-retire | Merged #1487; exact-head clean production image, named absence audit, pip check and boot passed; post-merge quality, First-Boot and Medusa passed; ARM and full SBOM remain release gates |
| 01B.1b-office | Merged #1488; isolated DOCX/XLSX/PPTX structure and provenance proof passed |
| 01B.1b-assets | Acquisition passed; seven file hashes and two exact revisions locked; full notices/rights review pending |
| 01B.1b-models | Merged #1489: offline advanced digital PDF content fidelity, six exact cells and table provenance passed; heading/header semantics unqualified; OCR/ARM pending |
| 01B.1b-chunks | Merged #1490: one-page advanced hierarchical/hybrid conservation, exact source projection and damaged provenance rejection passed; production tokenizer unqualified |
| 01B.1b-multipage | Merged #1491: three native PDF pages, 180-word structured split, 64-token contextualized cap and deterministic conservation passed |
| 01B.1b-profiles | Merged #1493: pinned Heron and Heron 101 offline CPU inference, shared profile authority, 17/17 regressions each passed |
| 01B.1b-semantic | #1492 baseline observed; identical oracle integrated into both CPU profiles, combined qualification NOT_RUN; semantic selection and production remain gated |
| 01B.2 | Prespecified extraction/locator/quality and resource benchmarks; hostile inputs/cancellation |
| 02/03 | Canonical knowledge contracts, real PostgreSQL publication/FTS/vector, strict embeddings, cited evidence |
| 04 | Signed-in chat, library, explorer and content intelligence journeys |
| 05/06 | Web ingestion, agents, project/shared scopes and separately consented persona use |
| 06B | Advanced proprietary verticals with source-backed structured output |
| 07 | Exact-head production Compose, ARM/CPU, restart/recovery/delete/offline and commercial release proof |

The isolated fixture harness in scripts/ci/docling-qualification is a test-only dependency profile, not a production image, runtime, parser API or deployment owner. Its first gate does not qualify PDFs, OCR, embeddings, real user documents, ARM or legal compliance. The workflow runs on relevant pull-request changes. Inspect exact-head workflow logs, dependency inventory and actual process exit. Do not merge on infrastructure failures or infer real integration from a fixture pass.
