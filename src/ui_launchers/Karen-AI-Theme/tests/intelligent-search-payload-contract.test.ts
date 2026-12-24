import { describe, expect, it } from 'vitest';

import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import { useSearchPayload } from '../src/plugin_repo/intelligent-search/hooks/useSearchPayload';

describe('Intelligent Search canonical search option payload', () => {
  const { buildPayload } = useSearchPayload();

  it('labels general mode Web Search without changing its execution ID', () => {
    expect(MODE_CONFIG.general.label).toBe('Web Search');
    expect(MODE_CONFIG.general.visibleControls).toContain('crawlOptions');
    expect(buildPayload('general', 'research', {}).mode).toBe('general');
  });

  it('uses the approved consumer labels while keeping mode ids', () => {
    expect(MODE_CONFIG.docs.label).toBe('Documentation');
    expect(MODE_CONFIG.structured_extract.label).toBe('Extract Data');
    expect(MODE_CONFIG.stock_market.label).toBe('Market Research');
    expect(buildPayload('docs', 'release notes', {}).mode).toBe('docs');
    expect(buildPayload('structured_extract', 'extract', {}).mode).toBe('structured_extract');
    expect(buildPayload('stock_market', 'example', {}).mode).toBe('stock_market');
  });

  it('normalizes browser controls to backend strategy keys and arrays', () => {
    const payload = buildPayload('news', 'release updates', {
      maxUrls: 8,
      freshnessBias: '0.95',
      allowedDomains: [' allowed.example ', 'docs.example'],
      blockedDomains: ' blocked.example, ads.example ' as unknown as string[],
      preferRecent: true,
      timeRange: 'w',
    });

    expect(payload).toEqual({
      mode: 'news',
      query: 'release updates',
      context: {
        max_urls: 8,
        freshness_bias: '0.95',
        allowed_domains: ['allowed.example', 'docs.example'],
        blocked_domains: ['blocked.example', 'ads.example'],
        prefer_recent: true,
        time_range: 'w',
      },
    });
  });

  it('preserves automatic routing and unrelated mode options', () => {
    expect(buildPayload('auto', 'weather in Detroit', { location: 'Detroit' })).toEqual({
      mode: 'auto',
      query: 'weather in Detroit',
      context: { location: 'Detroit' },
    });
  });

  it('omits empty domain filters without inventing restrictions', () => {
    const payload = buildPayload('general', 'research', {
      allowedDomains: ' , ' as unknown as string[],
      blockedDomains: [],
    });
    expect(payload.context).toEqual({});
  });
});


describe('Intelligent Search governed deep-crawl transport', () => {
  const { buildPayload } = useSearchPayload();

  it('sends only implemented crawl settings in canonical snake_case', () => {
    const payload = buildPayload('general', 'public sources', {
      crawlEnabled: true,
      crawlMaxPages: 4,
      crawlMaxDepth: 2,
      crawlUseCache: false,
      crawlIncludeDomains: [' docs.example '],
      crawlExcludeDomains: ['blocked.docs.example'],
      crawlCaptureScreenshot: true,
      crawlStructuredSchema: '{"type":"article"}',
      crawlRespectRobotsTxt: false,
    });
    expect(payload).toEqual({
      mode: 'general',
      query: 'public sources',
      context: {},
      crawl: {
        enabled: true,
        max_pages: 4,
        max_depth: 2,
        use_cache: false,
        include_domains: ['docs.example'],
        exclude_domains: ['blocked.docs.example'],
      },
    });
  });

  it('does not forward inactive deep-crawl controls or imply traversal', () => {
    const payload = buildPayload('general', 'public sources', {
      crawlEnabled: false,
      crawlMaxPages: 50,
      crawlMaxDepth: 5,
    });
    expect(payload).toEqual({mode: 'general', query: 'public sources', context: {}});
  });
});


describe('Intelligent Search supported mode inputs', () => {
  const { buildPayload } = useSearchPayload();

  it('folds an explicit weather location into the query the provider parses', () => {
    // The live weather provider resolves the location from the query text
    // ("weather in Kingston, Jamaica"); a context-only location never reaches
    // it, so the control must also produce a parseable query.
    expect(buildPayload('weather', '', { location: 'Detroit, MI' })).toEqual({
      mode: 'weather', query: 'weather in Detroit, MI', context: { location: 'Detroit, MI' },
    });
    expect(buildPayload('weather', 'weekend plans', { location: 'Detroit, MI' }).query)
      .toBe('weekend plans weather in Detroit, MI');
  });

  it('translates company name for an empty market research query', () => {
    expect(buildPayload('stock_market', '', { companyName: 'Example Holdings' })).toEqual({
      mode: 'stock_market', query: '', context: { company_name: 'Example Holdings' },
    });
  });

  it('passes extraction JSON for the canonical runtime parser without an unsupported instruction control', () => {
    expect(MODE_CONFIG.structured_extract.visibleControls).toContain('schema');
    expect(MODE_CONFIG.structured_extract.visibleControls).not.toContain('instruction');
    expect(buildPayload('structured_extract', 'extract price', {
      schema: '{"fields":{"price":"USD ([0-9]+)"}}',
    })).toEqual({
      mode: 'structured_extract',
      query: 'extract price',
      context: { schema: '{"fields":{"price":"USD ([0-9]+)"}}' },
    });
  });
});

describe('Intelligent Search documentation and research controls', () => {
  const { buildPayload } = useSearchPayload();

  it('passes bounded documentation hints in the existing handler contract', () => {
    const payload = buildPayload('docs', 'release notes', {
      product: 'PostgreSQL', version: '17', docTypes: ' API, changelog ' as unknown as string[],
      allowedDomains: ['postgresql.org'],
    });
    expect(payload).toEqual({ mode: 'docs', query: 'release notes', context: {
      product: 'PostgreSQL', version: '17', target_doc_types: ['API', 'changelog'], allowed_domains: ['postgresql.org'],
    } });
    expect(MODE_CONFIG.docs.visibleControls).not.toContain('officialOnly');
  });

  it('maps deep research query caps without advertising a second hop control', () => {
    expect(buildPayload('deep_research', 'compare storage engines', { maxSubqueries: 1 }).context)
      .toEqual({ max_subqueries: 1 });
    expect(MODE_CONFIG.deep_research.visibleControls).not.toContain('maxHops');
    expect(MODE_CONFIG.deep_research.visibleControls).toContain('crawlOptions');
  });
});
