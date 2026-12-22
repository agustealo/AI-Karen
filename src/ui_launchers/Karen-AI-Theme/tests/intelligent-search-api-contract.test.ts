import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('@/lib/api', () => ({
  apiClient: { post, get: vi.fn() },
}));

import { useIntelligentSearch } from '../src/plugin_repo/intelligent-search/hooks/useIntelligentSearch';
import { IntelligentSearchApi } from '../src/plugin_repo/intelligent-search/services/IntelligentSearchApi';

const clarification = {
  mode: 'weather',
  status: 'needs_location',
  success: false,
  can_execute: false,
  reason: 'Explicit location required for live weather',
  missing_requirements: ['location.current'],
  sources: [],
  results: [],
};

describe('Intelligent Search API execution truth', () => {
  beforeEach(() => post.mockReset());

  it.each(['result', 'data', 'payload', 'response'] as const)(
    'preserves a valid missing-location response wrapped in %s',
    async (key) => {
      post.mockResolvedValue({ success: false, [key]: clarification });
      const result = await IntelligentSearchApi.executeSearch({ query: 'Whats the weather' });
      expect(result.status).toBe('needs_location');
      expect(result.sources).toEqual([]);
    },
  );

  it('passes through a direct missing-location response', async () => {
    post.mockResolvedValue(clarification);
    expect((await IntelligentSearchApi.executeSearch({ query: 'weather' })).status)
      .toBe('needs_location');
  });

  it('rejects conflicting envelope results even when one requests location', async () => {
    post.mockResolvedValue({
      success: false,
      result: clarification,
      data: { status: 'error', reason: 'unauthorized', sources: [] },
    });
    await expect(IntelligentSearchApi.executeSearch({ query: 'weather' })).rejects.toThrow();
  });

  it('rejects an envelope that failed despite response-shaped evidence', async () => {
    post.mockResolvedValue({
      success: false,
      result: { status: 'error', summary: 'Everything worked', sources: [{ url: 'https://example.org' }] },
    });
    await expect(IntelligentSearchApi.executeSearch({ query: 'weather' })).rejects.toThrow();
  });

  it('rejects nested execution errors even when the HTTP envelope succeeded', async () => {
    post.mockResolvedValue({
      success: true,
      response: { status: 'error', reason: 'provider_unavailable', sources: [] },
    });
    await expect(IntelligentSearchApi.executeSearch({ query: 'weather' }))
      .rejects.toThrow('provider_unavailable');
  });
});


describe('Canonical general search adapter', () => {
  beforeEach(() => post.mockReset());

  const payload = { mode: 'general', query: 'release notes', context: { allowed_domains: ['example.org'], prefer_recent: false } };
  const response = {
    content: 'A grounded answer',
    structured_content: { mode: 'general' },
    metadata: { answer_composition_status: 'grounded_model', response_source: 'grounded_search_model', degraded_mode: false, actual_provider: 'local', actual_model: 'test-model' },
    sources: [
      { id: 's1', url: 'https://example.org/release', title: 'Release', snippet: 'Retrieved evidence' },
      { url: 'https://example.org/empty' },
      { url: 'javascript:alert(1)', snippet: 'Unsafe' },
    ],
    citations: [
      { url: 'https://example.org/release#section', title: 'Untrusted title' },
      { url: 'https://example.org/release' },
      { url: 'https://unknown.example/' },
      { url: 'https://example.org/empty' },
    ],
  };

  it('preserves restrictions and cancellation and matches citations to usable sources', async () => {
    post.mockResolvedValue(response);
    const signal = new AbortController().signal;
    const result = await IntelligentSearchApi.executeSearch(payload, signal);
    expect(post).toHaveBeenCalledWith('/api/chat', {
      messages: [{ content: payload.query, message_type: 'user' }],
      search_retrieval_options: { ...payload.context, mode: 'general' },
    }, { signal });
    expect(result.runtimeAnswer).toEqual({ text: response.content, provider: 'local', model: 'test-model' });
    expect(result.sources).toHaveLength(1);
    expect(result.citations).toEqual([{ url: 'https://example.org/release', title: 'Release', sourceId: 's1' }]);
  });

  it('does not label degraded synthesis as grounded', async () => {
    post.mockResolvedValue({ ...response, metadata: { ...response.metadata, degraded_mode: true } });
    expect((await IntelligentSearchApi.executeSearch(payload)).runtimeAnswer).toBeUndefined();
  });

  it('does not retry through the plugin endpoint after runtime denial', async () => {
    const denial = new Error('denied');
    post.mockImplementationOnce(async () => { throw denial; });
    let rejected: unknown;
    try {
      await IntelligentSearchApi.executeSearch(payload);
    } catch (error) {
      rejected = error;
    }
    expect(rejected).toBe(denial);
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0]?.[0]).toBe('/api/chat');
  });

  it('preserves unsupported advanced options on the existing plugin path', async () => {
    const advanced = { ...payload, crawl: { enabled: true } };
    post.mockResolvedValue({ success: true, result: { summary: '', sources: [] } });
    await IntelligentSearchApi.executeSearch(advanced);
    expect(post).toHaveBeenCalledWith('/api/plugins/execute', { plugin_name: 'intelligent-search', parameters: advanced }, { signal: undefined });
  });
});

describe('Search workspace provenance and clarification', () => {
  beforeEach(() => post.mockReset());

  it('retains fetched-page attributes and does not invent an acquisition level', async () => {
    post.mockResolvedValue({
      content: 'Grounded evidence',
      structured_content: { mode: 'general' },
    metadata: { answer_composition_status: 'grounded_model', response_source: 'grounded_search_model', degraded_mode: false, actual_provider: 'local', actual_model: 'test-model' },
      sources: [
        { id: 'fetched', url: 'https://example.org/article', title: 'Article', snippet: 'Excerpt', evidence_level: 'fetched_page', article_complete: true, readable_content: 'Readable body', article_char_count: 13, publishedDate: '2026-12-02' },
        { id: 'unknown', url: 'https://example.org/other', snippet: 'Discovery lead' },
      ],
      citations: [{ url: 'https://example.org/article' }],
    });
    const result = await IntelligentSearchApi.executeSearch({ mode: 'general', query: 'topic', context: {} });
    expect(result.sources?.[0]).toMatchObject({ evidence_level: 'fetched_page', article_complete: true, readable_content: 'Readable body', article_char_count: 13, publishedDate: '2026-12-02' });
    expect(result.sources?.[1].evidence_level).toBeUndefined();
    expect(result.runtimeAnswer?.text).toBe('Grounded evidence');
  });

  it('withholds a grounded answer when no citation matches a usable source', async () => {
    post.mockResolvedValue({
      content: 'Unbound answer',
      structured_content: { mode: 'general' },
    metadata: { answer_composition_status: 'grounded_model', response_source: 'grounded_search_model', degraded_mode: false, actual_provider: 'local', actual_model: 'test-model' },
      sources: [{ url: 'https://example.org/article', snippet: 'Evidence' }],
      citations: [{ url: 'https://unrelated.example/article' }],
    });
    const result = await IntelligentSearchApi.executeSearch({ mode: 'general', query: 'topic', context: {} });
    expect(result.sources).toHaveLength(1);
    expect(result.runtimeAnswer).toBeUndefined();
  });

  it.each(['result', 'data', 'payload', 'response'] as const)('preserves needs_query in %s', async key => {
    post.mockResolvedValue({ success: false, [key]: { status: 'needs_query', can_execute: false, mode: 'stock_market' } });
    expect((await IntelligentSearchApi.executeSearch({ mode: 'stock_market', query: '' })).status).toBe('needs_query');
  });

  it('does not conflate different clarification requirements', async () => {
    post.mockResolvedValue({ success: false, result: clarification, data: { status: 'needs_query', can_execute: false } });
    await expect(IntelligentSearchApi.executeSearch({ query: '' })).rejects.toThrow();
  });

  it('rejects explicit capability denial without a reason', async () => {
    post.mockResolvedValue({ success: true, result: { status: 'permission_denied', can_execute: false, sources: [] } });
    await expect(IntelligentSearchApi.executeSearch({ query: 'topic' })).rejects.toThrow();
  });
});

describe('Search request lifecycle', () => {
  beforeEach(() => post.mockReset());
  afterEach(cleanup);

  it('uses observed result mode and cancels without losing prior evidence or the draft', async () => {
    const { result } = renderHook(() => useIntelligentSearch());
    act(() => result.current.setQuery('deep research about release notes'));
    const prior = {
      content: 'Prior evidence', structured_content: { mode: 'deep_research', status: 'ok' },
      metadata: { answer_composition_status: 'grounded_model', response_source: 'grounded_search_model',
        degraded_mode: false, actual_provider: 'local', actual_model: 'test-model' },
      sources: [{ id: 'old', title: 'Source', url: 'https://example.org/old', snippet: 'Old evidence' }],
      citations: [{ url: 'https://example.org/old' }],
    };
    post.mockResolvedValueOnce(prior);
    await act(async () => { await result.current.executeSearch(); });
    expect(result.current.resultModeConfig.label).toBe('Deep Research');
    act(() => result.current.setQuery('new research'));
    let finish!: (value: unknown) => void;
    post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    let running!: Promise<void>;
    act(() => { running = result.current.executeSearch(); });
    const signal = post.mock.calls.at(-1)?.[2]?.signal as AbortSignal;
    expect(result.current.state.isLoading).toBe(true);
    act(() => result.current.cancelSearch());
    expect(signal.aborted).toBe(true);
    expect(result.current.state.query).toBe('new research');
    expect(result.current.state.response?.runtimeAnswer?.text).toBe('Prior evidence');
    expect(result.current.state.isResultsStale).toBe(true);
    await act(async () => {
      finish({ ...prior, content: 'Late response' });
      await running;
    });
    expect(result.current.state.response?.runtimeAnswer?.text).toBe('Prior evidence');
  });

  it('does not issue two requests when submit is triggered twice before render', async () => {
    const { result } = renderHook(() => useIntelligentSearch());
    act(() => result.current.setQuery('topic'));
    let finish!: (value: unknown) => void;
    post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    let first!: Promise<void>;
    let second!: Promise<void>;
    act(() => {
      first = result.current.executeSearch();
      second = result.current.executeSearch();
    });
    expect(post).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish({ structured_content: { mode: 'general' },
        metadata: { answer_composition_status: 'retrieved_evidence' },
        sources: [{ url: 'https://example.org/evidence', snippet: 'Evidence' }] });
      await Promise.all([first, second]);
    });
  });
});

describe('Live runtime search evidence projection', () => {
  const url = 'https://example.org/article';
  const source = { id: 'source', url, snippet: 'Evidence', evidence_level: 'fetched_page' };
  const graph = {
    version: 1, kind: 'retrieval_evidence', status: 'available', truncated: false,
    nodes: [
      { id: 'source-node', url, kind: 'source', label: 'Source', evidence_level: 'fetched_page' },
      { id: 'passage-node', url, kind: 'passage', label: 'Passage', evidence_level: 'fetched_page' },
    ],
    edges: [{ id: 'edge', from: 'passage-node', to: 'source-node', type: 'DERIVED_FROM', provenance_url: url, verification_state: 'source_matched' }],
  };
  const response = {
    structured_content: { mode: 'general' },
    metadata: { answer_composition_status: 'retrieved_evidence', degraded_mode: false },
    sources: [source],
    search_workspace_evidence: {
      results: [
        { id: 'first', url, content: 'Rank one', score: 0.9, ranking_basis: 'passage_lexical' },
        { id: 'second', url, content: 'Rank two', score: 0.8, ranking_basis: 'source_context' },
        { id: 'unbound', url: 'https://unrelated.example/article', content: 'Unbound' },
      ],
      evidenceGraph: graph,
    },
  };
  beforeEach(() => post.mockReset());

  it('preserves the server graph and ranked passages without inventing an answer', async () => {
    post.mockResolvedValue(response);
    const result = await IntelligentSearchApi.executeSearch({ mode: 'general', query: 'topic', context: {} });
    expect(result.results?.map(row => row.id)).toEqual(['first', 'second']);
    expect(result.results?.map(row => row.ranking_basis)).toEqual(['passage_lexical', 'source_context']);
    expect(result.evidenceGraph).toEqual(graph);
    expect(result.runtimeAnswer).toBeUndefined();
  });

  it('does not display a mismatched provenance edge', async () => {
    post.mockResolvedValue({
      ...response,
      search_workspace_evidence: {
        ...response.search_workspace_evidence,
        evidenceGraph: { ...graph, edges: [{ ...graph.edges[0], provenance_url: 'https://unrelated.example/article' }] },
      },
    });
    const result = await IntelligentSearchApi.executeSearch({ mode: 'general', query: 'topic', context: {} });
    expect(result.results).toHaveLength(2);
    expect(result.evidenceGraph).toBeUndefined();
  });

  it('does not promote discovery snippets to fetched graph evidence', async () => {
    post.mockResolvedValue({ ...response, sources: [{ ...source, evidence_level: 'search_snippet' }] });
    const result = await IntelligentSearchApi.executeSearch({ mode: 'general', query: 'topic', context: {} });
    expect(result.evidenceGraph).toBeUndefined();
  });
});


describe('Advanced search modes share the governed synthesis path', () => {
  beforeEach(() => post.mockReset());
  const evidence = {
    content: 'Supported answer',
    metadata: { answer_composition_status: 'grounded_model', response_source: 'grounded_search_model', degraded_mode: false, actual_provider: 'local', actual_model: 'test-model' },
    sources: [{ id: 's1', url: 'https://example.org/source', snippet: 'Evidence', evidence_level: 'fetched_page' }],
    citations: [{ url: 'https://example.org/source' }],
  };

  it.each([
    ['news', { time_range: 'w', prefer_recent: false }],
    ['docs', { product: 'FastAPI', version: '0.115', target_doc_types: ['reference'], allowed_domains: ['example.org'] }],
    ['deep_research', { max_subqueries: 3, max_urls: 4 }],
  ] as const)('preserves the requested %s mode and retrieval controls', async (mode, context) => {
    post.mockResolvedValue({ ...evidence, structured_content: { mode } });
    const result = await IntelligentSearchApi.executeSearch({ query: 'topic', mode, context });
    expect(post).toHaveBeenCalledExactlyOnceWith('/api/chat', {
      messages: [{ content: 'topic', message_type: 'user' }],
      search_retrieval_options: { ...context, mode },
    }, { signal: undefined });
    expect(result.mode).toBe(mode);
    expect(result.runtimeAnswer?.text).toBe(evidence.content);
  });

  it.each(['general', undefined])('rejects mismatched or absent mode receipt (%s) without fallback', async mode => {
    post.mockResolvedValue({ ...evidence, structured_content: { mode } });
    await expect(IntelligentSearchApi.executeSearch({ mode: 'news', query: 'topic', context: {} }))
      .rejects.toThrow('requested mode');
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('retains actual acquisition diagnostics and does not infer missing counters', async () => {
    const diagnostics = {
      mode: 'news', status: 'ok', strategy: 'default', degraded: true,
      latencyMs: 200, sourceCount: 1, urlsFound: 2, pagesCrawled: 1,
      chunksProduced: 3, warnings: ['One crawl failed'],
    };
    const crawl = {
      enabled: true, engine: 'crawl4ai', status: 'degraded', pages_requested: 2,
      pages_succeeded: 1, pages_failed: 1, latency_ms: 100,
      capabilities: { deep_traversal: false }, degraded: true,
    };
    const observed = { ...evidence, structured_content: { mode: 'news' },
      search_workspace_evidence: { diagnostics, crawl, insights: ['Observed evidence'] } };
    post.mockResolvedValueOnce(observed);
    const payload = { mode: 'news', query: 'topic', context: {} };
    const result = await IntelligentSearchApi.executeSearch(payload);
    expect(result.diagnostics).toEqual(diagnostics);
    expect(result.crawl).toEqual(crawl);
    expect(result.insights).toEqual(['Observed evidence']);
    post.mockResolvedValueOnce({ ...observed,
      search_workspace_evidence: { diagnostics: { ...diagnostics, mode: 'docs' }, crawl: { ...crawl, pages_requested: undefined } } });
    const invalid = await IntelligentSearchApi.executeSearch(payload);
    expect(invalid.diagnostics).toBeUndefined();
    expect(invalid.crawl).toBeUndefined();
  });

  it('retains explicit crawl options through the existing plugin route', async () => {
    const payload = { mode: 'deep_research', query: 'topic', context: { max_subqueries: 4 }, crawl: { enabled: true, max_depth: 2 } };
    post.mockResolvedValue({ success: true, result: { mode: 'deep_research', summary: '', sources: [] } });
    await IntelligentSearchApi.executeSearch(payload);
    expect(post).toHaveBeenCalledExactlyOnceWith('/api/plugins/execute',
      { plugin_name: 'intelligent-search', parameters: payload }, { signal: undefined });
  });
});

describe('Automatic mode governed runtime dispatch', () => {
  beforeEach(() => post.mockReset());
  const payload = { mode: 'auto', query: 'topic', context: {} };
  const sources = [{ url: 'https://example.org/source', snippet: 'Observed evidence' }];
  it.each(['general', 'news', 'docs', 'deep_research', 'stock_market'])('renders observed %s instead of the draft mode', async mode => {
    post.mockResolvedValue({ structured_content: { mode }, sources,
      metadata: { answer_composition_status: 'retrieved_evidence', degraded_mode: false } });
    expect((await IntelligentSearchApi.executeSearch(payload)).mode).toBe(mode);
    expect(post).toHaveBeenCalledExactlyOnceWith('/api/chat', {
      messages: [{ content: payload.query, message_type: 'user' }],
      search_retrieval_options: { mode: 'auto' },
    }, { signal: undefined });
  });
  it.each(['auto', 'structured_extract', undefined])('rejects an unsupported observed mode %s without retry', async mode => {
    post.mockResolvedValue({ structured_content: { mode }, sources,
      metadata: { answer_composition_status: 'retrieved_evidence' } });
    await expect(IntelligentSearchApi.executeSearch(payload)).rejects.toThrow();
    expect(post).toHaveBeenCalledTimes(1);
  });
  it('preserves the verified missing-location clarification without fabricating weather', async () => {
    post.mockResolvedValue({ structured_content: { mode: 'weather', status: 'needs_input', next_action: 'ask_location' },
      metadata: { answer_composition_status: 'source_observation', response_source: 'missing_context', capability_executor: 'weather_location' },
      sources: [] });
    const result = await IntelligentSearchApi.executeSearch({ ...payload, query: 'weather' });
    expect(result).toMatchObject({ mode: 'weather', status: 'needs_location', can_execute: false, sources: [] });
    expect(result.extractedData).toBeUndefined();
  });
  it('renders only the timestamped observed weather bound to its actual source', async () => {
    const url = 'https://api.open-meteo.com/v1/forecast';
    const observation = { provider: 'open_meteo', temperature_f: 30, location: 'Detroit', observed_at: '2026-12-21T08:00', source_url: url };
    const response = { structured_content: { mode: 'weather', status: 'ok', provider: 'open_meteo', extractedData: observation },
      metadata: { answer_composition_status: 'source_observation', response_source: 'tool', capability_executor: 'web_search' },
      sources: [{ url, snippet: 'Live forecast data for Detroit' }] };
    post.mockResolvedValue(response);
    expect(await IntelligentSearchApi.executeSearch(payload)).toMatchObject({ mode: 'weather', extractedData: observation });
    post.mockResolvedValue({ ...response, sources });
    await expect(IntelligentSearchApi.executeSearch(payload)).rejects.toThrow('verified weather observation');
    expect(post).toHaveBeenCalledTimes(2);
  });
  it('preserves specialized options on the existing approved plugin ingress', async () => {
    const specialized = { ...payload, context: { location: 'Detroit' } };
    post.mockResolvedValue({ success: false, result: clarification });
    expect((await IntelligentSearchApi.executeSearch(specialized)).status).toBe('needs_location');
    expect(post).toHaveBeenCalledExactlyOnceWith('/api/plugins/execute', {
      plugin_name: 'intelligent-search', parameters: specialized,
    }, { signal: undefined });
  });
});
