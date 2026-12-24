import { describe, expect, it } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';
import React from 'react';

import {
  buildInvestigationFollowUp,
  dispatchInvestigationFollowUp,
  investigationSourceRefs,
} from '../src/plugin_repo/intelligent-search/services/researchFollowUp';
import { ResearchFollowUp } from '../src/plugin_repo/intelligent-search/components/ResearchFollowUp';
import type { IntelligentSearchResponse } from '../src/plugin_repo/intelligent-search/types';

afterEach(cleanup);

const response = {
  summary: '',
  mode: 'news',
  query: 'latest Jamaica news',
  sources: [
    { id: 's0', url: 'https://www.jamaicaobserver.com/latest-news', title: 'Latest News', snippet: 'UNIQUE_SNIPPET_BODY', evidence_level: 'fetched_page' },
    { id: 's1', url: 'https://jamaica-gleaner.com/latest', title: 'Gleaner', evidence_level: 'search_snippet' },
    { id: 's2', url: 'javascript:alert(1)', title: 'bad' },
  ],
} as unknown as IntelligentSearchResponse;

describe('research follow-up handoff', () => {
  it('builds bounded provenance without injecting any page text', () => {
    const content = buildInvestigationFollowUp(response, 'Which sources conflict on this?');
    expect(content).toBeTruthy();
    expect(content).toContain('Original research request: latest Jamaica news (mode news)');
    expect(content).toContain('https://www.jamaicaobserver.com/latest-news');
    expect(content).toContain('reported as a fetched page');
    expect(content).toContain('search snippet only');
    expect(content).not.toContain('UNIQUE_SNIPPET_BODY');
    expect(content).toContain('Which sources conflict on this?');
    expect(content?.toLowerCase()).toContain('no webpage text is injected');
  });

  it('refuses empty questions and bounds oversized ones', () => {
    expect(buildInvestigationFollowUp(response, '   ')).toBeNull();
    const orphan = buildInvestigationFollowUp(null, 'Standalone question?');
    expect(orphan).toContain('No source references were attached');
    const long = buildInvestigationFollowUp(response, 'x'.repeat(5000));
    expect(long?.endsWith('x'.repeat(1000))).toBe(true);
  });

  it('keeps only http(s) references, bounded to five', () => {
    const refs = investigationSourceRefs(response);
    expect(refs.map(ref => ref.url)).toEqual([
      'https://www.jamaicaobserver.com/latest-news',
      'https://jamaica-gleaner.com/latest',
    ]);
    expect(refs[0].evidenceKind).toBe('fetched_page');
    expect(refs[1].evidenceKind).toBe('search_snippet');
  });

  it('treats preventDefault as the only acceptance signal', () => {
    const accept = (event: Event) => event.preventDefault();
    window.addEventListener('karen:inject-message', accept);
    const accepted = dispatchInvestigationFollowUp('draft');
    window.removeEventListener('karen:inject-message', accept);
    expect(accepted.accepted).toBe(true);

    const refused = dispatchInvestigationFollowUp('draft');
    expect(refused.accepted).toBe(false);
    expect(refused.reason).toMatch(/not ready/i);
  });
});

describe('follow-up composer in the workspace', () => {
  it('adds a draft to chat without executing anything', () => {
    const accepted: Array<Record<string, unknown>> = [];
    const listener = (event: Event) => {
      accepted.push((event as CustomEvent).detail as Record<string, unknown>);
      event.preventDefault();
    };
    window.addEventListener('karen:inject-message', listener);
    render(<ResearchFollowUp response={response} />);
    const field = screen.getByLabelText('Follow-up question');
    fireEvent.change(field, { target: { value: 'Compare the two publishers.' } });
    fireEvent.click(screen.getByRole('button', { name: /ask in chat/i }));
    window.removeEventListener('karen:inject-message', listener);

    expect(accepted).toHaveLength(1);
    expect(accepted[0]).toMatchObject({ role: 'user', autoSubmit: false });
    expect(String(accepted[0].content)).toContain('Compare the two publishers.');
    expect(screen.getByRole('status').textContent).toMatch(/nothing has been executed yet/i);
  });

  it('reports an honest error when chat cannot accept the draft', () => {
    render(<ResearchFollowUp response={response} />);
    fireEvent.change(screen.getByLabelText('Follow-up question'), { target: { value: 'Q?' } });
    fireEvent.click(screen.getByRole('button', { name: /ask in chat/i }));
    expect(screen.getByRole('alert').textContent).toMatch(/not ready to accept a draft/i);
  });
});
