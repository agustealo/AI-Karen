import React from 'react';
import { describe, expect, it } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

import { ResultsWorkspace } from '../src/plugin_repo/intelligent-search/components/ResultsWorkspace';
import { MODE_CONFIG } from '../src/plugin_repo/intelligent-search/configs/modeConfig';
import type { IntelligentSearchResponse, IntelligentSearchState } from '../src/plugin_repo/intelligent-search/types';

afterEach(cleanup);

function stateWith(response: IntelligentSearchResponse, mode: IntelligentSearchState['mode']): IntelligentSearchState {
  return {
    query: 'question',
    mode,
    options: {},
    isLoading: false,
    error: null,
    response,
    completedSearch: { query: 'question', mode },
    isResultsStale: false,
  };
}

const newsResponse = {
  summary: '',
  mode: 'news',
  status: 'success',
  sources: [
    { id: 'source_0', url: 'https://www.jamaicaobserver.com/latest-news', title: 'Latest News', snippet: 'Reporting', domain: 'www.jamaicaobserver.com', evidence_level: 'fetched_page' },
    { id: 'source_1', url: 'https://jamaica-gleaner.com/latest', title: 'Gleaner latest', snippet: 'More reporting', domain: 'jamaica-gleaner.com', evidence_level: 'search_snippet' },
  ],
  citations: [],
  metadata: {},
} as unknown as IntelligentSearchResponse;

describe('capability presentations render inside the evidence workspace', () => {
  it('renders the news presentation with the honest no-dates note', () => {
    render(<ResultsWorkspace state={stateWith(newsResponse, 'news')} modeConfig={MODE_CONFIG.news} />);
    expect(screen.getByRole('heading', { name: 'Recent reporting' })).toBeTruthy();
    expect(screen.getByText(/did not report publication dates/i)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Show source: Latest News' })).toBeTruthy();
    expect(screen.getByText('Fetched page')).toBeTruthy();
    expect(screen.getByText('Search snippet')).toBeTruthy();
  });

  it('renders market research with the not-live-price-feeds disclaimer', () => {
    render(<ResultsWorkspace state={stateWith({ ...newsResponse, mode: 'stock_market' }, 'stock_market')} modeConfig={MODE_CONFIG.stock_market} />);
    expect(screen.getByRole('heading', { name: 'Company & market context' })).toBeTruthy();
    expect(screen.getByText(/not live price feeds/i)).toBeTruthy();
  });

  it('renders the documentation presentation', () => {
    render(<ResultsWorkspace state={stateWith({ ...newsResponse, mode: 'docs' }, 'docs')} modeConfig={MODE_CONFIG.docs} />);
    expect(screen.getByRole('heading', { name: 'Technical sources' })).toBeTruthy();
  });

  it('renders extraction fields with explicit Not found values', () => {
    const extract = {
      ...newsResponse, mode: 'structured_extract',
      extractedData: { headline: 'Headline', price: null },
    } as unknown as IntelligentSearchResponse;
    render(<ResultsWorkspace state={stateWith(extract, 'structured_extract')} modeConfig={MODE_CONFIG.structured_extract} />);
    expect(screen.getByRole('heading', { name: 'Extracted fields' })).toBeTruthy();
    expect(screen.getByText('Not found')).toBeTruthy();
    expect(screen.getByText('headline')).toBeTruthy();
  });

  it('renders the weather observation with only provider-supplied details', () => {
    const weather = {
      ...newsResponse, mode: 'weather', citations: [],
      extractedData: {
        temperature_f: 72.4, high_f: 81, low_f: 68, humidity: 74, wind_speed_mph: 11.5,
        weather_code: 61, location: 'Kingston, JM', observed_at: '2026-12-24T04:15', provider: 'open_meteo',
      },
      sources: [{ id: 's', url: 'https://api.open-meteo.com/v1/forecast', title: 'Observation', snippet: 'obs' }],
    } as unknown as IntelligentSearchResponse;
    render(<ResultsWorkspace state={stateWith(weather, 'weather')} modeConfig={MODE_CONFIG.weather} />);
    expect(screen.getByRole('heading', { name: 'Kingston, JM' })).toBeTruthy();
    expect(screen.getByText('Humidity')).toBeTruthy();
    expect(screen.getByText('74%')).toBeTruthy();
    expect(screen.getByText('Wind')).toBeTruthy();
    expect(screen.getByText('WMO 61')).toBeTruthy();

    cleanup();
    const weatherMinimal = {
      ...weather,
      extractedData: { temperature_f: 70, location: 'Kingston, JM', observed_at: '2026-12-24T04:15' },
    } as unknown as IntelligentSearchResponse;
    render(<ResultsWorkspace state={stateWith(weatherMinimal, 'weather')} modeConfig={MODE_CONFIG.weather} />);
    expect(screen.getByRole('heading', { name: 'Kingston, JM' })).toBeTruthy();
    expect(screen.queryByText('Humidity')).toBeNull();
    expect(screen.queryByText('Wind')).toBeNull();
  });

  it('adds no capability presentation for modes without one', () => {
    render(<ResultsWorkspace state={stateWith({ ...newsResponse, mode: 'general' }, 'general')} modeConfig={MODE_CONFIG.general} />);
    expect(screen.queryByRole('heading', { name: 'Recent reporting' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Technical sources' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Extracted fields' })).toBeNull();
  });
});
