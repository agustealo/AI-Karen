import React from 'react';
import { Search } from 'lucide-react';
import { ModeConfigItem } from '../configs/modeConfig';
import { IntelligentSearchState } from '../types';

interface SearchHeaderProps {
  modeConfig: ModeConfigItem;
  state: IntelligentSearchState;
  /** Workspace draft actions, rendered at the trailing end of the header. */
  actions?: React.ReactNode;
}

/**
 * Human-first search status, without an internal card and pipeline counts.
 * An idle search reports nothing: a silent header is more honest than
 * "Ready to search", which claims a state nobody observed.
 *
 * KIS-UX-12I: the bar must stay one 56px row even when the global shell takes
 * half the viewport. The bar never wraps; the title truncates, and the
 * supplementary status text yields below `xl` because the workspace header
 * already reports the retrieved counts.
 */
export function SearchHeader({ modeConfig, state, actions }: SearchHeaderProps) {
  const sources = state.response?.sources?.length ?? 0;
  const results = state.response?.results?.length ?? 0;
  const status = state.isLoading
    ? 'Finding sources…'
    : state.error || state.response?.status === 'error'
      ? 'Search could not finish'
      : state.isResultsStale && state.response
        ? 'Showing previous results'
        : sources > 0
          ? (sources === 1 ? '1 source retrieved' : sources + ' sources retrieved')
          : results > 0 ? 'Evidence retrieved' : state.response ? 'No sources found' : null;

  return (
    <header className="flex min-h-14 flex-nowrap items-center justify-between gap-2" data-region="investigation-topbar">
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <Search className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
        <h1 className="truncate text-xl font-semibold text-foreground">Intelligent Search</h1>
        <span className="sr-only">{modeConfig.description}</span>
        {status && (
          <span role="status" className="hidden min-w-0 truncate text-xs font-medium text-muted-foreground xl:inline">{status}</span>
        )}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </header>
  );
}
