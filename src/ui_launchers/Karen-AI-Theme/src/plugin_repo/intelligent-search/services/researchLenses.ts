import { IntelligentSearchResponse } from '../types';
import { extractionFieldRows } from './capabilityPresentation';

/**
 * Advanced research lenses and structured export.
 *
 * Everything here is derived from fields the backend contract actually
 * returns. Lenses stay unavailable when their evidence is absent (no invented
 * events, receipts or rows), and exports are allowlisted, bounded serializations
 * of data the authorized client already holds.
 */

export interface TimelineEvent {
  date: string;
  title: string;
  url: string;
  evidenceKind: 'fetched_page' | 'search_snippet';
  sourceId: string;
}

export interface ActivityRow {
  label: string;
  value: string;
}

const MAX_TIMELINE_EVENTS = 50;
const MAX_CSV_ROWS = 200;
const MAX_CELL = 1000;

function httpUrl(value: unknown): string {
  if (typeof value !== 'string') return '';
  const clean = value.trim();
  return clean.startsWith('https://') || clean.startsWith('http://') ? clean : '';
}

/**
 * A date is timeline-qualified only when it is a real, bounded calendar date.
 * Publication strings the backend could not normalize are not events.
 */
export function isTimelineDate(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const clean = value.trim();
  if (!/^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?)?)?$/.test(clean)) return false;
  const parsed = new Date(clean.length <= 10 ? `${clean}T00:00:00Z` : clean);
  if (Number.isNaN(parsed.getTime())) return false;
  const year = parsed.getUTCFullYear();
  return year >= 1970 && year <= 2100;
}

export function buildEvidenceTimeline(
  response: IntelligentSearchResponse | null | undefined,
): TimelineEvent[] {
  const sources = Array.isArray(response?.sources) ? response.sources : [];
  const seen = new Set<string>();
  const events: TimelineEvent[] = [];
  for (const source of sources) {
    const date = typeof source?.publishedDate === 'string' ? source.publishedDate.trim() : '';
    const url = httpUrl(source?.url);
    if (!url || !isTimelineDate(date)) continue;
    const key = `${date}::${url}`;
    if (seen.has(key)) continue;
    seen.add(key);
    events.push({
      date,
      url,
      title: String(source.title || url).slice(0, 300),
      evidenceKind: source.evidence_level === 'fetched_page' ? 'fetched_page' : 'search_snippet',
      sourceId: typeof source.id === 'string' && source.id ? source.id : url,
    });
  }
  events.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  return events.slice(0, MAX_TIMELINE_EVENTS);
}

export function hasEvidenceTimeline(response: IntelligentSearchResponse | null | undefined): boolean {
  return buildEvidenceTimeline(response).length > 0;
}

function csvCell(value: string): string {
  const clean = value.replace(/\r?\n/g, ' ').slice(0, MAX_CELL);
  // Spreadsheet formula-injection guard (OWASP): neutralize leading =, +, @
  // and control characters, and leading '-' that is not a legitimate number.
  // Typed numeric values (e.g. -5, 3.14) stay untouched.
  const numeric = /^-?\d+(?:\.\d+)?$/.test(clean);
  const dangerous = /^[=+@\t\v\f\r]/.test(clean) || (clean.startsWith('-') && !numeric);
  const neutralized = dangerous ? `'${clean}` : clean;
  return /[",']/.test(neutralized) ? `"${neutralized.replace(/"/g, '""')}"` : neutralized;
}

export function buildSourcesCsv(response: IntelligentSearchResponse | null | undefined): string | null {
  const sources = Array.isArray(response?.sources) ? response.sources : [];
  const rows = sources.slice(0, MAX_CSV_ROWS).flatMap(source => {
    const url = httpUrl(source?.url);
    if (!url) return [];
    return [[
      String(source.title || url).slice(0, 300),
      url,
      String(source.domain ?? '').slice(0, 255),
      source.evidence_level === 'fetched_page' ? 'fetched_page'
        : source.evidence_level === 'search_snippet' ? 'search_snippet' : '',
      typeof source.publishedDate === 'string' ? source.publishedDate.slice(0, 64) : '',
      typeof source.id === 'string' ? source.id.slice(0, 128) : '',
    ]];
  });
  if (!rows.length) return null;
  const header = ['title', 'url', 'domain', 'evidence_level', 'published_date', 'source_id'];
  return [header, ...rows].map(row => row.map(cell => csvCell(cell)).join(',')).join('\n') + '\n';
}

export function buildExtractionCsv(response: IntelligentSearchResponse | null | undefined): string | null {
  const fields = extractionFieldRows(response);
  if (!fields) return null;
  const header = ['field', 'value', 'type'];
  const rows = fields.map(field => [field.name, field.value ?? '', field.type]);
  return [header, ...rows].map(row => row.map(cell => csvCell(cell)).join(',')).join('\n') + '\n';
}

/**
 * Observed activity: only values the runtime actually reported are listed;
 * nothing is inferred, and the lens is absent when no receipt exists.
 */
export function buildObservedActivity(
  response: IntelligentSearchResponse | null | undefined,
): ActivityRow[] | null {
  if (!response) return null;
  const metadata = response.metadata && typeof response.metadata === 'object'
    ? response.metadata as Record<string, unknown> : {};
  const diagnostics = response.diagnostics && typeof response.diagnostics === 'object'
    ? response.diagnostics as unknown as Record<string, unknown> : {};
  const rows: ActivityRow[] = [];
  const text = (value: unknown, limit = 128) =>
    typeof value === 'string' && value.trim() ? value.trim().slice(0, limit) : '';

  const provider = text(response.provider) || text(metadata.actual_provider) || text(metadata.capability_data_provider);
  if (provider) rows.push({ label: 'Provider', value: provider });
  const model = text(response.runtimeAnswer?.model) || text(metadata.actual_model);
  if (model) rows.push({ label: 'Model', value: model });
  const searchProviders = Array.isArray(metadata.search_providers)
    ? metadata.search_providers.filter((item): item is string => typeof item === 'string' && Boolean(item.trim())).slice(0, 8)
    : [];
  if (searchProviders.length) rows.push({ label: 'Retrieval providers', value: searchProviders.join(', ') });

  const count = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value : null;
  const parts = [
    count(diagnostics.urlsFound) !== null ? `${count(diagnostics.urlsFound)} URLs identified` : '',
    count(diagnostics.pagesCrawled) !== null ? `${count(diagnostics.pagesCrawled)} pages processed` : '',
    count(diagnostics.chunksProduced) !== null ? `${count(diagnostics.chunksProduced)} retrieval units produced` : '',
  ].filter(Boolean);
  if (parts.length) rows.push({ label: 'Retrieval receipt', value: parts.join(' · ') });

  const latency = count(diagnostics.latencyMs) ?? count(metadata.execution_time_ms);
  if (latency !== null) rows.push({ label: 'Observed latency', value: `${latency} ms` });
  const sourceCount = Array.isArray(response.sources) ? response.sources.length : 0;
  if (sourceCount) rows.push({ label: 'Sources retrieved', value: String(sourceCount) });
  const degraded = response.status === 'degraded' || metadata.degraded === true || metadata.degraded_mode === true;
  if (degraded || metadata.degraded === false || metadata.degraded_mode === false) {
    rows.push({ label: 'Degraded', value: degraded ? 'Yes' : 'No' });
  }
  const responseSource = text(metadata.response_source);
  if (responseSource) rows.push({ label: 'Answer source', value: responseSource });
  const correlation = text(metadata.correlation_id, 64);
  if (correlation) rows.push({ label: 'Correlation', value: correlation });

  return rows.length ? rows : null;
}

/** Bounded CSV download filename; caller supplies the artifact kind. */
export function exportFileName(kind: 'sources' | 'fields', mode: string | undefined): string {
  const suffix = typeof mode === 'string' && /^[a-z_]{1,24}$/.test(mode) ? `-${mode}` : '';
  return `karen-${kind}${suffix}.csv`;
}
