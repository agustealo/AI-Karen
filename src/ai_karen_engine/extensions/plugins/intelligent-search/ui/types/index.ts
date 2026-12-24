export type SearchModeId =
  | 'auto'
  | 'general'
  | 'news'
  | 'docs'
  | 'deep_research'
  | 'structured_extract'
  | 'weather'
  | 'stock_market';

export interface SearchSourceItem {
  id: string;
  url: string;
  title: string;
  snippet?: string;
  content?: string;
  full_content?: string | null;
  article_preview?: string | null;
  readable_content?: string | null;
  article_complete?: boolean;
  article_char_count?: number;
  article_id?: string | null;
  markdown?: string;
  extracted_data?: Record<string, unknown>;
  publishedDate?: string;
  relevanceScore?: number;
  evidence_level?: 'fetched_page' | 'search_snippet';
  domain?: string;
  links?: Array<{ url: string; text: string; category?: string }>;
  media?: Record<string, unknown>;
}

export interface SearchResultItem {
  id: string;
  title: string;
  url: string;
  domain?: string;
  snippet?: string;
  content?: string;
  score?: number;
  ranking_basis?: 'passage_lexical' | 'source_context';
  markdown?: string;
  extracted_data?: Record<string, unknown>;
}

export interface CrawlDiagnostics {
  enabled: boolean;
  engine: string;
  status: string;
  pages_requested: number;
  pages_succeeded: number;
  pages_failed: number;
  latency_ms: number;
  capabilities: Record<string, boolean>;
  degraded: boolean;
  degradation_reason?: string;
}

export interface SearchDiagnostics {
  mode: SearchModeId;
  strategy?: string;
  latencyMs?: number;
  sourceCount?: number;
  urlsFound?: number;
  pagesCrawled?: number;
  chunksProduced?: number;
  warnings?: string[];
  degraded?: boolean;
}

export interface WeatherCondition {
  temp: number;
  condition: string;
  humidity?: number;
  windSpeed?: number;
  windDirection?: string;
  feelsLike?: number;
  pressure?: number;
  uvIndex?: number;
  visibility?: number;
  precipProbability?: number;
  icon?: string;
}

export interface WeatherForecast {
  date: string;
  high: number;
  low: number;
  condition: string;
  precipProbability?: number;
  icon?: string;
}

export interface WeatherAlert {
  event: string;
  severity: string;
  description: string;
  start: string;
  end: string;
}

export interface WeatherResult {
  location: string;
  current?: WeatherCondition;
  daily?: WeatherForecast[];
  hourly?: WeatherCondition[];
  alerts?: WeatherAlert[];
  units: 'metric' | 'imperial';
}

export interface SearchEvidenceGraph {
  version: number;
  kind: 'retrieval_evidence';
  status: 'available' | 'empty';
  truncated: boolean;
  nodes: Array<{
    id: string;
    kind: 'source' | 'passage';
    label: string;
    url: string;
    evidence_level: 'fetched_page' | 'search_snippet';
    article_id?: string | null;
    published_at?: string | null;
  }>;
  edges: Array<{
    id: string;
    from: string;
    to: string;
    type: 'DERIVED_FROM';
    provenance_url: string;
    verification_state: 'source_matched';
  }>;
}

export interface IntelligentSearchResponse {
  summary: string;
  runtimeAnswer?: { text: string; provider: string; model: string };
  citations?: Array<{ url: string; title: string; sourceId: string }>;
  query?: string;
  mode?: SearchModeId | string;
  status?: string;
  provider?: string;
  total_results?: number;
  search_time?: number;
  can_execute?: boolean;
  reason?: string;
  sources?: SearchSourceItem[];
  evidenceGraph?: SearchEvidenceGraph;
  extractedData?: Record<string, unknown>;
  insights?: string[];
  diagnostics?: SearchDiagnostics;
  crawl?: CrawlDiagnostics;
  results?: SearchResultItem[];
  liveSearch?: {
    mode?: string;
    query?: string;
    expanded_queries?: string[];
    urls?: string[];
    crawl_results?: Array<Record<string, unknown>>;
    processed_chunks?: Array<Record<string, unknown>>;
  };
  metadata?: Record<string, unknown>;
  execution_time_ms?: number;
  weather?: WeatherResult;
}

export interface PluginExecutionEnvelope<T> {
  success?: boolean;
  result?: T;
  data?: T;
  payload?: T;
  error?: string;
  message?: string;
}

export interface IntelligentSearchOptions {
  maxUrls?: number;
  freshnessBias?: string;
  allowedDomains?: string[];
  blockedDomains?: string[];
  timeRange?: string;
  preferRecent?: boolean;
  product?: string;
  version?: string;
  officialOnly?: boolean;
  docTypes?: string[];
  maxSubqueries?: number;
  maxHops?: number;
  sourceDiversity?: number;
  schema?: string;
  instruction?: string;
  targetFields?: string[];
  targetSelectors?: string[];
  location?: string;
  units?: string;
  includeCurrent?: boolean;
  includeHourly?: boolean;
  includeDaily?: boolean;
  includeAlerts?: boolean;
  ticker?: string;
  companyName?: string;
  exchange?: string;
  includePriceAction?: boolean;
  includeCompanyNews?: boolean;
  includeEarnings?: boolean;

  // Crawl4AI-specific options
  crawlEnabled?: boolean;
  crawlMaxPages?: number;
  crawlMaxDepth?: number;
  crawlCaptureScreenshot?: boolean;
  crawlUseCache?: boolean;
  crawlRespectRobotsTxt?: boolean;
  crawlIncludeDomains?: string[];
  crawlExcludeDomains?: string[];
  crawlExtractLinks?: boolean;
  crawlExtractMedia?: boolean;
  crawlExtractCleanedHtml?: boolean;
  crawlStructuredSchema?: string;
  crawlWaitForSelector?: string;
}

export interface IntelligentSearchState {
  query: string;
  mode: SearchModeId;
  options: IntelligentSearchOptions;
  isLoading: boolean;
  error: Error | null;
  response: IntelligentSearchResponse | null;
  /** Last successful request, never inferred from editable form fields. */
  completedSearch?: { query: string; mode: SearchModeId } | null;
  /** True when visible evidence belongs to a previous request configuration. */
  isResultsStale?: boolean;
}

export interface SavedInvestigationSummary {
  id: string;
  title: string;
  query: string;
  mode: string;
  current_revision: number;
  created_at: string;
  updated_at: string;
}

export interface SavedInvestigationEvidence {
  revision: number;
  query: string;
  mode: string;
  snapshot: Partial<IntelligentSearchResponse> & Record<string, unknown>;
  snapshot_bytes: number;
  source_count: number;
  citation_count: number;
  degraded: boolean;
  provider: string;
  model: string;
  created_at: string;
}

export interface SavedInvestigation extends SavedInvestigationSummary {
  evidence: SavedInvestigationEvidence;
}

// Aliases for backward compatibility if needed, but primary naming is now IntelligentSearch
export type WebSearchResponse = IntelligentSearchResponse;
export type WebSearchOptions = IntelligentSearchOptions;
export type WebSearchState = IntelligentSearchState;
