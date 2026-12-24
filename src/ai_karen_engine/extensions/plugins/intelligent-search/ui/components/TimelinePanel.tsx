import React from 'react';
import { CalendarClock } from 'lucide-react';
import { IntelligentSearchResponse } from '../types';
import { buildEvidenceTimeline } from '../services/researchLenses';

interface TimelinePanelProps {
  response: IntelligentSearchResponse;
  onSelectSource: (url: string) => void;
}

/**
 * Timeline lens: only sources whose provider reported a real calendar date.
 * Events are sorted chronologically and remain evidence-bound; no event is
 * inferred from an undated source.
 */
export function TimelinePanel({ response, onSelectSource }: TimelinePanelProps) {
  const events = React.useMemo(() => buildEvidenceTimeline(response), [response]);
  if (!events.length) {
    return (
      <div className="rounded-3xl border border-dashed border-border/60 bg-card/60 p-12 text-center text-muted-foreground">
        No dated evidence was reported for this investigation, so a timeline is not shown.
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <CalendarClock className="h-4 w-4 text-primary" aria-hidden="true" />
        <h3 className="text-lg font-semibold">Source publication timeline</h3>
      </div>
      <p className="text-xs text-muted-foreground">
        Dates are the provider-reported <strong>publication dates of the retrieved sources</strong>, in
        chronological order. They are not the dates the described events occurred; event-date extraction
        is not qualified, so this is a source-publication view, not a real-world chronology.
      </p>
      <ol className="space-y-2">
        {events.map(event => (
          <li key={`${event.date}-${event.url}`} className="rounded-xl border border-border/60 bg-background/60 px-3 py-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-baseline gap-3">
                <time dateTime={event.date} className="text-xs font-medium tabular-nums text-muted-foreground">{event.date}</time>
                <button type="button" onClick={() => onSelectSource(event.url)}
                  aria-label={`Show source from timeline: ${event.title}`}
                  className="text-left text-sm font-medium text-foreground underline underline-offset-2 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
                  {event.title}
                </button>
              </div>
              <span className="rounded-full border border-border/60 px-2 py-0.5 text-xs text-muted-foreground">
                {event.evidenceKind === 'fetched_page' ? 'Fetched page' : 'Search snippet'}
              </span>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
