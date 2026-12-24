import { MODE_CONFIG } from '../configs/modeConfig';
import {
  IntelligentSearchResponse,
  SavedInvestigation,
  SearchModeId,
} from '../types';

export interface InvestigationSaveInput {
  title: string;
  query: string;
  mode: string;
  response: IntelligentSearchResponse;
}

export interface RestoredInvestigation {
  mode: SearchModeId;
  query: string;
  response: IntelligentSearchResponse;
  completedSearch: { query: string; mode: SearchModeId };
}

const MAX_TITLE = 200;
const MAX_QUERY = 4000;

export function defaultInvestigationTitle(query: string): string {
  const clean = (query || '').replace(/\s+/g, ' ').trim();
  if (!clean) return 'Research investigation';
  return clean.length <= MAX_TITLE ? clean : clean.slice(0, MAX_TITLE);
}

export function editableInvestigationQuery(query: string, mode: string): string {
  const clean = (query || '').replace(/\s+/g, ' ').trim();
  if (clean) return clean.slice(0, MAX_QUERY);
  const label = MODE_CONFIG[mode as SearchModeId]?.label ?? 'Research';
  return `${label} search`;
}

export function buildInvestigationSaveInput(
  query: string,
  mode: string,
  response: IntelligentSearchResponse,
  title?: string,
): InvestigationSaveInput {
  return {
    title: (title || defaultInvestigationTitle(query)).slice(0, MAX_TITLE),
    query: editableInvestigationQuery(query, mode),
    mode,
    response,
  };
}

/**
 * Rebuild the workspace response from a saved snapshot. Identity comes from the
 * investigation record; provenance flags the restore so it is never presented
 * as a fresh execution.
 */
export function restoreInvestigationState(saved: SavedInvestigation): RestoredInvestigation {
  const snapshot = saved.evidence?.snapshot ?? {};
  const mode = Object.prototype.hasOwnProperty.call(MODE_CONFIG, saved.mode)
    ? saved.mode as SearchModeId
    : 'auto';
  const restoredMetadata = {
    ...(snapshot.metadata ?? {}),
    restored_from_library: true,
    restored_revision: saved.evidence.revision,
  };
  const response: IntelligentSearchResponse = {
    ...snapshot,
    summary: typeof snapshot.summary === 'string' ? snapshot.summary : '',
    query: saved.query,
    mode,
    status: typeof snapshot.status === 'string'
      ? snapshot.status
      : saved.evidence.degraded ? 'degraded' : 'ok',
    provider: saved.evidence.provider || snapshot.provider,
    metadata: restoredMetadata,
  };
  return {
    mode,
    query: saved.query,
    response,
    completedSearch: { query: saved.query, mode },
  };
}

export function formatInvestigationUpdated(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric',
    hour: 'numeric', minute: '2-digit',
  });
}
