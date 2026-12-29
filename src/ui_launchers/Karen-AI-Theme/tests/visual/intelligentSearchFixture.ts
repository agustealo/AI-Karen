/**
 * Deterministic evidence for the visual matrix.
 *
 * The capture run must not depend on which investigation the owner happened to
 * save last, nor on a live search's ranking. Every state is seeded from this
 * fixture through Playwright route interception; the real backend journey is
 * exercised separately by the functional acceptance spec.
 */
import type { SavedInvestigation, SavedInvestigationSummary } from '../../src/plugin_repo/intelligent-search/types';

const UPDATED_AT = '2026-12-01T12:00:00.000Z';

export const FIXTURE_SUMMARIES: SavedInvestigationSummary[] = [
  {
    id: 'kis-visual-fixture',
    title: 'Jamaica news fixture',
    query: 'jamaica news',
    mode: 'news',
    current_revision: 1,
    created_at: UPDATED_AT,
    updated_at: UPDATED_AT,
  },
  {
    id: 'kis-visual-fixture-two',
    title: 'Harbour dredging fixture',
    query: 'harbour dredging',
    mode: 'general',
    current_revision: 2,
    created_at: UPDATED_AT,
    updated_at: UPDATED_AT,
  },
];

export const FIXTURE_SNAPSHOT: SavedInvestigation['evidence']['snapshot'] = {
  summary: 'Two Kingston outlets reported the same harbour schedule.',
  query: 'jamaica news',
  mode: 'news',
  status: 'success',
  provider: 'searxng',
  runtimeAnswer: {
    text: 'The Kingston harbour schedule was reported consistently by two independent outlets. Both describe the same December window and cite the port authority.',
    provider: 'searxng',
    model: 'fixture-synthesis',
  },
  citations: [
    { title: 'Jamaica Gleaner', url: 'https://jamaica-gleaner.com/article/harbour-schedule', sourceId: 'source-gleaner' },
    { title: 'Jamaica Observer', url: 'https://www.jamaicaobserver.com/news/harbour-window', sourceId: 'source-observer' },
  ],
  sources: [
    {
      id: 'source-gleaner',
      url: 'https://jamaica-gleaner.com/article/harbour-schedule',
      title: 'Jamaica Gleaner — harbour schedule',
      domain: 'jamaica-gleaner.com',
      evidence_level: 'fetched_page',
      content: 'The port authority confirmed the December window for the Kingston harbour dredging schedule.',
    },
    {
      id: 'source-observer',
      url: 'https://www.jamaicaobserver.com/news/harbour-window',
      title: 'Jamaica Observer — harbour window',
      domain: 'jamaicaobserver.com',
      evidence_level: 'fetched_page',
      content: 'Independent reporting describes the same December window and cites the port authority.',
    },
    {
      id: 'source-port',
      url: 'https://portjam.com/notices/harbour',
      title: 'Port Authority of Jamaica — notices',
      domain: 'portjam.com',
      evidence_level: 'fetched_page',
      content: 'Notice 14 lists the harbour maintenance window and its operating constraints.',
    },
  ],
  results: [
    {
      id: 'result-gleaner',
      url: 'https://jamaica-gleaner.com/article/harbour-schedule',
      title: 'Harbour schedule confirmed',
      content: 'The port authority confirmed the December window for the Kingston harbour dredging schedule.',
    },
    {
      id: 'result-observer',
      url: 'https://www.jamaicaobserver.com/news/harbour-window',
      title: 'Harbour window reported',
      content: 'Independent reporting describes the same December window and cites the port authority.',
    },
  ],
  metadata: { provider: 'searxng', degraded: false, search_providers: ['searxng'] },
  diagnostics: {
    mode: 'news',
    strategy: 'fixture',
    degraded: false,
    warnings: [],
    latencyMs: 120,
    sourceCount: 3,
    urlsFound: 3,
    pagesCrawled: 3,
    chunksProduced: 2,
  },
} as const;

export const FIXTURE_INVESTIGATION: SavedInvestigation = {
  id: 'kis-visual-fixture',
  title: 'Jamaica news fixture',
  query: 'jamaica news',
  mode: 'news',
  current_revision: 1,
  created_at: UPDATED_AT,
  updated_at: UPDATED_AT,
  evidence: {
    revision: 1,
    query: 'jamaica news',
    mode: 'news',
    snapshot: FIXTURE_SNAPSHOT,
    snapshot_bytes: 4096,
    source_count: 3,
    citation_count: 2,
    degraded: false,
    provider: 'searxng',
    model: 'fixture-synthesis',
    created_at: UPDATED_AT,
  },
};

export const INVESTIGATIONS_ROUTE = '**/api/plugins/search/investigations**';
