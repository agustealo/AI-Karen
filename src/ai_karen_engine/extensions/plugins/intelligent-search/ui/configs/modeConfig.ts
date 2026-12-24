import { SearchModeId } from '../types';

export interface ModeConfigItem {
  label: string;
  description: string;
  visibleControls: string[];
  resultTabs: string[];
}

export const MODE_CONFIG: Record<SearchModeId, ModeConfigItem> = {
  auto: {
    label: 'Automatic',
    description: 'Karen selects the appropriate search capability',
    visibleControls: [],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  general: {
    label: 'Web Search',
    description: 'Broad web search with supporting sources',
    visibleControls: ['maxUrls', 'freshnessBias', 'allowedDomains', 'blockedDomains', 'crawlOptions'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  news: {
    label: 'News',
    description: 'Recent reporting and updates',
    visibleControls: ['timeRange', 'preferRecent', 'allowedDomains', 'blockedDomains'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  docs: {
    label: 'Documentation',
    description: 'Technical docs and API guides',
    visibleControls: ['product', 'version', 'docTypes', 'maxUrls', 'allowedDomains', 'blockedDomains'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  deep_research: {
    label: 'Deep Research',
    description: 'Multi-source research with bounded search and crawling',
    visibleControls: ['maxSubqueries', 'maxUrls', 'allowedDomains', 'blockedDomains', 'crawlOptions'],
    resultTabs: ['results', 'sources', 'extractedData', 'insights', 'diagnostics'],
  },
  structured_extract: {
    label: 'Extract Data',
    description: 'Extract named fields from fetched pages with source evidence',
    visibleControls: ['schema', 'maxUrls', 'allowedDomains', 'blockedDomains'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  weather: {
    label: 'Weather',
    description: 'Current provider-supported conditions; observations only',
    // Only user-selected location is currently consumed by the canonical
    // live observation provider; do not claim optional hourly/units controls.
    visibleControls: ['location'],
    resultTabs: ['results', 'extractedData', 'diagnostics'],
  },
  stock_market: {
    label: 'Market Research',
    description: 'Market-related web research and company context, not live price feeds',
    // This mode performs market-related web research, not live price feeds.
    visibleControls: ['ticker', 'companyName'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
};
