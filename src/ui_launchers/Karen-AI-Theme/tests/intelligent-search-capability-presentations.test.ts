import { describe, expect, it } from 'vitest';

import {
  capabilityPresentationMode,
  capabilitySourceRows,
  extractionFieldRows,
  foldWeatherLocation,
  publisherFromUrl,
  rowsHavePublicationDates,
  weatherDetailRows,
} from '../src/plugin_repo/intelligent-search/services/capabilityPresentation';
import { useSearchPayload } from '../src/plugin_repo/intelligent-search/hooks/useSearchPayload';
import type { IntelligentSearchResponse } from '../src/plugin_repo/intelligent-search/types';

function response(overrides: Partial<IntelligentSearchResponse> = {}): IntelligentSearchResponse {
  return {
    summary: '',
    mode: 'news',
    sources: [
      {
        id: 'source_0', url: 'https://www.jamaicaobserver.com/latest-news', title: 'Latest News',
        snippet: '  Reporting   snippet  ', domain: 'www.jamaicaobserver.com',
        evidence_level: 'fetched_page', publishedDate: '2026-12-23',
      },
      { id: 'source_1', url: 'javascript:alert(1)', title: 'bad' },
    ],
    ...overrides,
  } as IntelligentSearchResponse;
}

describe('capability presentation contract', () => {
  it('only claims a presentation for modes with a real contract', () => {
    expect(capabilityPresentationMode(response())).toBe('news');
    expect(capabilityPresentationMode(response({ mode: 'docs' }))).toBe('docs');
    expect(capabilityPresentationMode(response({ mode: 'general' }))).toBeNull();
    expect(capabilityPresentationMode(response({ mode: 'weather' }))).toBeNull();
    expect(capabilityPresentationMode(null)).toBeNull();
  });

  it('keeps only http(s) sources and preserves publisher, date and evidence level', () => {
    const rows = capabilitySourceRows(response());
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      url: 'https://www.jamaicaobserver.com/latest-news',
      publisher: 'www.jamaicaobserver.com',
      publishedDate: '2026-12-23',
      evidenceLevel: 'fetched_page',
      excerpt: 'Reporting snippet',
    });
    expect(rowsHavePublicationDates(rows)).toBe(true);
  });

  it('detects whether the provider actually reported publication dates', () => {
    const rows = capabilitySourceRows(response({
      sources: [{ id: 's', url: 'https://example.org/a', title: 'A' }],
    }));
    expect(rows).toHaveLength(1);
    expect(rows[0].publishedDate).toBeUndefined();
    expect(rows[0].publisher).toBe('example.org');
    expect(rowsHavePublicationDates(rows)).toBe(false);
    expect(publisherFromUrl('not a url')).toBe('');
  });

  it('builds bounded extraction rows only for structured_extract payloads', () => {
    const extract = response({
      mode: 'structured_extract',
      extractedData: { headline: 'Headline', count: 3, missing: null, nested: { a: 1 }, list: [1, 2] },
    });
    const fields = extractionFieldRows(extract);
    expect(fields?.map(field => [field.name, field.value, field.type])).toEqual([
      ['headline', 'Headline', 'text'],
      ['count', '3', 'number'],
      ['missing', null, 'null'],
      ['nested', '{"a":1}', 'object'],
      ['list', '[1,2]', 'list'],
    ]);
    expect(extractionFieldRows(response({ mode: 'news', extractedData: { a: 1 } }))).toBeNull();
    expect(extractionFieldRows(response({ mode: 'structured_extract', extractedData: undefined }))).toBeNull();
  });

  it('renders only observation fields the provider actually returned', () => {
    const rows = weatherDetailRows({
      temperature_f: 72.4, high_f: 81, low_f: 68, humidity: 74, wind_speed_mph: 11.5,
      precipitation_probability: 40, weather_code: 61, timezone: 'America/Jamaica',
      location: 'Kingston, JM', observed_at: '2026-12-24T04:15', provider: 'open_meteo',
    });
    expect(rows).toEqual([
      { label: 'High / low', value: '81 °F / 68 °F' },
      { label: 'Humidity', value: '74%' },
      { label: 'Precipitation probability', value: '40%' },
      { label: 'Wind', value: '11.5 mph' },
      { label: 'Provider condition code', value: 'WMO 61' },
      { label: 'Provider timezone', value: 'America/Jamaica' },
    ]);
    expect(weatherDetailRows({ temperature_f: 72.4 })).toEqual([]);
    expect(weatherDetailRows(null)).toEqual([]);
  });
});

describe('weather payload location wiring', () => {
  const { buildPayload } = useSearchPayload();

  it('folds the location control into the query the provider parses', () => {
    expect(buildPayload('weather', 'Kingston, Jamaica', {}).query).toBe('Kingston, Jamaica');
    expect(buildPayload('weather', '', { location: 'Detroit, MI' }).query).toBe('weather in Detroit, MI');
    expect(buildPayload('weather', 'weekend plans', { location: 'Kingston' }).query)
      .toBe('weekend plans weather in Kingston');
  });

  it('leaves an explicitly phrased weather question untouched', () => {
    expect(buildPayload('weather', 'weather in Detroit, MI', { location: 'Kingston' }).query)
      .toBe('weather in Detroit, MI');
    // "Kingston weather" alone does not satisfy the provider parser, so the
    // control still folds a parseable location phrase into the query.
    expect(buildPayload('weather', 'Kingston weather', { location: 'Kingston' }).query)
      .toBe('Kingston weather weather in Kingston');
  });

  it('does not alter other modes', () => {
    expect(buildPayload('news', 'latest Jamaica news', { location: 'Kingston' }).query).toBe('latest Jamaica news');
  });

  it('fold helper is deterministic for empty inputs', () => {
    expect(foldWeatherLocation('', '')).toBe('');
    expect(foldWeatherLocation('any question', '')).toBe('any question');
  });
});
