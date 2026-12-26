import React from 'react';
import { ArrowUp, Search, SlidersHorizontal } from 'lucide-react';
import { SearchQueryInput } from './SearchQueryInput';
import { ModeSelector } from './ModeSelector';
import { ModeSpecificControls } from './ModeSpecificControls';
import { IntelligentSearchState, IntelligentSearchOptions, SearchModeId } from '../types';
import { ModeConfigItem } from '../configs/modeConfig';

interface SearchControlsPanelProps {
  state: IntelligentSearchState;
  modeConfig: ModeConfigItem;
  onQueryChange: (q: string) => void;
  onModeChange: (m: SearchModeId) => void;
  onOptionsChange: (opts: Partial<IntelligentSearchOptions>) => void;
  onSubmit: () => void;
  showAdvanced?: boolean;
  /** Owns the advanced-settings disclosure; omitted means no Options control. */
  onToggleAdvanced?: () => void;
  /** Compact contextual query bar used during an active investigation. */
  compact?: boolean;
}

/**
 * The composer. One card: capability, the question, then the mode's own
 * description beside an optional disclosure for mode-specific settings.
 */
export function SearchControlsPanel({
  state, modeConfig, onQueryChange, onModeChange, onOptionsChange,
  onSubmit, showAdvanced = false, onToggleAdvanced, compact = false,
}: SearchControlsPanelProps) {
  const disabled = state.isLoading;
  const allowEmptyQuery = ['weather', 'stock_market'].includes(state.mode);
  const submitDisabled = disabled || (!state.query.trim() && !allowEmptyQuery);

  if (compact) {
    return (
      <div className="rounded-xl border border-border/60 bg-card px-3 py-1.5 shadow-sm space-y-2.5" data-region="search-composer" data-composer-variant="compact">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <div className="min-w-[12rem] flex-1">
            <SearchQueryInput
              query={state.query}
              onQueryChange={onQueryChange}
              onSubmit={onSubmit}
              disabled={disabled}
              allowEmptyQuery={allowEmptyQuery}
              compact
            />
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <ModeSelector currentMode={state.mode} onModeChange={onModeChange} disabled={disabled} compact />
            {onToggleAdvanced && (
              <button
                type="button"
                onClick={onToggleAdvanced}
                aria-expanded={showAdvanced}
                aria-controls="search-advanced-controls"
                className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-lg px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-muted/60 hover:text-foreground sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
              >
                <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                Options
              </button>
            )}
            <button
              type="button"
              onClick={onSubmit}
              disabled={submitDisabled}
              aria-label="Search"
              className="inline-flex min-h-11 items-center gap-1.5 rounded-full bg-primary px-3.5 py-1.5 text-sm font-medium text-primary-foreground shadow-sm transition-colors hover:bg-primary/90 disabled:opacity-50 sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
            >
              Search
              <ArrowUp className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        </div>
        {showAdvanced && (
          <div id="search-advanced-controls" className="space-y-3 border-t border-border/60 pt-3" aria-label="Additional search settings">
            <h3 className="text-sm font-medium text-foreground">Advanced options</h3>
            <ModeSpecificControls modeConfig={modeConfig}
              options={state.options} onOptionsChange={onOptionsChange}
              disabled={disabled} />
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-border/60 bg-card p-4 space-y-4 shadow-sm" data-region="search-composer" data-composer-variant="discovery">
      <div className="flex items-center gap-2">
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <SearchQueryInput query={state.query} onQueryChange={onQueryChange}
            onSubmit={onSubmit} disabled={disabled} allowEmptyQuery={allowEmptyQuery} />
        </div>
        <button
          type="button"
          onClick={onSubmit}
          disabled={submitDisabled}
          aria-label="Search"
          className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground shadow-sm transition-colors hover:bg-primary/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
        >
          Search
          <ArrowUp className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 border-t border-border/60 pt-3">
        <ModeSelector currentMode={state.mode} onModeChange={onModeChange} disabled={disabled} />
        {onToggleAdvanced && (
          <button
            type="button"
            onClick={onToggleAdvanced}
            aria-expanded={showAdvanced}
            aria-controls="search-advanced-controls"
            className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-lg px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-muted/60 hover:text-foreground sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
            Options
          </button>
        )}
      </div>
      {showAdvanced && (
        <div id="search-advanced-controls" className="space-y-3 border-t border-border/60 pt-4" aria-label="Additional search settings">
          <h3 className="text-sm font-medium text-foreground">Advanced options</h3>
          <ModeSpecificControls modeConfig={modeConfig}
            options={state.options} onOptionsChange={onOptionsChange}
            disabled={disabled} />
        </div>
      )}
      <p className="min-w-0 text-xs text-muted-foreground">{modeConfig.description}</p>
    </div>
  );
}
