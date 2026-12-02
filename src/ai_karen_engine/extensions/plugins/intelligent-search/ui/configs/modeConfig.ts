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
    label: 'General Search',
    description: 'Broad web search',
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
    label: 'Docs',
    description: 'Technical docs and API guides',
    visibleControls: ['product', 'version', 'officialOnly', 'docTypes'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  deep_research: {
    label: 'Deep Research',
    description: 'Multi-source synthesis and comparison',
    visibleControls: ['maxSubqueries', 'maxHops', 'sourceDiversity', 'crawlOptions'],
    resultTabs: ['results', 'sources', 'extractedData', 'insights', 'diagnostics'],
  },
  structured_extract: {
    label: 'Structured Extract',
    description: 'Extract fields and structured results',
    visibleControls: ['schema', 'instruction', 'targetFields', 'targetSelectors'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
  weather: {
    label: 'Weather',
    description: 'Current conditions and forecast',
    // Only user-selected location is currently consumed by the canonical
    // live observation provider; do not claim optional hourly/units controls.
    visibleControls: ['location'],
    resultTabs: ['results', 'extractedData', 'diagnostics'],
  },
  stock_market: {
    label: 'Stock Market',
    description: 'Market context and company signals',
    // This mode performs market-related web research, not live price feeds.
    visibleControls: ['ticker', 'companyName'],
    resultTabs: ['results', 'sources', 'extractedData', 'diagnostics'],
  },
};
