import { useState, useCallback, useEffect, useRef } from 'react';
import { SearchModeId, IntelligentSearchOptions, IntelligentSearchState, SavedInvestigation } from '../types';
import { useSearchPayload } from './useSearchPayload';
import { IntelligentSearchApi } from '../services/IntelligentSearchApi';
import { MODE_CONFIG } from '../configs/modeConfig';
import { restoreInvestigationState } from '../services/researchLibrary';

export function useIntelligentSearch() {
  const [state, setState] = useState<IntelligentSearchState>({
    query: '',
    mode: 'auto',
    options: {},
    isLoading: false,
    error: null,
    response: null,
    completedSearch: null,
    isResultsStale: false,
  });

  const { buildPayload } = useSearchPayload();
  const requestSequence = useRef(0);
  const mounted = useRef(true);
  const activeRequest = useRef<AbortController | null>(null);

  const invalidatePending = useCallback(() => {
    requestSequence.current += 1;
    activeRequest.current?.abort();
    activeRequest.current = null;
  }, []);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      invalidatePending();
    };
  }, [invalidatePending]);

  const setQuery = useCallback((query: string) => {
    invalidatePending();
    setState((prev) => ({
      ...prev, query, isLoading: false, error: null,
      isResultsStale: Boolean(prev.response) && (prev.isResultsStale || prev.query !== query),
    }));
  }, [invalidatePending]);

  const setMode = useCallback((mode: SearchModeId) => {
    invalidatePending();
    setState((prev) => ({
      ...prev, mode, options: {}, isLoading: false, error: null,
      isResultsStale: Boolean(prev.response) && (prev.isResultsStale || prev.mode !== mode),
    }));
  }, [invalidatePending]);

  const updateOptions = useCallback((newOptions: Partial<IntelligentSearchOptions>) => {
    invalidatePending();
    // Keep the last completed evidence visible while the user adjusts settings.
    // Invalidate any in-flight execution so its result cannot overwrite this state.
    setState((prev) => ({
      ...prev, options: { ...prev.options, ...newOptions }, isLoading: false, error: null,
      isResultsStale: Boolean(prev.response),
    }));
  }, [invalidatePending]);

  const executeSearch = useCallback(async () => {
    if (!state.query.trim() && !['weather', 'stock_market'].includes(state.mode)) {
      setState((prev) => ({ ...prev, error: new Error('Query cannot be empty for this mode.') }));
      return;
    }

    // Enter and click can arrive before React publishes the disabled state.
    if (activeRequest.current) return;
    invalidatePending();
    const requestId = requestSequence.current;
    const controller = new AbortController();
    activeRequest.current = controller;
    setState((prev) => ({ ...prev, isLoading: true, error: null, isResultsStale: Boolean(prev.response) }));

    try {
      const payload = buildPayload(state.mode, state.query, state.options);
      const response = await IntelligentSearchApi.executeSearch(payload, controller.signal);
      if (mounted.current && requestId === requestSequence.current) {
        setState((prev) => ({
          ...prev, isLoading: false, response,
          completedSearch: { query: state.query, mode: state.mode },
          isResultsStale: false,
        }));
      }
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      if (mounted.current && requestId === requestSequence.current) {
        setState((prev) => ({
          ...prev,
          isLoading: false,
          isResultsStale: Boolean(prev.response),
          error: error instanceof Error ? error : new Error(String(error))
        }));
      }
    } finally {
      if (activeRequest.current === controller) activeRequest.current = null;
    }
  }, [state.query, state.mode, state.options, buildPayload, invalidatePending]);

  const cancelSearch = useCallback(() => {
    invalidatePending();
    setState((prev) => ({ ...prev, isLoading: false, error: null,
      isResultsStale: Boolean(prev.response),
    }));
  }, [invalidatePending]);

  const resetSearch = useCallback(() => {
    invalidatePending();
    setState((prev) => ({
      ...prev, query: '', isLoading: false, error: null, response: null,
      completedSearch: null, isResultsStale: false,
    }));
  }, [invalidatePending]);

  const restoreInvestigation = useCallback((saved: SavedInvestigation) => {
    invalidatePending();
    const restored = restoreInvestigationState(saved);
    setState((prev: IntelligentSearchState) => ({
      ...prev,
      mode: restored.mode,
      query: restored.query,
      options: {},
      isLoading: false,
      error: null,
      response: restored.response,
      completedSearch: restored.completedSearch,
      isResultsStale: false,
    }));
  }, [invalidatePending]);

  const observedMode = state.response?.mode;
  const resultMode = typeof observedMode === 'string' &&
    Object.prototype.hasOwnProperty.call(MODE_CONFIG, observedMode)
    ? observedMode as SearchModeId
    : state.completedSearch?.mode ?? state.mode;

  return {
    state,
    modeConfig: MODE_CONFIG[state.mode],
    // The evidence workspace always reflects the completed request, never
    // mutable draft mode controls. Retained tabs must not disappear on edits.
    resultModeConfig: MODE_CONFIG[resultMode],
    setQuery,
    setMode,
    updateOptions,
    executeSearch,
    cancelSearch,
    resetSearch,
    restoreInvestigation,
  };
}
