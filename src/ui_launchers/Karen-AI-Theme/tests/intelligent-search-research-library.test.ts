import { describe, expect, it } from 'vitest';

import {
  buildInvestigationSaveInput,
  defaultInvestigationTitle,
  formatInvestigationUpdated,
  restoreInvestigationState,
} from '../src/plugin_repo/intelligent-search/services/researchLibrary';
import type { SavedInvestigation } from '../src/plugin_repo/intelligent-search/types';

function saved(): SavedInvestigation {
  return {
    id: '11111111-1111-4111-8111-111111111111',
    title: 'Jamaica briefing',
    query: 'latest Jamaica news',
    mode: 'news',
    current_revision: 2,
    created_at: '2026-12-24T10:00:00Z',
    updated_at: '2026-12-24T11:00:00Z',
    evidence: {
      revision: 2,
      query: 'latest Jamaica news',
      mode: 'news',
      snapshot: {
        summary: 'Recent reporting.',
        sources: [{ id: 's1', url: 'https://example.org/a', title: 'Headline', snippet: 'text' }],
        citations: [{ url: 'https://example.org/a', title: 'Headline', sourceId: 's1' }],
        runtimeAnswer: { text: 'Answer.', provider: 'hermes_proxy', model: 'deepseek/deepseek-v4.1-flash' },
      },
      snapshot_bytes: 512,
      source_count: 1,
      citation_count: 1,
      degraded: false,
      provider: 'hermes_proxy',
      model: 'deepseek/deepseek-v4.1-flash',
      created_at: '2026-12-24T11:00:00Z',
    },
  };
}

function sampleWith(changes: {
  mode?: string;
  degraded?: boolean;
  snapshot?: Record<string, unknown>;
}): SavedInvestigation {
  const base = saved();
  return {
    ...base,
    mode: changes.mode ?? base.mode,
    evidence: {
      ...base.evidence,
      degraded: changes.degraded ?? base.evidence.degraded,
      snapshot: (changes.snapshot ?? base.evidence.snapshot) as SavedInvestigation['evidence']['snapshot'],
    },
  };
}

describe('research library restore contract', () => {
  it('restores identity from the investigation and evidence from the snapshot', () => {
    const restored = restoreInvestigationState(saved());
    expect(restored.mode).toBe('news');
    expect(restored.query).toBe('latest Jamaica news');
    expect(restored.response.mode).toBe('news');
    expect(restored.response.query).toBe('latest Jamaica news');
    expect(restored.response.sources?.[0].url).toBe('https://example.org/a');
    expect(restored.response.runtimeAnswer?.text).toBe('Answer.');
    expect(restored.response.status).toBe('ok');
    expect(restored.response.metadata).toMatchObject({ restored_from_library: true, restored_revision: 2 });
    expect(restored.completedSearch).toEqual({ mode: 'news', query: 'latest Jamaica news' });
  });

  it('never upgrades a degraded snapshot or an unknown mode', () => {
    const restored = restoreInvestigationState(sampleWith({ degraded: true, mode: 'retired_mode' }));
    expect(restored.response.status).toBe('degraded');
    expect(restored.mode).toBe('auto');
  });

  it('does not invent evidence when the snapshot is empty', () => {
    const restored = restoreInvestigationState(sampleWith({ snapshot: {} }));
    expect(restored.response.summary).toBe('');
    expect(restored.response.sources).toBeUndefined();
    expect(restored.response.citations).toBeUndefined();
  });
});

describe('research library save payload', () => {
  it('uses the completed request identity, not the draft form', () => {
    const input = buildInvestigationSaveInput('latest Jamaica news', 'news', { summary: 'x' });
    expect(input.query).toBe('latest Jamaica news');
    expect(input.mode).toBe('news');
    expect(input.title).toBe('latest Jamaica news');
  });

  it('keeps an explicit title and falls back honestly for empty queries', () => {
    expect(buildInvestigationSaveInput('', 'weather', { summary: 'x' }, 'Kingston weather').title)
      .toBe('Kingston weather');
    expect(buildInvestigationSaveInput('', 'weather', { summary: 'x' }).query).toContain('search');
  });

  it('bounds titles to the server contract', () => {
    expect(defaultInvestigationTitle('  a   b  ')).toBe('a b');
    expect(defaultInvestigationTitle('')).toBe('Research investigation');
    expect(defaultInvestigationTitle('x'.repeat(400)).length).toBe(200);
    expect(formatInvestigationUpdated('not-a-date')).toBe('');
  });
});
