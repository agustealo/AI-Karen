# Learning memory

Verified codebase invariants with exact `path:line` evidence. Facts about code drift as `main` moves; re-check any entry whose `Verified` SHA is more than 100 commits behind `HEAD` before relying on it.

## Intelligent search / web acquisition

### Crawl4AI result normalization prefers raw markdown
- Status: active
- Scope: search
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ai_karen_engine/integrations/web/crawl4ai_integration.py:779-784,818-855,986,993,998`
- All three extraction loops order `raw_markdown` before `fit_markdown`, and `_build_run_config()` sets neither `markdown_generator` nor `content_filter`. Strategies `llm`, `schema`, and `instruction` deliberately return `None` at lines 779–784 (model inference requires an authorized `ChatRuntime` plan).

### Article persistence is capped at 10 results with no embedding step
- Status: active
- Scope: search, memory
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ai_karen_engine/services/tooling/internet_capability_service.py:1795,1803`; `src/ai_karen_engine/services/database/repositories/postgres_memory_repository.py:276,279,392`
- Crawled documents persist via `list(crawl_results)[:10]` into `self.article_service.save(...)` without embedding. The only pgvector `<=>` similarity queries in `src/ai_karen_engine/` live in `postgres_memory_repository.py` (`memory_items` table, lines 276, 279, 392).

### Two Crawl4AI implementations and one retired IndexHub
- Status: active
- Scope: search
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ai_karen_engine/extensions/system_extensions/crawl4ai/extension.py:231,257`; `src/ai_karen_engine/services/knowledge/index_hub.py:61,74,79`
- Canonical crawler adapter is `integrations/web/crawl4ai_integration.py`. A dormant extension (`enabled_by_default=False`) constructs its own `AsyncWebCrawler()`. `IndexHub` always raises `KnowledgeBackendUnavailableError`.

## Frontend presentation

### Intelligent search renders answers as plain text; `rehype-sanitize` is unused
- Status: active
- Scope: frontend, search
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `src/ai_karen_engine/extensions/plugins/intelligent-search/ui/components/ResultsWorkspace.tsx:328`; `src/ai_karen_engine/extensions/plugins/intelligent-search/ui/components/Panels.tsx:132-133`; `src/ui_launchers/Karen-AI-Theme/src/lib/chat-renderer.tsx:3-5`; `src/ui_launchers/Karen-AI-Theme/package.json:74,77`
- The answer paragraph at `:328` renders `response.runtimeAnswer.text` in a plain `<p>` (and `src/ai_karen_engine/extensions/plugins/intelligent-search/ui/components/Panels.tsx:132-133` renders `response.summary` in `<p>`); remaining plain-text blocks in ResultsWorkspace sit at `:218` and `:257`. `Karen-AI-Theme` **does** actively import `react-markdown`, `remark-gfm`, and `rehype-raw` in `src/lib/chat-renderer.tsx:3-5`; it is `rehype-sanitize` (`src/ui_launchers/Karen-AI-Theme/package.json:77`) that currently has zero first-party imports.

## Verification workflow

### Search pipeline degraded-node failure modes (2027-01-02 incident)
- Status: active
- Scope: search, workflow
- Verified: 2103e0d77 · 2027-01-02
- Evidence: `src/ai_karen_engine/services/tooling/internet_capability_service.py:888-893`; live E2E `/api/plugins/execute` mode `news`
- Discovery budget was consumed by malformed rows before the URL filter: `rows[:max_urls]` sliced first, so hostless Google News redirects (`http:///url?...`, 10/24 rows live) starved candidate URLs to 1 and any single failure produced 0 pages. Fix counts only policy-accepted rows against the budget (uncommitted: `accepted` counter at `:888`). Page failures are then policy-honest: reuters `robots.txt: Disallow: /`, wikinews anti-bot HTTP 429 under rapid probing, SearXNG duckduckgo CAPTCHA suspension (engine-level, environmental). Healthy news run: 5 URLs -> 3 pages, `status: ok`.

### Repo truth beats external audit snapshots
- Status: active
- Scope: workflow, context
- Verified: f70e9f8bc · 2026-12-31
- Evidence: `git log`; [context/README.md](../README.md)
- External audits and older memory entries pin earlier SHAs. Always check `git rev-list --count <sha>..HEAD` and verify cited `path:line` anchors against live source before accepting claims.
