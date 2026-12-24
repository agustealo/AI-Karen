import { describe, expect, it, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import React from 'react';

import {
  buildEvidenceTimeline,
  buildExtractionCsv,
  buildObservedActivity,
  buildSourcesCsv,
  exportFileName,
  hasEvidenceTimeline,
  isTimelineDate,
} from '../src/plugin_repo/intelligent-search/services/researchLenses';
import { ResultsWorkspace } from '../src/plugin_repo/intelligent-search/components/ResultsWorkspace';
import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import type { IntelligentSearchResponse, IntelligentSearchState } from '../src/plugin_repo/intelligent-search/types';

afterEach(cleanup);

function stateWith(response: IntelligentSearchResponse, mode: IntelligentSearchState['mode']): IntelligentSearchState {
  return {
    query: 'q', mode, options: {}, isLoading: false, error: null,
    response, completedSearch: { query: 'q', mode }, isResultsStale: false,
  };
}

const dated = {
  summary: '', mode: 'news', status: 'success',
  sources: [
    { id: 's1', url: 'https://example.org/two', title: 'Second "quoted", story', domain: 'example.org', publishedDate: '2026-12-20', evidence_level: 'search_snippet' },
    { id: 's2', url: 'https://example.org/one', title: 'First story', domain: 'example.org', publishedDate: '2026-12-01', evidence_level: 'fetched_page' },
    { id: 's3', url: 'https://example.org/undated', title: 'Undated' },
    { id: 's4', url: 'https://example.org/bogus', title: 'Bogus date', publishedDate: 'Not disclosed' },
    { id: 's5', url: 'javascript:alert(1)', title: 'bad', publishedDate: '2026-12-05' },
  ],
  citations: [],
  metadata: { provider: 'searxng', degraded: false, correlation_id: 'corr-123', search_providers: ['searxng'] },
  diagnostics: { mode: 'news', urlsFound: 4, pagesCrawled: 2, chunksProduced: 9, latencyMs: 321 },
} as unknown as IntelligentSearchResponse;

describe('timeline lens qualification', () => {
  it('keeps only real bounded calendar dates', () => {
    expect(isTimelineDate('2026-12-20')).toBe(true);
    expect(isTimelineDate('2026-12-20T10:30:00Z')).toBe(true);
    expect(isTimelineDate('Not disclosed')).toBe(false);
    expect(isTimelineDate('20/12/2026')).toBe(false);
    expect(isTimelineDate('1969-12-31')).toBe(false);
    expect(isTimelineDate('2101-01-01')).toBe(false);
  });

  it('sorts dated http(s) evidence ascending and drops everything else', () => {
    const events = buildEvidenceTimeline(dated);
    expect(events.map(event => event.date)).toEqual(['2026-12-01', '2026-12-20']);
    expect(events[1].title).toBe('Second "quoted", story');
    expect(events[0].evidenceKind).toBe('fetched_page');
    expect(hasEvidenceTimeline(dated)).toBe(true);
    expect(hasEvidenceTimeline({ ...dated, sources: [{ id: 'x', url: 'https://x.org/a' }] } as unknown as IntelligentSearchResponse)).toBe(false);
  });
});

describe('structured export', () => {
  it('escapes CSV cells and allowlists only evidence columns', () => {
    const csv = buildSourcesCsv(dated);
    expect(csv).toBeTruthy();
    expect(csv?.split('\n')[0]).toBe('title,url,domain,evidence_level,published_date,source_id');
    expect(csv).toContain('"Second ""quoted"", story"');
    expect(csv).not.toContain('correlation_id');
    expect(csv).not.toContain('javascript:');
    // header + the four http(s) sources (the javascript: entry is dropped)
    expect(csv?.trim().split('\n')).toHaveLength(5);
  });

  it('bounds rows and returns null when nothing may be exported', () => {
    const many = {
      ...dated,
      sources: Array.from({ length: 201 }, (_, index) => ({
        id: `s${index}`, url: `https://example.org/${index}`, title: `T${index}`,
      })),
    } as unknown as IntelligentSearchResponse;
    expect(buildSourcesCsv(many)?.trim().split('\n')).toHaveLength(201); // header + 200 rows
    expect(buildSourcesCsv({ ...dated, sources: [] } as unknown as IntelligentSearchResponse)).toBeNull();
    expect(buildExtractionCsv(dated)).toBeNull();
    expect(exportFileName('sources', 'news')).toBe('karen-sources-news.csv');
    expect(exportFileName('fields', 'structured_extract')).toBe('karen-fields-structured_extract.csv');
  });

  it('neutralizes spreadsheet formula injection while keeping real numbers', () => {
    const extract = {
      ...dated, mode: 'structured_extract',
      extractedData: {
        note: '=SUM(A1:A9)', plus: '+cmd', at: '@cmd', delta: -5, ratio: 3.14,
        lead: '\t=cmd', minusText: '-5+cmd',
      },
    } as unknown as IntelligentSearchResponse;
    const csv = buildExtractionCsv(extract) as string;
    expect(csv).toContain(`note,"'=SUM(A1:A9)",text`);
    expect(csv).toContain(`plus,"'+cmd",text`);
    expect(csv).toContain(`at,"'@cmd",text`);
    expect(csv).toContain('delta,-5,number');
    expect(csv).toContain('ratio,3.14,decimal');
    expect(csv).toContain(`lead,"'\t=cmd",text`);
    expect(csv).toContain(`minusText,"'-5+cmd",text`);

    const withFormulaTitle = {
      ...dated,
      sources: [{ id: 'f1', url: 'https://example.org/f', title: '=1+1' }],
    } as unknown as IntelligentSearchResponse;
    expect(buildSourcesCsv(withFormulaTitle)).toContain(`"'=1+1",https://example.org/f`);
  });

  it('exports extraction fields with values and types', () => {
    const extract = {
      ...dated, mode: 'structured_extract',
      extractedData: { headline: 'T, "Q"', missing: null },
    } as unknown as IntelligentSearchResponse;
    const csv = buildExtractionCsv(extract);
    expect(csv?.split('\n')[0]).toBe('field,value,type');
    expect(csv).toContain('headline,"T, ""Q""",text');
    expect(csv).toContain('missing,,null');
  });
});

describe('observed activity lens', () => {
  it('lists only reported receipts', () => {
    const rows = buildObservedActivity(dated);
    expect(rows).toContainEqual({ label: 'Retrieval receipt', value: '4 URLs identified · 2 pages processed · 9 retrieval units produced' });
    expect(rows).toContainEqual({ label: 'Observed latency', value: '321 ms' });
    expect(rows).toContainEqual({ label: 'Sources retrieved', value: '5' });
    expect(rows).toContainEqual({ label: 'Degraded', value: 'No' });
    expect(rows).toContainEqual({ label: 'Correlation', value: 'corr-123' });
  });

  it('is unavailable when nothing was observed', () => {
    expect(buildObservedActivity(null)).toBeNull();
    expect(buildObservedActivity({ summary: '', sources: [] } as unknown as IntelligentSearchResponse)).toBeNull();
  });
});

describe('lenses and export in the workspace', () => {
  it('shows the Timeline lens only with dated evidence and opens it', () => {
    render(<ResultsWorkspace state={stateWith(dated, 'news')} modeConfig={MODE_CONFIG.news} />);
    fireEvent.click(screen.getByRole('button', { name: /research tools/i }));
    const timelineTab = screen.getByRole('button', { name: /show timeline search information/i });
    fireEvent.click(timelineTab);
    expect(screen.getByRole('heading', { name: 'Source publication timeline' })).toBeTruthy();
    expect(screen.getByText(/not the dates the described events occurred/i)).toBeTruthy();
    expect(screen.getByText('2026-12-01')).toBeTruthy();
  });

  it('omits the Timeline lens without dated evidence', () => {
    const undated = { ...dated, sources: [{ id: 's', url: 'https://example.org/a', title: 'A' }] } as unknown as IntelligentSearchResponse;
    render(<ResultsWorkspace state={stateWith(undated, 'news')} modeConfig={MODE_CONFIG.news} />);
    fireEvent.click(screen.getByRole('button', { name: /research tools/i }));
    expect(screen.queryByRole('button', { name: /show timeline search information/i })).toBeNull();
  });

  it('exports sources CSV from the news presentation', async () => {
    const blobs: Blob[] = [];
    const originalCreate = URL.createObjectURL;
    (URL as unknown as { createObjectURL: (blob: Blob) => string }).createObjectURL = (blob: Blob) => { blobs.push(blob); return 'blob:mock'; };
    (URL as unknown as { revokeObjectURL: (url: string) => void }).revokeObjectURL = () => {};
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(<ResultsWorkspace state={stateWith(dated, 'news')} modeConfig={MODE_CONFIG.news} />);
    fireEvent.click(screen.getByRole('button', { name: /export retrieved sources as csv/i }));
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(await blobs[0].text()).toContain('title,url,domain,evidence_level,published_date,source_id');
    (URL as unknown as { createObjectURL: unknown }).createObjectURL = originalCreate;
  });
});
