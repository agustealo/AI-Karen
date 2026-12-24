import React from 'react';
import { MessageSquarePlus } from 'lucide-react';
import { IntelligentSearchResponse } from '../types';
import { buildInvestigationFollowUp, dispatchInvestigationFollowUp } from '../services/researchFollowUp';

interface ResearchFollowUpProps {
  response: IntelligentSearchResponse;
}

/**
 * Contextual follow-up composer. It never executes anything: the question is
 * added to the canonical chat composer as a draft (autoSubmit false) and the
 * user sends it there, so continuity cannot duplicate an execution and does
 * not depend on a specific model or session.
 */
export function ResearchFollowUp({ response }: ResearchFollowUpProps) {
  const [question, setQuestion] = React.useState('');
  const [feedback, setFeedback] = React.useState<{ kind: 'ok' | 'error'; text: string } | null>(null);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const content = buildInvestigationFollowUp(response, question);
    if (!content) { setFeedback({ kind: 'error', text: 'Enter a follow-up question first.' }); return; }
    const result = dispatchInvestigationFollowUp(content);
    if (!result.accepted) {
      setFeedback({ kind: 'error', text: result.reason ?? 'Karen chat is not ready to accept a draft.' });
      return;
    }
    setQuestion('');
    setFeedback({ kind: 'ok', text: 'Follow-up added to the chat draft. Review and send it there — nothing has been executed yet.' });
  };

  return (
    <section aria-label="Research follow-up" className="mx-4 mt-4 space-y-2 rounded-2xl border border-border/60 bg-card p-5 lg:mx-6">
      <div className="flex items-center gap-2">
        <MessageSquarePlus className="h-4 w-4 text-primary" aria-hidden="true" />
        <h3 className="text-lg font-semibold">Ask a follow-up</h3>
      </div>
      <p className="text-xs text-muted-foreground">
        Opens as a draft in Karen chat with this investigation&apos;s request and source references.
        Nothing is sent until you submit it in the conversation.
      </p>
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <label htmlFor="research-follow-up" className="sr-only">Follow-up question</label>
        <textarea id="research-follow-up" rows={2} maxLength={1000} value={question}
          onChange={(event: React.ChangeEvent<HTMLTextAreaElement>) => setQuestion(event.target.value)}
          placeholder="Ask about this investigation…"
          className="min-h-11 w-full flex-1 rounded-xl border border-border/70 bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary" />
        <button type="submit" disabled={!question.trim()}
          className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-border/70 px-4 py-2 text-sm font-medium hover:bg-muted/60 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
          <MessageSquarePlus className="h-4 w-4" aria-hidden="true" /> Ask in chat
        </button>
      </form>
      {feedback && (
        <p role={feedback.kind === 'error' ? 'alert' : 'status'}
          className={feedback.kind === 'error' ? 'text-sm text-destructive' : 'text-sm text-muted-foreground'}>
          {feedback.text}
        </p>
      )}
    </section>
  );
}
