import React from 'react';
import { BookOpen, RotateCcw, Save, Search } from 'lucide-react';
import { useIntelligentSearch } from './hooks/useIntelligentSearch';
import { SearchHeader } from './components/SearchHeader';
import { SearchControlsPanel } from './components/SearchControlsPanel';
import { RecentResearch } from './components/RecentResearch';
import { ResultsWorkspace } from './components/ResultsWorkspace';
import { ResearchLibrary } from './components/ResearchLibrary';
import { IntelligentSearchApi } from './services/IntelligentSearchApi';
import { buildInvestigationSaveInput, defaultInvestigationTitle } from './services/researchLibrary';

const COMPACT_ACTION =
  'inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-border/60 px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted/60 sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent';

/**
 * Two compositions of the same search surface:
 *
 * - Discovery: nothing has been searched yet, so the page is a quiet,
 *   centered stage with one composer and the owner's recent research.
 * - Workspace: evidence exists, so the header compacts, draft actions move
 *   into it, and the retrieved sources own the reading area.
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
  const [libraryRevision, setLibraryRevision] = React.useState(0);

  const isDiscovery = !state.response && !state.isLoading && !state.error;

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
      setLibraryRevision(value => value + 1);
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

  const renderControls = (compact: boolean) => (
    <SearchControlsPanel
      state={state}
      modeConfig={modeConfig}
      onQueryChange={setQuery}
      onModeChange={setMode}
      onOptionsChange={updateOptions}
      onSubmit={executeSearch}
      showAdvanced={showOptions}
      onToggleAdvanced={() => setShowOptions(value => !value)}
      compact={compact}
    />
  );

  const libraryPanel = showLibrary ? (
    <div id="research-library-panel">
      <ResearchLibrary onClose={() => setShowLibrary(false)} onOpen={openSaved} />
    </div>
  ) : null;

  if (isDiscovery) {
    return (
      <div className="kis-search-surface flex h-full min-h-0 flex-col overflow-y-auto bg-background">
        <a href="#intelligent-search-main" className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-card focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:shadow focus:ring-2 focus:ring-accent">Skip to research</a>
        <header className="flex min-h-14 flex-nowrap items-center justify-between gap-2 border-b border-border/60 px-4 sm:px-6" data-region="discovery-topbar">
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <Search className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <span className="truncate text-base font-semibold text-foreground">Intelligent Search</span>
            <span className="hidden truncate text-xs text-muted-foreground sm:inline">Personal research library</span>
          </div>
          <button
            type="button"
            onClick={() => setShowLibrary(value => !value)}
            aria-expanded={showLibrary}
            aria-controls="research-library-panel"
            className={COMPACT_ACTION}
          >
            <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
            {showLibrary ? 'Hide library' : 'Library'}
          </button>
        </header>
        <main id="intelligent-search-main" tabIndex={-1} aria-label="AI-Karen research search" className="flex-1 focus:outline-none">
        <div className="mx-auto flex w-full max-w-3xl flex-col px-4 py-8 sm:px-6 sm:py-12 lg:py-16" data-region="discovery-column">
          <div className="space-y-6">
            <div className="space-y-3 text-center">
              <h1 className="text-[32px] font-bold leading-[40px] tracking-tight text-foreground">
                What do you want to explore?
              </h1>
              <p className="text-base leading-6 text-muted-foreground">
                Ask a question, name a topic, or paste a link. Karen retrieves sources and shows you exactly what it found.
              </p>
            </div>
            {renderControls(false)}
          </div>
          <div className="mt-10">
            <RecentResearch
              onOpen={openSaved}
              onViewAll={() => setShowLibrary(true)}
              refreshKey={libraryRevision}
            />
          </div>
          {libraryPanel && <div className="mt-10">{libraryPanel}</div>}
        </div>
        </main>
      </div>
    );
  }

  return (
    <div className="kis-search-surface flex h-full min-h-0 flex-col overflow-y-auto bg-background">
      <a href="#intelligent-search-main" className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-card focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:shadow focus:ring-2 focus:ring-accent">Skip to research</a>
      <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-5 px-4 py-5 lg:px-8 lg:py-7">
        <SearchHeader
          modeConfig={modeConfig}
          state={state}
          actions={(
            <>
              <button
                type="button"
                onClick={() => setShowLibrary(value => !value)}
                aria-expanded={showLibrary}
                aria-controls="research-library-panel"
                className={COMPACT_ACTION}
              >
                <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
                {showLibrary ? 'Hide library' : 'Library'}
              </button>
              {hasEvidence && (
                <button
                  type="button"
                  onClick={beginSave}
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-primary/40 bg-primary/5 px-2.5 py-1 text-xs font-medium text-foreground hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                >
                  <Save className="h-3.5 w-3.5" aria-hidden="true" />
                  Save to library
                </button>
              )}
              {(state.response || state.isLoading) && (
                <button
                  type="button"
                  onClick={state.isLoading ? cancelSearch : resetSearch}
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                  {state.isLoading ? 'Cancel search' : 'Clear'}
                </button>
              )}
            </>
          )}
        />
        {showSave && (
          <form onSubmit={submitSave} aria-label="Save investigation" className="flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-card px-3 py-3">
            <label htmlFor="investigation-title" className="text-sm font-medium">Title</label>
            <input id="investigation-title" value={saveTitle} maxLength={200} autoFocus
              onChange={(event: React.ChangeEvent<HTMLInputElement>) => setSaveTitle(event.target.value)}
              className="min-h-10 w-full flex-1 rounded-lg border border-border/70 bg-background px-3 py-2 text-sm sm:min-w-56 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" />
            <button type="submit" disabled={saving || !saveTitle.trim()}
              className="inline-flex min-h-10 items-center gap-2 rounded-lg border border-border/70 px-4 py-2 text-sm font-medium hover:bg-muted/60 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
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
        {libraryPanel}
        <div className="flex min-w-0 flex-col gap-4">
          <aside className="min-w-0" aria-label="Investigation query bar">{renderControls(true)}</aside>
          <main id="intelligent-search-main" tabIndex={-1} className="min-w-0 focus:outline-none" aria-label="Search evidence and results">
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
