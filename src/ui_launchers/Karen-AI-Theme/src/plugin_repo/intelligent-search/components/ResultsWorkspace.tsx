import React, { useState } from 'react';
import { ArrowUpRight, Database, Radar, Sparkles, X } from 'lucide-react';
import { IntelligentSearchState } from '../types';
import { ModeConfigItem } from '../configs/modeConfig';
import { LoadingState, EmptyState, ErrorState } from './UIStates';
import { EvidenceGraphPanel } from './EvidenceGraphPanel';
import { ResultsPanel, SourcesPanel, ExtractedDataPanel, InsightsPanel, DiagnosticsPanel } from './Panels';
import { CapabilityPresentation, WeatherObservationDetails } from './CapabilityPresentation';
import { ResearchFollowUp } from './ResearchFollowUp';
import { TimelinePanel } from './TimelinePanel';
import { ActivityPanel } from './ActivityPanel';
import { hasEvidenceTimeline, buildObservedActivity } from '../services/researchLenses';
import { useContainerWidth } from '../hooks/useContainerWidth';
import { useDialogFocusTrap } from '../hooks/useDialogFocusTrap';
import { INVESTIGATION_LAYOUT, clampInspectorWidth, deriveInvestigationLayout } from '../services/investigationLayout';

interface ResultsWorkspaceProps {
  state: IntelligentSearchState;
  modeConfig: ModeConfigItem;
}

export function ResultsWorkspace({ state, modeConfig }: ResultsWorkspaceProps) {
  const [activeTab, setActiveTab] = useState<string>(modeConfig.resultTabs[0] || 'results');
  const [detailsWidth, setDetailsWidth] = useState(288);
  const [showDetails, setShowDetails] = useState(true);
  const [selectedSourceUrl, setSelectedSourceUrl] = useState<string | null>(null);
  const [containerRef, containerWidth] = useContainerWidth<HTMLDivElement>();
  // KIS-UX-12H: the arrangement is a function of the measured container and the
  // inspector width the user has actually chosen — never a fixed pixel cutoff.
  const { showRail, showInspector } = deriveInvestigationLayout(containerWidth, detailsWidth);
  const inspectorRef = React.useRef<HTMLElement | null>(null);
  const triggerRef = React.useRef<HTMLElement | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const inspectorIsModal = Boolean(selectedSourceUrl) && !showInspector;
  useDialogFocusTrap(inspectorRef, inspectorIsModal);

  const response = state.response;
  const selectSource = React.useCallback((url: string | null) => {
    if (url) {
      triggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      // KIS-UX-12H: open the inspector without changing the research lens.
      // Inspecting a citation must not discard the section the user was
      // reading; the working tab and its scroll position stay as they were.
      setShowDetails(true);
    }
    setSelectedSourceUrl(url);
  }, []);
  React.useEffect(() => {
    setSelectedSourceUrl(null);
  }, [response?.query, response?.mode]);
  React.useEffect(() => {
    if (!selectedSourceUrl) return;
    const selected = (response?.sources ?? []).find(source => source.url === selectedSourceUrl);
    setAnnouncement(`Evidence inspector opened for ${selected?.title || 'the selected source'}`);
    inspectorRef.current?.focus();
  }, [selectedSourceUrl, response]);
  const closeInspector = React.useCallback(() => {
    setSelectedSourceUrl(null);
    setShowDetails(false);
    if (triggerRef.current && document.contains(triggerRef.current)) triggerRef.current.focus();
  }, []);
  const handleInspectorKeyDown = React.useCallback((event: React.KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      closeInspector();
    }
  }, [closeInspector]);
  const validTabs = React.useMemo(
    () => {
      const base = response?.evidenceGraph && !modeConfig.resultTabs.includes('graph')
        ? [modeConfig.resultTabs[0], 'graph', ...modeConfig.resultTabs.slice(1)]
        : modeConfig.resultTabs;
      let tabs = [...base];
      if (hasEvidenceTimeline(response) && !tabs.includes('timeline')) {
        tabs = [tabs[0], 'timeline', ...tabs.slice(1)];
      }
      if (buildObservedActivity(response) && !tabs.includes('activity')) {
        tabs = [...tabs, 'activity'];
      }
      return tabs;
    },
    [modeConfig.resultTabs, response],
  );
  const defaultTab = response?.mode === 'structured_extract' && response.extractedData &&
    Object.keys(response.extractedData).length > 0 ? 'extractedData' : 'results';
  const currentTab = validTabs.includes(activeTab) ? activeTab : defaultTab;
  const sources = response?.sources ?? [];
  const selectedSourceItem = selectedSourceUrl
    ? sources.find(source => source.url === selectedSourceUrl)
    : undefined;
  const sourceCount = response?.sources?.length ?? 0;
  const resultCount = response?.results?.length ?? 0;
  const distinctHosts = new Set(sources.map((source) => {
    try { return new URL(source.url).hostname.replace(/^www\./, '').toLowerCase(); }
    catch { return ''; }
  }).filter(Boolean)).size;
  const actualMode = String(response?.mode || 'unknown');
  const searchProviders = Array.isArray(response?.metadata?.search_providers)
    ? response.metadata.search_providers.filter((value): value is string => typeof value === 'string')
    : [];
  const correlationId = typeof response?.metadata?.correlation_id === 'string'
    ? response.metadata.correlation_id : null;
  const providerLabel = String(
    response?.provider || response?.metadata?.provider || 'Unknown',
  );
  const featuredItem = selectedSourceItem ?? response?.results?.[0] ?? response?.sources?.[0];
  const featuredPreview =
    featuredItem?.content ||
    featuredItem?.snippet ||
    'No retrieved preview available.';
  const featuredHref = featuredItem?.url || '';
  const hasEvidence = sourceCount > 0 || resultCount > 0;
  const weatherData = response?.mode === 'weather' && response.extractedData &&
    typeof response.extractedData === 'object' ? response.extractedData : null;
  const measuredTemperature = weatherData?.temperature_f;
  const hasWeatherObservation = typeof measuredTemperature === 'number' &&
    Number.isFinite(measuredTemperature) &&
    typeof weatherData?.observed_at === 'string' &&
    typeof weatherData?.location === 'string' &&
    (response?.sources?.length ?? 0) > 0;
  const failedExecution = response?.metadata?.degraded === true && response?.status === 'error';
  const searchFailure = response?.status === 'error' || response?.can_execute === false && response?.reason;
  const failureMessage = typeof response?.reason === 'string' ? response.reason : 'The requested live information is unavailable. Please retry or refine your search.';

  // Handle states where we don't show the tabs
  if (!response) {
    if (state.isLoading) return <LoadingState state={state} />;
    if (state.error) return <ErrorState error={state.error} />;
    return <EmptyState />;
  }
  if (state.error && !hasEvidence) return <ErrorState error={state.error} />;
  if (state.isLoading && !hasEvidence) return <LoadingState state={state} />;
  if (response.status === 'needs_query') return (
    <section role="status" className="rounded-2xl border border-border/60 bg-card p-8 space-y-3">
      <h2 className="text-lg font-semibold">What should I search for?</h2>
      <p className="text-sm text-muted-foreground">Enter a topic or complete the selected mode&apos;s search settings, then try again. No search has been executed.</p>
    </section>
  );
  if (response.status === 'needs_location') return (
    <section role="status" aria-label="Weather location required"
      className="rounded-2xl border border-border/60 bg-card p-8 space-y-3">
      <h2 className="text-lg font-semibold">Which location should I check?</h2>
      <p className="text-sm text-muted-foreground">
        Enter a city and state or country in the search field, such as
        {' "weather in Detroit, MI"'}, then search again.
        No weather observation has been retrieved yet.
      </p>
    </section>
  );
  if (searchFailure || failedExecution) return <div role="alert" className="rounded-2xl border border-border/60 bg-card p-8 space-y-3"><h2 className="text-lg font-semibold">Search could not be completed</h2><p className="text-muted-foreground">{failureMessage}</p></div>;
  if (!hasEvidence) return <div role="status" className="rounded-2xl border border-border/60 bg-card p-8 space-y-3"><h2 className="text-lg font-semibold">No sources found</h2><p className="text-muted-foreground">The search did not return usable evidence. No search evidence retrieved. No result or citation has been verified. Search failed: no evidence. Try a broader query or a different search mode.</p></div>;

  const tabLabel = (tabId: string) => tabId.replace(/([A-Z])/g, ' $1').replace(/^./, (str) => str.toUpperCase());

  const renderTabContent = () => {
    switch (currentTab) {
      case 'results':
        return <ResultsPanel response={response} selectedSourceUrl={selectedSourceUrl} onSelectSource={selectSource} />;
      case 'sources':
        return <SourcesPanel response={response} selectedSourceUrl={selectedSourceUrl} onSelectSource={selectSource} />;
      case 'graph':
        return <EvidenceGraphPanel graph={response.evidenceGraph} />;
      case 'timeline':
        return <TimelinePanel response={response} onSelectSource={selectSource} />;
      case 'activity':
        return <ActivityPanel response={response} />;
      case 'extractedData':
        return <ExtractedDataPanel response={response} />;
      case 'insights':
        return <InsightsPanel response={response} />;
      case 'diagnostics':
        return <DiagnosticsPanel response={response} />;
      default:
        return <div className="text-muted-foreground p-8">Unknown tab: {currentTab}</div>;
    }
  };

  const tabs = (
    <nav aria-label="Investigation sections" className={showRail ? 'flex flex-col gap-1' : 'flex flex-wrap gap-1 border-b border-border/60 pb-3'}>
      {validTabs.map((tabId) => {
        const isActive = currentTab === tabId;
        return (
          <button
            key={tabId}
            onClick={() => setActiveTab(tabId)}
            type="button"
            aria-current={isActive ? 'page' : undefined}
            aria-label={`Show ${tabLabel(tabId)} search information`}
            className={`min-h-11 rounded-lg px-3 py-2 text-left text-sm font-medium transition-colors sm:min-h-10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
              isActive
                ? 'bg-accent/10 text-primary'
                : 'text-muted-foreground hover:bg-muted/70 hover:text-foreground'
            }`}
          >
            {tabLabel(tabId)}
          </button>
        );
      })}
    </nav>
  );

  const selectedMeta = selectedSourceItem
    ? (selectedSourceItem as unknown as {
        title?: string; url?: string; domain?: string; evidence_level?: string;
        publishedDate?: string; content?: string; snippet?: string;
      })
    : null;

  const inspectorBody = selectedMeta ? (
    <div className="space-y-3 rounded-xl border border-border/60 bg-background/60 p-4">
      <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Selected source</p>
      <h3 className="text-sm font-semibold leading-5 text-foreground">{selectedMeta.title || 'Untitled source'}</h3>
      <dl className="space-y-1 text-xs text-muted-foreground">
        {selectedMeta.domain && <div><dt className="inline">Domain: </dt><dd className="inline break-all">{selectedMeta.domain}</dd></div>}
        {selectedMeta.evidence_level && <div><dt className="inline">Evidence: </dt><dd className="inline">{selectedMeta.evidence_level}</dd></div>}
        {selectedMeta.publishedDate && <div><dt className="inline">Published: </dt><dd className="inline">{selectedMeta.publishedDate}</dd></div>}
      </dl>
      <p className="max-h-56 overflow-auto whitespace-pre-wrap break-words text-sm leading-6 text-muted-foreground">
        {selectedMeta.content || selectedMeta.snippet || 'No retrieved preview available.'}
      </p>
      {selectedMeta.url && (
        <a href={selectedMeta.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-sm text-primary underline underline-offset-2">
          Open source <ArrowUpRight className="h-4 w-4" aria-hidden="true" />
        </a>
      )}
      <button type="button" onClick={closeInspector} className="inline-flex min-h-11 items-center text-xs text-muted-foreground underline underline-offset-2">Clear selection</button>
    </div>
  ) : (
    <div className="rounded-xl border border-border/60 bg-background/60 p-4">
      <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
        Featured preview
      </p>
      <div className="mt-3 space-y-3">
        <div className="flex items-start justify-between gap-3">
          <div className="space-y-1">
            <p className="text-xs uppercase tracking-wide text-muted-foreground">
              {featuredItem?.domain || featuredItem?.url ? 'Live source' : 'Summary'}
            </p>
            <h3 className="text-sm font-semibold leading-5 text-foreground">
              {featuredItem?.title || 'Latest crawl excerpt'}
            </h3>
          </div>
          {featuredHref && (
            <a
              href={featuredHref}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-border/60 bg-card/80 text-muted-foreground transition-colors hover:border-primary/30 hover:text-primary"
              aria-label="Open featured source"
            >
              <ArrowUpRight className="h-4 w-4" />
            </a>
          )}
        </div>

        <div className="max-h-56 overflow-auto rounded-lg border border-border/60 bg-card/80 px-3 py-2">
          <p className="whitespace-pre-wrap break-words text-sm leading-6 text-muted-foreground">
            {featuredPreview}
          </p>
        </div>
      </div>
    </div>
  );

  return (
    <div
      className="flex min-h-0 flex-1 flex-col rounded-xl border border-border/60 bg-card"
      data-investigation-layout={showRail ? 'rail-reading-inspector' : 'reading-stack'}
      data-investigation-container-width={Math.round(containerWidth)}
    >
      <p role="status" className="sr-only">{announcement}</p>
      {state.error && <div role="alert" className="mx-4 mt-3 rounded-xl border border-destructive/30 p-3 text-sm text-destructive">Latest search failed: {state.error.message}. Showing the previous completed evidence.</div>}
      {state.isLoading && <p role="status" className="mx-4 mt-3 text-sm text-muted-foreground">Finding new sources. Previous evidence remains available below.</p>}
      {(response.status === 'degraded' || response.metadata?.degraded === true || response.metadata?.degraded_mode === true) && (
        <p role="status" className="mx-4 mt-3 text-sm text-muted-foreground">Search is degraded. Review the available sources; full retrieval or answer generation was not verified.</p>
      )}

      <div ref={containerRef} className="flex min-h-0 flex-1">
        {showRail && (
          <div
            className="shrink-0 border-r border-border/60 p-3"
            style={{ width: `${INVESTIGATION_LAYOUT.railWidth}px` }}
            data-region="investigation-rail"
          >
            {tabs}
            <div className="mt-4 border-t border-border/60 pt-3">
              <details className="rounded-lg border border-border/50 bg-background/60 p-2">
                <summary className="cursor-pointer text-xs font-medium text-muted-foreground">Technical details</summary>
                <div className="mt-2 space-y-2">
                  <SignalTile label="Query" value={response.query || 'live request'} icon={<Radar className="h-3.5 w-3.5" />} />
                  <SignalTile label="Provider" value={providerLabel} icon={<Database className="h-3.5 w-3.5" />} />
                  <SignalTile label="Actual mode" value={actualMode} icon={<Radar className="h-3.5 w-3.5" />} />
                  <SignalTile label="Providers used" value={searchProviders.length ? searchProviders.join(', ') : 'Not reported'} icon={<Database className="h-3.5 w-3.5" />} />
                  <SignalTile label="Correlation ID" value={correlationId || 'Not reported'} icon={<Radar className="h-3.5 w-3.5" />} />
                  <SignalTile label="URLs" value={response.diagnostics?.urlsFound ?? sourceCount} icon={<ArrowUpRight className="h-3.5 w-3.5" />} />
                  <SignalTile label="Retrieved chunks" value={response.diagnostics?.chunksProduced ?? resultCount} icon={<Sparkles className="h-3.5 w-3.5" />} />
                </div>
              </details>
            </div>
          </div>
        )}

        <div className="min-w-0 flex-1 overflow-y-auto" data-region="investigation-reading">
          <div className="mx-auto w-full max-w-3xl px-6 py-6" data-region="reading-column">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
                <h2 className="text-base font-semibold">Search evidence</h2>
                <span className="text-xs text-muted-foreground">{sourceCount} sources · {distinctHosts} websites</span>
              </div>
              {showInspector && (
                <button type="button"
                  onClick={() => setShowDetails(value => !value)}
                  aria-expanded={showDetails}
                  aria-controls="evidence-inspector"
                  className="min-h-11 rounded-lg border border-border/60 px-3 py-2 text-xs font-medium hover:bg-muted/60 sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                >
                  {showDetails ? 'Hide details' : 'Show details'}
                </button>
              )}
            </div>
            {!showRail && tabs}
            {!response.runtimeAnswer && hasEvidence && !hasWeatherObservation && (
              <p className="mt-4 text-sm text-muted-foreground">Retrieved evidence is available. No grounded model answer was returned for this search.</p>
            )}
            {response.runtimeAnswer && (
              <section aria-label="Grounded search answer" className="mt-4 space-y-3">
                <h3 className="text-2xl font-semibold">Answer</h3>
                <p className="whitespace-pre-wrap break-words text-base leading-[26px]">{response.runtimeAnswer.text}</p>
                <p className="break-words text-xs text-muted-foreground">
                  Generated by {response.runtimeAnswer.provider} / {response.runtimeAnswer.model}
                </p>
                <p className="text-xs text-muted-foreground">Supporting sources appear below.</p>
                {Boolean(response.citations?.length) && (
                  <nav aria-label="Supporting citations" className="space-y-2">
                    <h4 className="text-sm font-medium">Supporting citations</h4>
                    <p className="text-xs text-muted-foreground">Retrieved evidence references, not individually verified answer claims.</p>
                    <ol className="list-decimal space-y-2 pl-5 text-sm">
                      {response.citations?.map(citation => (
                        <li key={citation.url} className="break-words">
                          <button
                            type="button"
                            onClick={() => selectSource(citation.url)}
                            aria-label={`Show cited source: ${citation.title}`}
                            className="inline-flex min-h-11 items-center text-left font-medium text-primary underline underline-offset-2 sm:min-h-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                          >
                            {citation.title}
                          </button>
                          <a
                            href={citation.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            aria-label="Open cited source in a new tab"
                            className="ml-2 inline-flex min-h-11 items-center text-xs text-muted-foreground underline underline-offset-2 sm:min-h-0"
                          >
                            Open
                          </a>
                        </li>
                      ))}
                    </ol>
                    <p className="text-xs text-muted-foreground">
                      Selecting a citation opens that authorized source in the evidence inspector.
                    </p>
                  </nav>
                )}
              </section>
            )}
            {hasWeatherObservation && weatherData && (
              <section aria-label="Weather observation" className="relative mt-6 rounded-xl border border-border/60 bg-background/60 p-5">
                <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Live provider observation</p>
                <h3 className="mt-2 text-xl font-semibold text-foreground">{String(weatherData.location)}</h3>
                <p className="mt-2 text-3xl font-semibold text-foreground">{String(measuredTemperature)} °F</p>
                <p className="mt-2 text-sm text-muted-foreground">Provider timestamp: {String(weatherData.observed_at)} {typeof weatherData.timezone === 'string' ? weatherData.timezone : ''}</p>
                <WeatherObservationDetails observation={weatherData as Record<string, unknown>} />
                <p className="mt-1 text-xs text-muted-foreground">Structured weather data, not an AI-generated forecast explanation.</p>
                {response.sources?.[0]?.url?.startsWith('https://') && (
                  <a href={response.sources[0].url} target="_blank" rel="noopener noreferrer" className="mt-3 inline-block text-sm text-primary underline">
                    View weather data provider
                  </a>
                )}
              </section>
            )}
            <CapabilityPresentation response={response} onSelectSource={selectSource} />
            {hasEvidence && <ResearchFollowUp response={response} />}

            <section aria-label="Investigation content" className="mt-6 min-w-0">
              {renderTabContent()}
            </section>
          </div>
        </div>

        {showInspector && showDetails && (
          <aside id="evidence-inspector" ref={inspectorRef} tabIndex={-1} onKeyDown={handleInspectorKeyDown} aria-label="Evidence inspector" style={{ width: `${clampInspectorWidth(detailsWidth)}px` }} className="shrink-0 overflow-y-auto border-l border-border/60 p-4 focus:outline-none" data-region="evidence-inspector">
            <div className="space-y-4">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold">Evidence inspector</h2>
                <button type="button" onClick={closeInspector} aria-label="Close inspector" className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-border/60 text-muted-foreground hover:bg-muted/60 sm:h-8 sm:w-8 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
                  <X className="h-4 w-4" />
                </button>
              </div>
              <label className="flex items-center gap-2 text-xs text-muted-foreground">Details width<input aria-label="Details width" type="range" min={INVESTIGATION_LAYOUT.inspectorMinWidth} max={INVESTIGATION_LAYOUT.inspectorMaxWidth} step={8} value={clampInspectorWidth(detailsWidth)} onChange={event => setDetailsWidth(Number(event.target.value))} className="min-w-0 flex-1" /></label>
              {inspectorBody}
            </div>
          </aside>
        )}
      </div>

      {selectedSourceUrl && !showInspector && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 sm:items-center sm:p-4" role="presentation">
          <div ref={inspectorRef as React.RefObject<HTMLDivElement>} role="dialog" aria-modal="true" aria-label="Evidence inspector" tabIndex={-1} onKeyDown={handleInspectorKeyDown} className="max-h-[85vh] w-full max-w-lg overflow-y-auto rounded-t-2xl border border-border/60 bg-card p-5 focus:outline-none sm:rounded-2xl" data-region="evidence-inspector-dialog">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold">Evidence inspector</h2>
              <button type="button" onClick={closeInspector} aria-label="Close evidence inspector" className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-border/60 text-muted-foreground sm:h-8 sm:w-8 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
                <X className="h-4 w-4" />
              </button>
            </div>
            {inspectorBody}
          </div>
        </div>
      )}
    </div>
  );
}

function SignalTile({
  label,
  value,
  icon,
}: {
  label: string;
  value: string | number;
  icon: React.ReactNode;
}) {
  return (
    <div className="rounded-lg border border-border/60 bg-card/60 px-3 py-2">
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wide text-muted-foreground">
        {icon}
        {label}
      </div>
      <div className="mt-1 break-words text-xs font-semibold text-foreground">{value}</div>
    </div>
  );
}
