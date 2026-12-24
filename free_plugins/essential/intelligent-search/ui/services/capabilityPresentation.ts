import { IntelligentSearchResponse, SearchSourceItem } from '../types';

/**
 * Capability presentation helpers. Every field read here exists in a live
 * backend contract (verified against the runtime and plugin execute paths);
 * nothing is inferred or fabricated. Presentations degrade to nothing when
 * their contract fields are absent, and the workspace falls back to the
 * generic evidence tabs.
 */

export type CapabilityPresentationMode = 'news' | 'docs' | 'stock_market' | 'structured_extract';

export interface CapabilitySourceRow {
  sourceId: string;
  url: string;
  title: string;
  publisher: string;
  publishedDate?: string;
  evidenceLevel?: 'fetched_page' | 'search_snippet';
  excerpt?: string;
}

export interface ExtractedFieldRow {
  name: string;
  value: string | null;
  type: string;
}

export interface WeatherDetailRow {
  label: string;
  value: string;
}

const MAX_SOURCE_ROWS = 12;
const MAX_SOURCE_EXCERPT = 240;
const MAX_FIELD_ROWS = 24;
const MAX_FIELD_VALUE = 200;

const PRESENTATION_MODES = new Set<string>(['news', 'docs', 'stock_market', 'structured_extract']);

export function capabilityPresentationMode(
  response: IntelligentSearchResponse | null | undefined,
): CapabilityPresentationMode | null {
  const mode = typeof response?.mode === 'string' ? response.mode : '';
  return PRESENTATION_MODES.has(mode) ? mode as CapabilityPresentationMode : null;
}

function boundedText(value: unknown, limit: number): string | undefined {
  if (typeof value !== 'string') return undefined;
  const clean = value.replace(/\s+/g, ' ').trim();
  return clean ? clean.slice(0, limit) : undefined;
}

function httpUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const clean = value.trim();
  return clean.startsWith('https://') || clean.startsWith('http://') ? clean : null;
}

export function publisherFromUrl(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return '';
  }
}

export function capabilitySourceRows(
  response: IntelligentSearchResponse | null | undefined,
): CapabilitySourceRow[] {
  const sources = Array.isArray(response?.sources) ? response.sources : [];
  return sources.slice(0, MAX_SOURCE_ROWS).flatMap((source: SearchSourceItem, index) => {
    const url = httpUrl(source?.url);
    if (!url) return [];
    return [{
      sourceId: typeof source.id === 'string' && source.id ? source.id : String(index),
      url,
      title: boundedText(source.title, 300) || url,
      publisher: boundedText(source.domain, 255) || publisherFromUrl(url),
      ...(boundedText(source.publishedDate, 64) ? { publishedDate: boundedText(source.publishedDate, 64) as string } : {}),
      ...(source.evidence_level === 'fetched_page' || source.evidence_level === 'search_snippet'
        ? { evidenceLevel: source.evidence_level } : {}),
      ...(boundedText(source.snippet ?? source.content, MAX_SOURCE_EXCERPT)
        ? { excerpt: boundedText(source.snippet ?? source.content, MAX_SOURCE_EXCERPT) as string } : {}),
    }];
  });
}

export function rowsHavePublicationDates(rows: CapabilitySourceRow[]): boolean {
  return rows.some(row => Boolean(row.publishedDate));
}

function fieldValue(value: unknown): { value: string | null; type: string } {
  if (value === null || value === undefined) return { value: null, type: 'null' };
  if (typeof value === 'string') return { value: value.slice(0, MAX_FIELD_VALUE), type: 'text' };
  if (typeof value === 'number') return { value: String(value), type: Number.isSafeInteger(value) ? 'number' : 'decimal' };
  if (typeof value === 'boolean') return { value: value ? 'true' : 'false', type: 'boolean' };
  try {
    const encoded = JSON.stringify(value);
    if (typeof encoded === 'string') return { value: encoded.slice(0, MAX_FIELD_VALUE), type: Array.isArray(value) ? 'list' : 'object' };
  } catch {
    return { value: null, type: 'unreadable' };
  }
  return { value: null, type: 'unreadable' };
}

export function extractionFieldRows(
  response: IntelligentSearchResponse | null | undefined,
): ExtractedFieldRow[] | null {
  if (capabilityPresentationMode(response) !== 'structured_extract') return null;
  const data = response?.extractedData;
  if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
  const rows: ExtractedFieldRow[] = [];
  for (const [name, value] of Object.entries(data).slice(0, MAX_FIELD_ROWS)) {
    rows.push({ name, ...fieldValue(value) });
  }
  return rows.length ? rows : null;
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/**
 * Optional observation fields actually present in the provider payload.
 * Absent fields are omitted rather than shown as "not reported", because the
 * provider contract does not promise them for every request.
 */
export function weatherDetailRows(
  observation: Record<string, unknown> | null | undefined,
): WeatherDetailRow[] {
  if (!observation) return [];
  const rows: WeatherDetailRow[] = [];
  const high = numberOrNull(observation.high_f);
  const low = numberOrNull(observation.low_f);
  if (high !== null && low !== null) rows.push({ label: 'High / low', value: `${high} °F / ${low} °F` });
  else if (high !== null) rows.push({ label: 'High', value: `${high} °F` });
  else if (low !== null) rows.push({ label: 'Low', value: `${low} °F` });
  const humidity = numberOrNull(observation.humidity);
  if (humidity !== null) rows.push({ label: 'Humidity', value: `${humidity}%` });
  const precipitation = numberOrNull(observation.precipitation_probability);
  if (precipitation !== null) rows.push({ label: 'Precipitation probability', value: `${precipitation}%` });
  const wind = numberOrNull(observation.wind_speed_mph);
  if (wind !== null) rows.push({ label: 'Wind', value: `${wind} mph` });
  const code = numberOrNull(observation.weather_code);
  if (code !== null) rows.push({ label: 'Provider condition code', value: `WMO ${code}` });
  const timezone = boundedText(observation.timezone, 64);
  if (timezone) rows.push({ label: 'Provider timezone', value: timezone });
  return rows;
}

/**
 * The weather provider accepts the location as text inside the query
 * ("weather in Kingston, Jamaica"); a standalone location control must be
 * folded into the query or it would be a control that does nothing. An
 * explicit location already phrased by the user always wins.
 */
export function foldWeatherLocation(query: string, location?: string): string {
  const cleanQuery = (query || '').trim();
  const cleanLocation = (location || '').trim();
  if (!cleanLocation) return cleanQuery;
  if (/\b(?:weather|forecast|temperature)\b/i.test(cleanQuery)
      && /\b(?:in|for|at)\s+[A-Za-z][\w ,.'-]{1,80}/i.test(cleanQuery)) {
    return cleanQuery;
  }
  const escaped = cleanLocation.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  if (new RegExp(`\\b(?:in|for|at)\\s+${escaped}(?:\\s|$|[,.])`, 'i').test(cleanQuery)) {
    return cleanQuery;
  }
  return cleanQuery ? `${cleanQuery} weather in ${cleanLocation}` : `weather in ${cleanLocation}`;
}
