import React from 'react';
import { IntelligentSearchApi } from '../services/IntelligentSearchApi';
import { SavedInvestigationSummary } from '../types';
import { formatInvestigationUpdated } from '../services/researchLibrary';

interface RecentResearchProps {
  onOpen: (investigationId: string) => Promise<void>;
  onViewAll: () => void;
  /** Bump to re-read the owner's library after a save. */
  refreshKey?: number;
}

const RECENT_LIMIT = 3;

/**
 * The three most recent saved investigations, read from the canonical store.
 * An empty library says so plainly instead of implying work that does not exist.
 */
export function RecentResearch({ onOpen, onViewAll, refreshKey }: RecentResearchProps) {
  const [items, setItems] = React.useState<SavedInvestigationSummary[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [openingId, setOpeningId] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const investigations = await IntelligentSearchApi.listInvestigations('');
      setItems(investigations.slice(0, RECENT_LIMIT));
    } catch (loadError) {
      setItems([]);
      setError(loadError instanceof Error ? loadError.message : 'Recent research could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => { void load(); }, [load, refreshKey]);

  const open = async (id: string) => {
    setOpeningId(id);
    setActionError(null);
    try {
      await onOpen(id);
    } catch (openError) {
      setActionError(openError instanceof Error ? openError.message : 'The investigation could not be restored.');
    } finally {
      setOpeningId(null);
    }
  };

  return (
    <section aria-label="Recent research" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-xl font-semibold text-foreground">Recent research</h2>
        {items.length > 0 && !loading && !error && (
          <button
            type="button"
            onClick={onViewAll}
            className="min-h-11 rounded-lg px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-muted/60 hover:text-foreground sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            View all
          </button>
        )}
      </div>
      {actionError && <p role="alert" className="text-sm text-destructive">{actionError}</p>}
      {loading ? (
        <p role="status" className="text-sm text-muted-foreground">Loading recent research…</p>
      ) : error ? (
        <div role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm">
          <p>{error}</p>
          <button
            type="button"
            onClick={() => void load()}
            className="mt-2 rounded-lg border border-border/70 px-3 py-1 text-sm hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            Retry
          </button>
        </div>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Your saved research will appear here after you save a completed investigation.
        </p>
      ) : (
        <ul className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {items.map((investigation: SavedInvestigationSummary) => {
            const updated = formatInvestigationUpdated(investigation.updated_at);
            return (
              <li key={investigation.id}>
                <button
                  type="button"
                  onClick={() => void open(investigation.id)}
                  disabled={openingId === investigation.id}
                  className="h-full w-full rounded-xl border border-border/60 bg-card p-4 text-left transition-colors hover:border-primary/40 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                >
                  <p className="truncate text-sm font-semibold text-foreground">{investigation.title}</p>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {investigation.mode} · revision {investigation.current_revision}
                    {updated ? <> · <span data-visual-mask>{updated}</span></> : ''}
                  </p>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
