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
 * Deletion is destructive and irreversible, so the first press only arms the
 * confirmation; nothing is deleted until the owner confirms it.
 */
export function ResearchLibrary({ onClose, onOpen }: ResearchLibraryProps) {
  const [items, setItems] = React.useState<SavedInvestigationSummary[]>([]);
  const [search, setSearch] = React.useState('');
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
    void load(search);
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
    <section aria-label="Research library" className="rounded-2xl border border-border/60 bg-card p-4 sm:p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <h2 className="flex items-center gap-2 text-base font-semibold">
          <BookOpen className="h-4 w-4 text-primary" aria-hidden="true" /> Research library
        </h2>
        <button type="button" onClick={onClose} aria-label="Close research library"
          className="inline-flex min-h-9 items-center gap-1 rounded-lg px-2 py-1 text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
          <X className="h-4 w-4" aria-hidden="true" /> Close
        </button>
      </div>
      <form onSubmit={submitSearch} className="mb-3 flex gap-2" role="search">
        <label htmlFor="library-search" className="sr-only">Search saved investigations</label>
        <input id="library-search" value={search} onChange={(event: React.ChangeEvent<HTMLInputElement>) => setSearch(event.target.value)}
          placeholder="Search saved investigations"
          className="min-h-10 w-full rounded-xl border border-border/70 bg-background px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary" />
        <button type="submit" className="inline-flex min-h-10 items-center gap-2 rounded-xl border border-border/70 px-4 py-2 text-sm font-medium hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
          <Search className="h-4 w-4" aria-hidden="true" /> Search
        </button>
      </form>
      {actionError && <p role="alert" className="mb-2 text-sm text-destructive">{actionError}</p>}
      {loading ? (
        <p role="status" className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> Loading library…
        </p>
      ) : error ? (
        <div role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm">
          <p>{error}</p>
          <button type="button" onClick={() => void load(search)} className="mt-2 rounded-lg border border-border/70 px-3 py-1 text-sm">
            Retry
          </button>
        </div>
      ) : items.length === 0 ? (
        <p className="py-4 text-sm text-muted-foreground">
          {search.trim() ? 'No saved investigations match that search.' : 'No saved investigations yet. Save a completed search to build your library.'}
        </p>
      ) : (
        <ul className="space-y-2">
          {items.map((investigation: SavedInvestigationSummary) => (
            <li key={investigation.id} className="rounded-xl border border-border/60 px-3 py-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 space-y-0.5">
                  <p className="truncate text-sm font-medium">{investigation.title}</p>
                  <p className="text-xs text-muted-foreground">
                    {investigation.mode} · revision {investigation.current_revision}
                    {formatInvestigationUpdated(investigation.updated_at) ? ` · ${formatInvestigationUpdated(investigation.updated_at)}` : ''}
                  </p>
                </div>
                {renamingId === investigation.id ? (
                  <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
                    <input value={renameValue} autoFocus onChange={(event: React.ChangeEvent<HTMLInputElement>) => setRenameValue(event.target.value)}
                      aria-label="Investigation title" maxLength={200}
                      className="min-h-9 w-full rounded-lg border border-border/70 bg-background px-2 py-1 text-sm sm:w-56 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary" />
                    <button type="button" disabled={busyId === investigation.id} onClick={() => void commitRename(investigation)}
                      className="min-h-9 rounded-lg border border-border/70 px-3 py-1 text-sm font-medium disabled:opacity-50">Save</button>
                    <button type="button" onClick={() => setRenamingId(null)}
                      className="min-h-9 rounded-lg px-3 py-1 text-sm text-muted-foreground">Cancel</button>
                  </div>
                ) : confirmingDelete === investigation.id ? (
                  <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
                    <span className="text-sm text-destructive">Delete?</span>
                    <button type="button" disabled={busyId === investigation.id}
                      onClick={() => void removeInvestigation(investigation.id)}
                      className="min-h-9 rounded-lg bg-destructive px-3 py-1 text-sm font-medium text-destructive-foreground hover:bg-destructive/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
                      {busyId === investigation.id ? 'Deleting…' : 'Confirm delete'}
                    </button>
                    <button type="button" onClick={() => setConfirmingDelete(null)}
                      className="min-h-9 rounded-lg px-3 py-1 text-sm text-muted-foreground">Cancel</button>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" disabled={openingId === investigation.id}
                      onClick={() => void openInvestigation(investigation.id)}
                      className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border/70 px-3 py-1 text-sm font-medium hover:bg-muted/60 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
                      <BookOpen className="h-3.5 w-3.5" aria-hidden="true" /> {openingId === investigation.id ? 'Opening…' : 'Open'}
                    </button>
                    <button type="button" aria-label={`Rename ${investigation.title}`} onClick={() => startRename(investigation)}
                      className="inline-flex min-h-9 items-center rounded-lg px-2 py-1 text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground">
                      <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                    <button type="button" aria-label={`Delete ${investigation.title}`} disabled={busyId === investigation.id}
                      onClick={() => { setConfirmingDelete(investigation.id); setActionError(null); }}
                      className="inline-flex min-h-9 items-center rounded-lg px-2 py-1 text-sm text-muted-foreground hover:bg-destructive/10 hover:text-destructive disabled:opacity-50">
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
