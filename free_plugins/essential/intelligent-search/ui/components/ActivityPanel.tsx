import React from 'react';
import { Activity } from 'lucide-react';
import { IntelligentSearchResponse } from '../types';
import { buildObservedActivity } from '../services/researchLenses';

interface ActivityPanelProps {
  response: IntelligentSearchResponse;
}

/**
 * Activity lens: observed runtime receipts only. Values the runtime did not
 * report are absent rather than guessed; the lens itself is unavailable when
 * no receipt exists.
 */
export function ActivityPanel({ response }: ActivityPanelProps) {
  const rows = React.useMemo(() => buildObservedActivity(response), [response]);
  if (!rows) {
    return (
      <div className="rounded-3xl border border-dashed border-border/60 bg-card/60 p-12 text-center text-muted-foreground">
        No observed execution receipt was reported for this investigation.
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <Activity className="h-4 w-4 text-primary" aria-hidden="true" />
        <h3 className="text-lg font-semibold">Observed activity</h3>
      </div>
      <p className="text-xs text-muted-foreground">
        Receipts recorded by the runtime for this investigation. Nothing is estimated.
      </p>
      <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {rows.map(row => (
          <div key={row.label} className="rounded-xl border border-border/60 bg-background/60 px-3 py-2">
            <dt className="text-xs text-muted-foreground">{row.label}</dt>
            <dd className="break-words text-sm font-medium">{row.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
