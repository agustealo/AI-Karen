import React from 'react';
import { SlidersHorizontal, RotateCcw, BookOpen, Save } from 'lucide-react';
import { useIntelligentSearch } from './hooks/useIntelligentSearch';
import { SearchHeader } from './components/SearchHeader';
import { SearchControlsPanel } from './components/SearchControlsPanel';
import { ResultsWorkspace } from './components/ResultsWorkspace';
import { ResearchLibrary } from './components/ResearchLibrary';
import { IntelligentSearchApi } from './services/IntelligentSearchApi';
import { buildInvestigationSaveInput, defaultInvestigationTitle } from './services/researchLibrary';

/**
 * Search-first layout. The search controls remain accessible while evidence
 * and source context own the primary reading area.
 */
export default function IntelligentSearchPage() {
  const {
    state, modeConfig, resultModeConfig, setQuery, setMode, updateOptions,
    executeSearch, cancelSearch, resetSearch, restoreInvestigation,
  } = useIntelligentSearch();
  const [showOptions, setShowOptions] = React.useState(false);
  const [showLibrary, setShowLibrary] = React.useState(false);
  const [showSave, setShowSave] = React.useState(false);
  const [saveTitle, setSaveTitle] = React.useState('');
  const [saving, setSaving] = React.useState(false);
  const [saveStatus, setSaveStatus] = React.useState<{ kind: 'saved' | 'error'; message: string } | null>(null);

  const hasEvidence = Boolean(
    state.response && (
      (state.response.sources?.length ?? 0) > 0
      || (state.response.results?.length ?? 0) > 0
      || (state.response.citations?.length ?? 0) > 0
    )
  );
  const completedQuery = state.completedSearch?.query ?? state.response?.query ?? '';
  const completedMode = state.completedSearch?.mode ?? state.response?.mode ?? state.mode;

  const beginSave = () => {
    setSaveTitle(defaultInvestigationTitle(completedQuery || state.query));
    setSaveStatus(null);
    setShowSave(true);
  };

  const submitSave = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!state.response || saving) return;
    setSaving(true);
    setSaveStatus(null);
    try {
      const saved = await IntelligentSearchApi.saveInvestigation(
        buildInvestigationSaveInput(completedQuery, completedMode, state.response, saveTitle),
      );
      setSaveStatus({
        kind: 'saved',
        message: `Saved “${saved.title}” · revision ${saved.current_revision}`,
      });
      setShowSave(false);
    } catch (saveError) {
      setSaveStatus({
        kind: 'error',
        message: saveError instanceof Error ? saveError.message : 'The investigation was not saved.',
      });
    } finally {
      setSaving(false);
    }
  };

  const openSaved = async (investigationId: string) => {
    const investigation = await IntelligentSearchApi.getInvestigation(investigationId);
    restoreInvestigation(investigation);
    setShowLibrary(false);
  };

  return (
    <div className="flex h-full min-h-0 flex-col overflow-y-auto bg-background">
      <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-5 px-4 py-5 lg:px-8 lg:py-7">
        <SearchHeader modeConfig={modeConfig} state={state} />
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted-foreground">
            Search first. Open sources when you need them, or ask Karen for an explanation with citations.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => setShowOptions(value => !value)}
              aria-expanded={showOptions} aria-controls="search-advanced-controls"
              className="inline-flex min-h-10 items-center gap-2 rounded-xl border border-border/70 px-4 py-2 text-sm font-medium text-foreground hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              <SlidersHorizontal className="h-4 w-4" aria-hidden="true" />
              {showOptions ? 'Hide search settings' : 'Search settings'}
            </button>
            <button type="button" onClick={() => setShowLibrary(value => !value)}
              aria-expanded={showLibrary} aria-controls="research-library-panel"
              className="inline-flex min-h-10 items-center gap-2 rounded-xl border border-border/70 px-4 py-2 text-sm font-medium text-foreground hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              <BookOpen className="h-4 w-4" aria-hidden="true" /> {showLibrary ? 'Hide library' : 'Library'}
            </button>
            {hasEvidence && (
              <button type="button" onClick={beginSave}
                className="inline-flex min-h-10 items-center gap-2 rounded-xl border border-primary/40 bg-primary/5 px-4 py-2 text-sm font-medium text-foreground hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
                <Save className="h-4 w-4" aria-hidden="true" /> Save to library
              </button>
            )}
            {(state.response || state.isLoading) && <button type="button" onClick={state.isLoading ? cancelSearch : resetSearch}
              className="inline-flex min-h-10 items-center gap-2 rounded-xl px-3 py-2 text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              <RotateCcw className="h-4 w-4" aria-hidden="true" /> {state.isLoading ? 'Cancel search' : 'Clear'}
            </button>}
          </div>
        </div>
        {showSave && (
          <form onSubmit={submitSave} aria-label="Save investigation" className="flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-card px-3 py-3">
            <label htmlFor="investigation-title" className="text-sm font-medium">Title</label>
            <input id="investigation-title" value={saveTitle} maxLength={200} autoFocus
              onChange={(event: React.ChangeEvent<HTMLInputElement>) => setSaveTitle(event.target.value)}
              className="min-h-10 w-full flex-1 rounded-lg border border-border/70 bg-background px-3 py-2 text-sm sm:min-w-56 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary" />
            <button type="submit" disabled={saving || !saveTitle.trim()}
              className="inline-flex min-h-10 items-center gap-2 rounded-lg border border-border/70 px-4 py-2 text-sm font-medium hover:bg-muted/60 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              {saving ? 'Saving…' : 'Save'}
            </button>
            <button type="button" onClick={() => setShowSave(false)}
              className="min-h-10 rounded-lg px-3 py-2 text-sm text-muted-foreground hover:bg-muted/60">Cancel</button>
            {state.isResultsStale && (
              <span className="w-full text-xs text-muted-foreground">
                Saves the last completed search evidence, not the edited form.
              </span>
            )}
          </form>
        )}
        {saveStatus && (
          <p role={saveStatus.kind === 'error' ? 'alert' : 'status'}
            className={saveStatus.kind === 'error' ? 'text-sm text-destructive' : 'text-sm text-emerald-600'}>
            {saveStatus.message}
          </p>
        )}
        {showLibrary && (
          <div id="research-library-panel">
            <ResearchLibrary onClose={() => setShowLibrary(false)} onOpen={openSaved} />
          </div>
        )}
        <div className="flex min-w-0 flex-col gap-4">
          <aside id="search-advanced-controls" className="min-w-0">
            <SearchControlsPanel state={state} modeConfig={modeConfig}
              onQueryChange={setQuery} onModeChange={setMode}
              onOptionsChange={updateOptions} onSubmit={executeSearch}
              showAdvanced={showOptions} />
          </aside>
          <main className="min-w-0" aria-label="Search evidence and results">
            {state.isResultsStale && state.response && (
              <div role="status" className="mb-4 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-foreground">
                <strong>Previous search evidence.</strong> These results belong to your last completed search
                {state.completedSearch?.query ? ` for “${state.completedSearch.query}”` : ""}.
                {state.isLoading ? ' A new search is in progress.' : ' Run Search to update the results.'}
              </div>
            )}
            <ResultsWorkspace state={state} modeConfig={resultModeConfig} />
          </main>
        </div>
      </div>
    </div>
  );
}
