import { PluginExecutionEnvelope, IntelligentSearchResponse, SearchEvidenceGraph, SearchResultItem, SearchDiagnostics, CrawlDiagnostics, SavedInvestigation, SavedInvestigationSummary } from '../types';
import { apiClient } from '@/lib/api';

function isSearchResponse(value: unknown): value is IntelligentSearchResponse {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return false;
  }

  const record = value as Record<string, unknown>;
  return (
    record.status === 'needs_location' || record.status === 'needs_query' ||
    typeof record.summary === 'string' ||
    Array.isArray(record.sources) ||
    Array.isArray(record.results) ||
    (record.diagnostics !== null && typeof record.diagnostics === 'object') ||
    (record.extractedData !== null && typeof record.extractedData === 'object') ||
    (record.liveSearch !== null && typeof record.liveSearch === 'object')
  );
}

function normalizeSearchResponse(value: unknown): IntelligentSearchResponse {
  if (isSearchResponse(value)) {
    // The plugin envelope can be HTTP-successful while capability execution
    // failed. Honor execution truth rather than rendering diagnostics as results.
    const status = typeof value.status === 'string' ? value.status.toLowerCase() : '';
    if (status === 'needs_location' || status === 'needs_query') return value;
    if (status === 'error' || status === 'failed' || status === 'permission_denied' || value.can_execute === false) {
      throw new Error(
        typeof value.reason === 'string' && value.reason.trim()
          ? value.reason
          : 'The requested search capability is unavailable. Please retry.'
      );
    }
    return value;
  }

  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const record = value as Record<string, unknown>;
    const candidate = record.result ?? record.data ?? record.payload;
    if (isSearchResponse(candidate)) {
      return normalizeSearchResponse(candidate);
    }
    if (isSearchResponse(record.response)) {
      return normalizeSearchResponse(record.response);
    }
  }

  throw new Error('Search returned an invalid response. Please check plugin runtime health and try again.');
}

type ObservedSearchMode = 'general' | 'news' | 'docs' | 'deep_research' | 'stock_market' | 'weather';
type WorkspaceSearchMode = Exclude<ObservedSearchMode, 'stock_market' | 'weather'> | 'auto';
const OBSERVED_MODES = new Set<string>(['general', 'news', 'docs', 'deep_research', 'stock_market', 'weather']);

const RUNTIME_RETRIEVAL_KEYS = new Set([
  'allowed_domains', 'blocked_domains', 'time_range', 'prefer_recent', 'max_urls',
]);

const MODE_RETRIEVAL_KEYS: Record<WorkspaceSearchMode, ReadonlySet<string>> = {
  general: RUNTIME_RETRIEVAL_KEYS,
  news: RUNTIME_RETRIEVAL_KEYS,
  docs: new Set([...RUNTIME_RETRIEVAL_KEYS, 'product', 'version', 'target_doc_types']),
  deep_research: new Set([...RUNTIME_RETRIEVAL_KEYS, 'max_subqueries']),
  auto: RUNTIME_RETRIEVAL_KEYS,
};

export function canUseRuntimeSearch(payload: Record<string, unknown>): boolean {
  if (typeof payload.mode !== 'string' ||
      !Object.prototype.hasOwnProperty.call(MODE_RETRIEVAL_KEYS, payload.mode) ||
      Object.keys(payload).some(key => !['mode', 'query', 'context'].includes(key))) return false;
  const context = payload.context;
  const keys = MODE_RETRIEVAL_KEYS[payload.mode as WorkspaceSearchMode];
  return Boolean(context && typeof context === 'object' && !Array.isArray(context) &&
    Object.keys(context).every(key => keys.has(key)));
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown> : {};
}

function evidenceUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) return null;
    url.hash = '';
    return url.href;
  } catch {
    return null;
  }
}

function normalizeWorkspaceDiagnostics(value: Record<string, unknown>, mode: ObservedSearchMode) {
  const diag = asRecord(value.diagnostics);
  const crawl = asRecord(value.crawl);
  const count = (v: unknown) => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
  const texts = (v: unknown) => Array.isArray(v) && v.length <= 8 &&
    v.every(item => typeof item === 'string' && item.length <= 512);
  const capabilities = asRecord(crawl.capabilities);
  const diagnostics = diag.mode === mode && ['ok', 'degraded'].includes(String(diag.status)) &&
    typeof diag.strategy === 'string' && typeof diag.degraded === 'boolean' && texts(diag.warnings) &&
    ['latencyMs', 'sourceCount', 'urlsFound', 'pagesCrawled', 'chunksProduced'].every(key => count(diag[key]))
    ? diag as unknown as SearchDiagnostics : undefined;
  const crawlDiagnostics = ['crawl4ai', 'unavailable'].includes(String(crawl.engine)) &&
    ['ok', 'degraded'].includes(String(crawl.status)) && typeof crawl.enabled === 'boolean' &&
    typeof crawl.degraded === 'boolean' &&
    ['pages_requested', 'pages_succeeded', 'pages_failed', 'latency_ms'].every(key => count(crawl[key])) &&
    typeof capabilities.deep_traversal === 'boolean' &&
    (crawl.degradation_reason === undefined || typeof crawl.degradation_reason === 'string')
    ? crawl as unknown as CrawlDiagnostics : undefined;
  return {
    diagnostics, crawl: crawlDiagnostics,
    insights: texts(value.insights) ? value.insights as string[] : undefined,
  };
}

// Accept only the runtime's live, bounded evidence projection. The browser
// never constructs edges or promotes a discovery snippet to a fetched page.
function normalizeWorkspaceEvidence(
  value: unknown, sources: NonNullable<IntelligentSearchResponse['sources']>, mode: ObservedSearchMode,
) {
  const evidence = asRecord(value);
  const sourceByUrl = new Map(sources.map(source => [source.url, source]));
  const results: SearchResultItem[] = [];
  const resultIds = new Set<string>();
  for (const item of Array.isArray(evidence.results) ? evidence.results.slice(0, 12) : []) {
    const row = asRecord(item);
    const url = evidenceUrl(row.url);
    if (!url || !sourceByUrl.has(url) || typeof row.id !== 'string' || !row.id || resultIds.has(row.id)) continue;
    if (![row.content, row.snippet].some(text => typeof text === 'string' && text.trim())) continue;
    resultIds.add(row.id);
    results.push({
      id: row.id, url, title: typeof row.title === 'string' ? row.title : url,
      ...(typeof row.content === 'string' ? { content: row.content } : {}),
      ...(typeof row.snippet === 'string' ? { snippet: row.snippet } : {}),
      ...(typeof row.score === 'number' && Number.isFinite(row.score) ? { score: row.score } : {}),
      ...(sourceByUrl.get(url)?.evidence_level === 'fetched_page' &&
        typeof row.content === 'string' && row.content.trim().length > 0 && row.content.length <= 1500 &&
        typeof row.score === 'number' && Number.isFinite(row.score) && row.score > 0 &&
        (row.ranking_basis === 'passage_lexical' || row.ranking_basis === 'source_context')
        ? { ranking_basis: row.ranking_basis } : {}),
    });
  }
  const projected = { results, ...normalizeWorkspaceDiagnostics(evidence, mode) };
  const graph = asRecord(evidence.evidenceGraph);
  if (graph.version !== 1 || graph.kind !== 'retrieval_evidence' ||
      !['available', 'empty'].includes(String(graph.status)) || typeof graph.truncated !== 'boolean' ||
      !Array.isArray(graph.nodes) || graph.nodes.length > 22 ||
      !Array.isArray(graph.edges) || graph.edges.length > 12) return projected;
  const nodes = new Map<string, Record<string, unknown>>();
  for (const item of graph.nodes) {
    const node = asRecord(item);
    const url = evidenceUrl(node.url);
    const source = url ? sourceByUrl.get(url) : undefined;
    if (!source || typeof node.id !== 'string' || !node.id || nodes.has(node.id) ||
        typeof node.label !== 'string' || !['source', 'passage'].includes(String(node.kind)) ||
        !['fetched_page', 'search_snippet'].includes(String(node.evidence_level)) ||
        (node.evidence_level === 'fetched_page' && source.evidence_level !== 'fetched_page') ||
        (node.kind === 'passage' && node.evidence_level !== 'fetched_page') ||
        (node.article_id != null && node.article_id !== source.article_id)) return projected;
    nodes.set(node.id, { ...node, url });
  }
  const edgeIds = new Set<string>();
  for (const item of graph.edges) {
    const edge = asRecord(item);
    const from = typeof edge.from === 'string' ? nodes.get(edge.from) : undefined;
    const to = typeof edge.to === 'string' ? nodes.get(edge.to) : undefined;
    if (typeof edge.id !== 'string' || !edge.id || edgeIds.has(edge.id) ||
        edge.type !== 'DERIVED_FROM' || edge.verification_state !== 'source_matched' ||
        from?.kind !== 'passage' || to?.kind !== 'source' ||
        to.evidence_level !== 'fetched_page' || from.url !== to.url ||
        evidenceUrl(edge.provenance_url) !== to.url) return projected;
    edgeIds.add(edge.id);
  }
  if ((graph.status === 'empty') !== (nodes.size === 0)) return projected;
  return { ...projected, evidenceGraph: graph as unknown as SearchEvidenceGraph };
}

export function normalizeRuntimeSearch(
  value: unknown, query: string, requestedMode: WorkspaceSearchMode = 'general',
): IntelligentSearchResponse {
  const response = asRecord(value);
  const metadata = asRecord(response.metadata);
  const structured = asRecord(response.structured_content);
  const observedMode = structured.mode;
  if (typeof observedMode !== 'string' || !OBSERVED_MODES.has(observedMode) ||
      (requestedMode !== 'auto' && observedMode !== requestedMode)) {
    throw new Error('Search did not return evidence for the requested mode.');
  }
  const resolvedMode = observedMode as ObservedSearchMode;
  const composition = metadata.answer_composition_status;
  if (resolvedMode === 'weather' && composition === 'source_observation' &&
      metadata.response_source === 'missing_context' && metadata.capability_executor === 'weather_location' &&
      structured.status === 'needs_input' && structured.next_action === 'ask_location' &&
      Array.isArray(response.sources) && response.sources.length === 0) {
    return { summary: '', query, mode: resolvedMode, status: 'needs_location', can_execute: false,
      sources: [], results: [], citations: [], metadata };
  }
  if (composition !== 'grounded_model' && composition !== 'retrieved_evidence' &&
      !(resolvedMode === 'weather' && composition === 'source_observation')) {
    throw new Error('The runtime could not complete an authorized search.');
  }
  const sources = (Array.isArray(response.sources) ? response.sources : []).flatMap((item, index) => {
    const source = asRecord(item);
    const url = evidenceUrl(source.url);
    if (!url) return [];
    if (![source.snippet, source.content].some(text => typeof text === 'string' && text.trim())) return [];
    return [{
      id: typeof source.id === 'string' ? source.id : String(index),
      url,
      title: typeof source.title === 'string' ? source.title : url,
      ...(typeof source.snippet === 'string' ? { snippet: source.snippet } : {}),
      ...(typeof source.content === 'string' ? { content: source.content } : {}),
      ...(typeof source.article_id === 'string' ? { article_id: source.article_id } : {}),
      // Preserve the producer's evidence classification; do not infer that a
      // page was fetched merely because it has a snippet or citation.
      ...(source.evidence_level === 'fetched_page' || source.evidence_level === 'search_snippet'
        ? { evidence_level: source.evidence_level as 'fetched_page' | 'search_snippet' } : {}),
      ...(typeof source.domain === 'string' ? { domain: source.domain } : {}),
      ...(typeof source.publishedDate === 'string' ? { publishedDate: source.publishedDate } : {}),
      ...(typeof source.readable_content === 'string' ? { readable_content: source.readable_content } : {}),
      ...(typeof source.article_preview === 'string' ? { article_preview: source.article_preview } : {}),
      ...(typeof source.full_content === 'string' ? { full_content: source.full_content } : {}),
      ...(typeof source.markdown === 'string' ? { markdown: source.markdown } : {}),
      ...(typeof source.article_complete === 'boolean' ? { article_complete: source.article_complete } : {}),
      ...(typeof source.article_char_count === 'number' && Number.isSafeInteger(source.article_char_count) && source.article_char_count >= 0
        ? { article_char_count: source.article_char_count } : {}),
    }];
  });
  if (!sources.length) throw new Error('Search returned no usable source evidence.');
  const sourceByUrl = new Map(sources.map(source => [source.url, source]));
  const citedUrls = new Set<string>();
  const citations = (Array.isArray(response.citations) ? response.citations : []).flatMap(item => {
    const citation = asRecord(item);
    const url = evidenceUrl(citation.url);
    const source = url ? sourceByUrl.get(url) : undefined;
    if (!url || !source || citedUrls.has(url)) return [];
    citedUrls.add(url);
    return [{ url, title: source.title, sourceId: source.id }];
  });
  if (resolvedMode === 'weather') {
    const observation = asRecord(structured.extractedData);
    const observationUrl = evidenceUrl(observation.source_url);
    if (metadata.capability_executor !== 'web_search' ||
        structured.provider !== 'open_meteo' || observation.provider !== 'open_meteo' ||
        structured.status !== 'ok' ||
        (composition === 'source_observation' ? metadata.response_source !== 'tool' : metadata.response_source !== 'grounded_observation_model') ||
        !observationUrl || !sourceByUrl.has(observationUrl) ||
        typeof observation.temperature_f !== 'number' || !Number.isFinite(observation.temperature_f) ||
        typeof observation.location !== 'string' || !observation.location.trim() ||
        typeof observation.observed_at !== 'string' || !observation.observed_at.trim()) {
      throw new Error('Search returned no verified weather observation.');
    }
    return { summary: '', query, mode: resolvedMode, status: metadata.degraded_mode === true ? 'degraded' : 'success',
      can_execute: true, sources, citations, results: [], extractedData: observation, provider: 'open_meteo', metadata };
  }
  const grounded = composition === 'grounded_model' &&
    metadata.response_source === 'grounded_search_model' &&
    metadata.degraded_mode === false &&
    typeof metadata.actual_provider === 'string' && Boolean(metadata.actual_provider.trim()) &&
    typeof metadata.actual_model === 'string' && Boolean(metadata.actual_model.trim()) &&
    typeof response.content === 'string' && Boolean(response.content.trim()) &&
    citations.length > 0;
  return {
    ...normalizeWorkspaceEvidence(response.search_workspace_evidence, sources, resolvedMode),
    summary: '',
    query,
    mode: resolvedMode,
    status: metadata.degraded_mode === true ? 'degraded' : 'success',
    can_execute: true,
    sources,
    citations,
    metadata,
    provider: typeof metadata.capability_data_provider === 'string' ? metadata.capability_data_provider : undefined,
    runtimeAnswer: grounded ? {
      text: response.content as string,
      provider: metadata.actual_provider as string,
      model: metadata.actual_model as string,
    } : undefined,
  };
}

export const IntelligentSearchApi = {
  fetchArticle: async (articleId: string): Promise<string> => {
    const result = await apiClient.get<{ article_id: string; full_content: string }>(
      `/api/plugins/search/articles/${encodeURIComponent(articleId)}`
    );
    if (result.article_id !== articleId || typeof result.full_content !== 'string') {
      throw new Error('Stored article response was invalid.');
    }
    return result.full_content;
  },
  executeSearch: async (payload: Record<string, unknown>, signal?: AbortSignal): Promise<IntelligentSearchResponse> => {
    if (canUseRuntimeSearch(payload)) {
      const query = typeof payload.query === 'string' ? payload.query : '';
      const mode = payload.mode as WorkspaceSearchMode;
      const response = await apiClient.post<unknown>('/api/chat', {
        messages: [{ content: query, message_type: 'user' }],
        search_retrieval_options: { ...asRecord(payload.context), mode },
      }, { signal });
      return normalizeRuntimeSearch(response, query, mode);
    }
    const response = await apiClient.post<PluginExecutionEnvelope<IntelligentSearchResponse> | IntelligentSearchResponse>(
      '/api/plugins/execute',
      {
        plugin_name: 'intelligent-search',
        parameters: payload,
      },
      { signal }
    );
    const envelope = response as PluginExecutionEnvelope<IntelligentSearchResponse>;

    if (envelope?.error) {
      throw new Error(envelope.error);
    }

    // A plugin execution failure may still contain response-shaped diagnostics.
    // Never mistake those diagnostics for successful search evidence.
    // Examine all supported envelope shapes, not only the first present key.
    // An invalid first key must never conceal a valid structured clarification,
    // and conflicting execution results must fail rather than be cherry-picked.
    const responseCandidates: unknown[] = [
      envelope?.result, envelope?.data, envelope?.payload,
      response && typeof response === 'object' && 'response' in response
        ? (response as { response?: unknown }).response : undefined,
    ].filter((candidate) => candidate !== undefined);
    const clarificationStatus = (candidate: unknown) => isSearchResponse(candidate) &&
      (candidate.status === 'needs_location' || candidate.status === 'needs_query')
      ? candidate.status : null;
    const firstClarification = clarificationStatus(responseCandidates[0] ?? response);
    const clarificationRequired = firstClarification !== null &&
      responseCandidates.every(candidate => clarificationStatus(candidate) === firstClarification);
    if (envelope?.success === false && !clarificationRequired) {
      throw new Error(envelope.message || 'Search could not be completed. Please try again.');
    }

    if (envelope?.result !== undefined) {
      return normalizeSearchResponse(envelope.result);
    }

    if (envelope?.data !== undefined) {
      return normalizeSearchResponse(envelope.data);
    }

    if (envelope?.payload !== undefined) {
      return normalizeSearchResponse(envelope.payload);
    }

    return normalizeSearchResponse(response);
  },
  listInvestigations: async (search?: string): Promise<SavedInvestigationSummary[]> => {
    const term = (search || '').trim();
    const suffix = term ? `?search=${encodeURIComponent(term)}&limit=30` : '?limit=30';
    const result = await apiClient.get<{ investigations?: SavedInvestigationSummary[] }>(
      `/api/plugins/search/investigations${suffix}`
    );
    if (!result || !Array.isArray(result.investigations)) {
      throw new Error('The research library returned an invalid list.');
    }
    return result.investigations.filter(
      (item: SavedInvestigationSummary | undefined): item is SavedInvestigationSummary =>
        Boolean(item) && typeof item?.id === 'string' && typeof item?.title === 'string',
    );
  },
  saveInvestigation: async (input: {
    title: string; query: string; mode: string; response: IntelligentSearchResponse;
  }): Promise<SavedInvestigationSummary> => {
    const result = await apiClient.post<{ investigation?: SavedInvestigationSummary }>(
      '/api/plugins/search/investigations',
      input,
    );
    if (!result?.investigation?.id) {
      throw new Error('The investigation was not saved.');
    }
    return result.investigation;
  },
  getInvestigation: async (investigationId: string): Promise<SavedInvestigation> => {
    const result = await apiClient.get<{ investigation?: SavedInvestigation }>(
      `/api/plugins/search/investigations/${encodeURIComponent(investigationId)}`
    );
    const investigation = result?.investigation;
    if (!investigation?.id || !investigation.evidence || typeof investigation.evidence.snapshot !== 'object') {
      throw new Error('The saved investigation could not be restored.');
    }
    return investigation;
  },
  renameInvestigation: async (
    investigationId: string, title: string, expectedUpdatedAt: string,
  ): Promise<SavedInvestigationSummary> => {
    const result = await apiClient.patch<{ investigation?: SavedInvestigationSummary }>(
      `/api/plugins/search/investigations/${encodeURIComponent(investigationId)}`,
      { title, expected_updated_at: expectedUpdatedAt },
    );
    if (!result?.investigation?.id) {
      throw new Error('The investigation was not renamed.');
    }
    return result.investigation;
  },
  deleteInvestigation: async (investigationId: string): Promise<boolean> => {
    const result = await apiClient.delete<{ deleted?: boolean }>(
      `/api/plugins/search/investigations/${encodeURIComponent(investigationId)}`
    );
    return result?.deleted === true;
  },
};
