# KIS-UX-03 — Intelligent Search consumer audit (source-level, mounted route and ownership)

Date: 2026-12-23. Baseline: `a2f363c4` (verified live main; the consolidated search
sprint #1631 is merged). Method: repository bytes, generated artifacts and the
existing authority tests. No browser session was opened; authenticated browser
acceptance remains NOT_RUN and is the first item of KIS-UX-05/KIS-UX-10.

## 1. Mounted route and UI ownership

| Question | Verified answer |
|---|---|
| Active UI copy loaded in the app | `src/ui_launchers/Karen-AI-Theme/src/plugin_repo/intelligent-search/` |
| How it is mounted | `plugin_host/loader.ts` resolves only the generated map `plugin-import-map.generated.ts`, which imports `@/plugin_repo/intelligent-search/IntelligentSearchPage`. The dashboard plugin host renders it; no search page exists under `src/app`. |
| Canonical source of truth | `src/ai_karen_engine/extensions/plugins/intelligent-search/ui/` |
| Materialization | `UIMaterializationPipeline` + `UIInstallerService` copy canonical bytes into `plugin_repo/` (install target) and `free_plugins/essential/intelligent-search/ui/` (release mirror). |
| Enforced invariants | `tests/extensions/test_intelligent_search_ui_source_authority.py`: published assets and release mirror are byte-identical to canonical; no shadow `useWebSearch.ts`/`webSearchApi.ts`; generated map resolves each first-party entry exactly once; manifests separate backend `plugin_manifest.json` from GUI `manifest.json`. |
| Consequence for UX work | Any KIS-UX change lands in the canonical `ui/` directory only, then materializes. Editing `plugin_repo/` or `free_plugins/` directly is a shadow-source violation. |

The "three copies" are therefore one canonical source plus two governed outputs,
not three competing implementations.

## 2. Component tree (as mounted)

```
IntelligentSearchPage.tsx
├─ SearchHeader (mode config + state)
├─ SearchQueryInput
├─ ModeSelector            (8 modes)
├─ SearchControlsPanel     (per-mode controls; research tools disclosure)
│   └─ ModeSpecificControls
│       ├─ CrawlOptionsPanel + CrawlDiagnosticsPanel
├─ ResultsWorkspace
│   ├─ ResultsPanel / SourcesPanel / ExtractedDataPanel / InsightsPanel / DiagnosticsPanel  (Panels.tsx)
│   │   └─ ArticleReader            (primary source view)
│   ├─ EvidenceGraphPanel           (only when backend supplies evidenceGraph)
│   └─ UIStates (loading / error / empty)
└─ hooks/useIntelligentSearch (state), useSearchPayload (payload assembly)
    └─ services/IntelligentSearchApi.ts → `/api/plugins/execute` (search), `/api/plugins/search/articles/{id}`, `/api/chat` (handoff)
```

## 3. Feature classification

Working (wired to a real authority, bounded):
- Mode selection and automatic mode (backend-selected mode is reported in state).
- Search execution through `/api/plugins/execute` with evidence honesty states
  (degraded notice, "no evidence" state, evidence-level labels `fetched_page`
  vs `search_snippet`).
- Ranked results, sources, extracted data and diagnostics panels; weather
  observation rendering when the provider returns one.
- Chat draft handoff (`/api/chat`), gated on user submission
  (`tests/architecture/test_search_chat_handoff_requires_user_submit.py`).

Incomplete:
- Research continuity: `useIntelligentSearch` holds results in component state
  only; nothing durable. Reopening the plugin starts a new investigation.
- Evidence graph: rendered only when the backend already supplies
  `response.evidenceGraph`; otherwise the tab is hidden. No authoring path.
- Timeline and full Workflow lenses from the documented five-lens architecture
  are absent from `resultTabs`.
- Structured extraction requires the user to supply JSON/pattern syntax
  (`ExtractedDataPanel` + payload assembly); no visual field builder, preview,
  per-field evidence or export.
- News controls: time range and freshness bias are free-text; allowed/blocked
  domains are comma-separated strings.

Duplicated:
- Two source-reading surfaces: `ArticleReader` (primary, snippet/markdown) and
  the advanced inspector with its own markdown/JSON toggle and separate
  selection state. Selection is not shared, so the inspected source can differ
  between the two views.

Disconnected / mislabeled:
- "Stock Market" mode remains unless a market-price provider is qualified;
  the directive renames it Market Research.
- "Weather" is described with forecast language in places while the mode
  configuration documents verified observations only.

Missing (relative to the consumer target):
- Research history, generated titles, rename/delete, search history, collections,
  export, revision compare, refresh-without-overwrite.
- Progressive disclosure of advanced controls; accessible names for icon-only
  source controls; responsive acceptance at 390/768/1024/1440 px.
- Chat↔search continuity beyond the initial draft handoff (returning to the
  conversation with the investigation context).

## 4. Lifecycle authority audit (required before any persistence)

Existing owners: conversations (`conversation_runtime_gateway` + chat run
repository), articles (`/api/plugins/search/articles/{id}` read path),
execution records (automation receipts/runs), evidence (presentation/citation
receipts in the governed history projection). Any KIS-UX-06 persistence must
extend one of these owners with tenant-scoped records; a new history store is
not acceptable.

## 5. Acceptance status

- Source-level audit: DONE (this document).
- Authenticated browser audit (mounted route, actual backend-selected mode,
  citation navigation, 390–1440 px layouts, keyboard and names): NOT_RUN.
- No code was modified by this slice.
