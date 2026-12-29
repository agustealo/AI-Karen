import React from 'react';
import { BookOpen, Search, Trash2, Pencil, X, Loader2 } from 'lucide-react';
import { IntelligentSearchApi } from '../services/IntelligentSearchApi';
import { SavedInvestigationSummary } from '../types';
import { formatInvestigationUpdated } from '../services/researchLibrary';

interface ResearchLibraryProps {
  onClose: () => void;
  onOpen: (investigationId: string) => Promise<void>;
}

/**
 * Durable research library. Reads only the authenticated owner's investigations
 * from the canonical API; no local index is treated as authority.
 *
 * Presentation follows the KIS-UX-12 library contract: first-class browse
 * surface, responsive 1/2/3-column card grid, visible identity metadata and
 * inline rename/delete flows. Deletion is destructive and irreversible, so the
 * first press only arms the confirmation; nothing is deleted until the owner
 * confirms it.
 */
export function ResearchLibrary({ onClose, onOpen }: ResearchLibraryProps) {
  const [items, setItems] = React.useState<SavedInvestigationSummary[]>([]);
  const [search, setSearch] = React.useState('');
  const [activeSearch, setActiveSearch] = React.useState('');
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [openingId, setOpeningId] = React.useState<string | null>(null);
  const [renamingId, setRenamingId] = React.useState<string | null>(null);
  const [renameValue, setRenameValue] = React.useState('');
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const [confirmingDelete, setConfirmingDelete] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);

  const load = React.useCallback(async (term: string) => {
    setLoading(true);
    setError(null);
    setActiveSearch(term);
    try {
      setItems(await IntelligentSearchApi.listInvestigations(term));
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'The research library could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => { void load(''); }, [load]);

  const submitSearch = (event: React.FormEvent) => {
    event.preventDefault();
    void load(search.trim());
  };

  const clearSearch = () => {
    setSearch('');
    void load('');
  };

  const openInvestigation = async (id: string) => {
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

  const startRename = (investigation: SavedInvestigationSummary) => {
    setRenamingId(investigation.id);
    setRenameValue(investigation.title);
    setConfirmingDelete(null);
    setActionError(null);
  };

  const commitRename = async (investigation: SavedInvestigationSummary) => {
    const title = renameValue.trim();
    if (!title) { setActionError('A title is required.'); return; }
    setBusyId(investigation.id);
    setActionError(null);
    try {
      const updated = await IntelligentSearchApi.renameInvestigation(
        investigation.id, title, investigation.updated_at,
      );
      setItems((prev: SavedInvestigationSummary[]) => prev.map((item: SavedInvestigationSummary) =>
        item.id === investigation.id ? { ...item, ...updated } : item));
      setRenamingId(null);
    } catch (renameError) {
      setActionError(renameError instanceof Error ? renameError.message : 'The investigation was not renamed.');
    } finally {
      setBusyId(null);
    }
  };

  const removeInvestigation = async (id: string) => {
    setBusyId(id);
    setConfirmingDelete(null);
    setActionError(null);
    try {
      const deleted = await IntelligentSearchApi.deleteInvestigation(id);
      if (!deleted) throw new Error('The investigation was not deleted.');
      setItems((prev: SavedInvestigationSummary[]) => prev.filter((item: SavedInvestigationSummary) => item.id !== id));
    } catch (deleteError) {
      setActionError(deleteError instanceof Error ? deleteError.message : 'The investigation was not deleted.');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section aria-labelledby="library-heading" aria-busy={loading} className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3 border-b border-border/60 pb-4">
        <div className="space-y-1">
          <h2 id="library-heading" className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <BookOpen className="h-5 w-5 text-primary" aria-hidden="true" /> Research library
          </h2>
          <p className="text-sm text-muted-foreground">
            {loading ? 'Loading saved investigations…'
              : error ? 'The library could not be loaded.'
                : activeSearch
                  ? `${items.length} ${items.length === 1 ? 'investigation matches' : 'investigations match'} “${activeSearch}”`
                  : `${items.length} saved ${items.length === 1 ? 'investigation' : 'investigations'}`}
          </p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close research library"
          className="inline-flex min-h-11 sm:min-h-9 items-center gap-1 rounded-lg px-2 py-1 text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
          <X className="h-4 w-4" aria-hidden="true" /> Close
        </button>
      </div>

      <form onSubmit={submitSearch} className="flex flex-wrap gap-2" role="search">
        <label htmlFor="library-search" className="sr-only">Search saved investigations</label>
        <input id="library-search" value={search} onChange={(event: React.ChangeEvent<HTMLInputElement>) => setSearch(event.target.value)}
          placeholder="Search saved investigations"
          className="min-h-11 sm:min-h-10 min-w-0 flex-1 rounded-xl border border-border/70 bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" />
        {search && (
          <button type="button" onClick={clearSearch}
            className="inline-flex min-h-11 sm:min-h-10 items-center rounded-xl px-3 py-2 text-sm text-muted-foreground hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
            Clear
          </button>
        )}
        <button type="submit" className="inline-flex min-h-11 sm:min-h-10 items-center gap-2 rounded-xl border border-border/70 px-4 py-2 text-sm font-medium hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
          <Search className="h-4 w-4" aria-hidden="true" /> Search
        </button>
      </form>

      {actionError && <p role="alert" className="text-sm text-destructive">{actionError}</p>}

      {loading ? (
        <p role="status" className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> Loading library…
        </p>
      ) : error ? (
        <div role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 px-4 py-3 text-sm">
          <p>{error}</p>
          <button type="button" onClick={() => void load(activeSearch)} className="mt-2 rounded-lg border border-border/70 px-3 py-1 text-sm">
            Retry
          </button>
        </div>
      ) : items.length === 0 ? (
        <div role="status" className="rounded-xl border border-dashed border-border/70 px-6 py-10 text-center">
          <p className="text-sm font-medium">
            {activeSearch ? 'No saved investigations match that search.' : 'No saved investigations yet.'}
          </p>
          <p className="mt-1 text-sm text-muted-foreground">
            {activeSearch
              ? 'Try a different term, or clear the search to see everything you have saved.'
              : 'Save a completed search to build your library. Saved investigations stay attached to your account and can be reopened at any time.'}
          </p>
        </div>
      ) : (
        <ul className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {items.map((investigation: SavedInvestigationSummary) => (
            <li key={investigation.id} className="flex min-w-0 flex-col justify-between gap-3 rounded-xl border border-border/60 bg-background/60 p-4">
              <div className="min-w-0 space-y-1.5">
                <p className="truncate text-sm font-semibold">{investigation.title}</p>
                <p className="truncate text-xs text-muted-foreground" title={investigation.query}>{investigation.query}</p>
                <p className="text-xs text-muted-foreground">
                  {investigation.mode} · revision {investigation.current_revision}
                  {formatInvestigationUpdated(investigation.updated_at)
                    ? <span data-visual-mask> · {formatInvestigationUpdated(investigation.updated_at)}</span>
                    : ''}
                </p>
              </div>

              {renamingId === investigation.id ? (
                <div className="space-y-2">
                  <label className="sr-only" htmlFor={`rename-${investigation.id}`}>Investigation title</label>
                  <input id={`rename-${investigation.id}`} value={renameValue} autoFocus onChange={(event: React.ChangeEvent<HTMLInputElement>) => setRenameValue(event.target.value)}
                    aria-label="Investigation title" maxLength={200}
                    className="min-h-11 sm:min-h-9 w-full rounded-lg border border-border/70 bg-background px-2 py-1 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" />
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" disabled={busyId === investigation.id} onClick={() => void commitRename(investigation)}
                      className="min-h-11 sm:min-h-9 rounded-lg border border-border/70 px-3 py-1 text-sm font-medium disabled:opacity-50">Save</button>
                    <button type="button" onClick={() => setRenamingId(null)}
                      className="min-h-11 sm:min-h-9 rounded-lg px-3 py-1 text-sm text-muted-foreground">Cancel</button>
                  </div>
                </div>
              ) : confirmingDelete === investigation.id ? (
                <div className="space-y-2 rounded-lg border border-destructive/30 bg-destructive/5 p-2">
                  <p className="text-sm text-destructive">Delete this investigation permanently?</p>
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" disabled={busyId === investigation.id}
                      onClick={() => void removeInvestigation(investigation.id)}
                      className="min-h-11 sm:min-h-9 rounded-lg bg-destructive px-3 py-1 text-sm font-medium text-destructive-foreground hover:bg-destructive/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
                      {busyId === investigation.id ? 'Deleting…' : 'Confirm delete'}
                    </button>
                    <button type="button" onClick={() => setConfirmingDelete(null)}
                      className="min-h-11 sm:min-h-9 rounded-lg px-3 py-1 text-sm text-muted-foreground">Cancel</button>
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <button type="button" disabled={openingId === investigation.id}
                    onClick={() => void openInvestigation(investigation.id)}
                    className="inline-flex min-h-11 sm:min-h-9 items-center gap-1.5 rounded-lg border border-border/70 px-3 py-1 text-sm font-medium hover:bg-muted/60 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
                    <BookOpen className="h-3.5 w-3.5" aria-hidden="true" /> {openingId === investigation.id ? 'Opening…' : 'Open'}
                  </button>
                  <button type="button" aria-label={`Rename ${investigation.title}`} onClick={() => startRename(investigation)}
                    className="inline-flex min-h-11 sm:min-h-9 min-w-11 sm:min-w-9 items-center rounded-lg px-2 py-1 text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
                    <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                  <button type="button" aria-label={`Delete ${investigation.title}`} disabled={busyId === investigation.id}
                    onClick={() => { setConfirmingDelete(investigation.id); setActionError(null); }}
                    className="inline-flex min-h-11 sm:min-h-9 min-w-11 sm:min-w-9 items-center rounded-lg px-2 py-1 text-sm text-muted-foreground hover:bg-destructive/10 hover:text-destructive focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:opacity-50">
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
