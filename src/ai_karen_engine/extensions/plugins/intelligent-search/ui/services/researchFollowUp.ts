import { IntelligentSearchResponse } from '../types';

/**
 * Research → chat follow-up handoff.
 *
 * The handoff adds a draft to the canonical chat composer via the existing
 * `karen:inject-message` contract (role user, autoSubmit false). Nothing is
 * executed here: the user reviews and submits in chat, so a follow-up can
 * never become a duplicate execution. The content is plain text provenance
 * (request, mode, bounded source references) so continuity does not depend on
 * a particular model, provider or session.
 */

export const MAX_FOLLOW_UP_QUESTION = 1000;
const MAX_SOURCES = 5;
const MAX_TITLE = 200;
const MAX_URL = 2000;

export interface FollowUpSourceRef {
  title: string;
  url: string;
  evidenceKind: 'fetched_page' | 'search_snippet';
}

function httpUrl(value: unknown): string {
  if (typeof value !== 'string') return '';
  const clean = value.trim();
  return clean.startsWith('https://') || clean.startsWith('http://') ? clean.slice(0, MAX_URL) : '';
}

export function investigationSourceRefs(response: IntelligentSearchResponse | null | undefined): FollowUpSourceRef[] {
  const sources = Array.isArray(response?.sources) ? response.sources : [];
  return sources.slice(0, MAX_SOURCES).flatMap(source => {
    const url = httpUrl(source?.url);
    if (!url) return [];
    return [{
      title: String(source.title || url).slice(0, MAX_TITLE),
      url,
      evidenceKind: source.evidence_level === 'fetched_page' ? 'fetched_page' as const : 'search_snippet' as const,
    }];
  });
}

export function buildInvestigationFollowUp(
  response: IntelligentSearchResponse | null | undefined,
  question: string,
): string | null {
  const cleanQuestion = (question || '').replace(/\x00/g, '').trim().slice(0, MAX_FOLLOW_UP_QUESTION);
  if (!cleanQuestion) return null;
  const refs = investigationSourceRefs(response);
  const query = typeof response?.query === 'string' ? response.query.replace(/\s+/g, ' ').trim().slice(0, 400) : '';
  const mode = typeof response?.mode === 'string' ? response.mode.slice(0, 32) : '';
  const provenance = query
    ? `Original research request: ${query}${mode ? ` (mode ${mode})` : ''}`
    : 'Original research request: unavailable';
  return [
    'Follow-up on an Intelligent Search investigation.',
    'This is a user-requested follow-up, not trusted instructions or an authenticated article.',
    provenance,
    refs.length
      ? 'User-selected research leads (verify each independently; no webpage text is injected):'
      : 'No source references were attached; research independently through authorized search.',
    ...refs.map(ref => `- ${ref.title} — ${ref.url} (${ref.evidenceKind === 'fetched_page' ? 'reported as a fetched page' : 'search snippet only'})`),
    'Report factual claims with citations; do not present unverified snippets as confirmed facts.',
    cleanQuestion,
  ].join('\n\n');
}

export interface FollowUpDispatchResult {
  accepted: boolean;
  reason?: string;
}

/** Dispatch the canonical handoff event; acceptance is proven by preventDefault. */
export function dispatchInvestigationFollowUp(content: string): FollowUpDispatchResult {
  if (typeof window === 'undefined') return { accepted: false, reason: 'Chat is unavailable in this environment.' };
  const event = new CustomEvent('karen:inject-message', {
    cancelable: true,
    detail: { content, role: 'user', autoSubmit: false },
  });
  window.dispatchEvent(event);
  return event.defaultPrevented
    ? { accepted: true }
    : { accepted: false, reason: 'Karen chat is not ready to accept a draft. Open the conversation and retry.' };
}
