import React from 'react';
import { BookOpen, Newspaper, TrendingUp, Table2 } from 'lucide-react';
import { IntelligentSearchResponse } from '../types';
import {
  capabilityPresentationMode,
  capabilitySourceRows,
  extractionFieldRows,
  rowsHavePublicationDates,
  weatherDetailRows,
  CapabilitySourceRow,
} from '../services/capabilityPresentation';
import {
  buildExtractionCsv,
  buildSourcesCsv,
  exportFileName,
} from '../services/researchLenses';

function downloadCsv(fileName: string, csv: string) {
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = fileName;
  anchor.click();
  URL.revokeObjectURL(url);
}

interface CapabilityPresentationProps {
  response: IntelligentSearchResponse;
  onSelectSource: (url: string) => void;
}

const EVIDENCE_LABEL: Record<string, string> = {
  fetched_page: 'Fetched page',
  search_snippet: 'Search snippet',
};

function evidenceChip(level?: CapabilitySourceRow['evidenceLevel']): string {
  return level ? EVIDENCE_LABEL[level] ?? 'Acquisition level unreported' : 'Acquisition level unreported';
}

function SourceRowList({ rows, onSelectSource }: {
  rows: CapabilitySourceRow[];
  onSelectSource: (url: string) => void;
}) {
  return (
    <ul className="space-y-2">
      {rows.map(row => (
        <li key={row.sourceId + row.url} className="rounded-xl border border-border/60 bg-background/60 px-3 py-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <button type="button" onClick={() => onSelectSource(row.url)}
              aria-label={`Show source: ${row.title}`}
              className="text-left text-sm font-medium text-foreground underline underline-offset-2 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              {row.title}
            </button>
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{row.publisher}</span>
              {row.publishedDate && <span aria-label="Reported publication date">· {row.publishedDate}</span>}
              <span className="rounded-full border border-border/60 px-2 py-0.5">{evidenceChip(row.evidenceLevel)}</span>
            </div>
          </div>
          {row.excerpt && <p className="mt-1 text-xs leading-6 text-muted-foreground">{row.excerpt}</p>}
        </li>
      ))}
    </ul>
  );
}

/**
 * Capability-specific presentations for news, documentation, market research
 * and deterministic extraction. Only fields supplied by the backend contract
 * are rendered; absent contract fields hide the presentation rather than
 * inventing placeholders for evidence that does not exist.
 */
export function CapabilityPresentation({ response, onSelectSource }: CapabilityPresentationProps) {
  const mode = capabilityPresentationMode(response);
  if (!mode) return null;

  if (mode === 'structured_extract') {
    const fields = extractionFieldRows(response);
    if (!fields) return null;
    return (
      <section aria-label="Extracted fields" className="mx-4 mt-4 space-y-3 rounded-2xl border border-border/60 bg-card p-5 lg:mx-6">
        <div className="flex items-center gap-2">
          <Table2 className="h-4 w-4 text-primary" aria-hidden="true" />
          <h3 className="text-lg font-semibold">Extracted fields</h3>
          {buildExtractionCsv(response) && (
            <button type="button" aria-label="Export extracted fields as CSV"
              onClick={() => downloadCsv(exportFileName('fields', response.mode), buildExtractionCsv(response) as string)}
              className="ml-auto inline-flex min-h-9 items-center rounded-lg border border-border/70 px-3 py-1 text-sm hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              Export CSV
            </button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">
          Deterministic extraction results. Missing values are shown as “Not found”; the backend never invents a field value.
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-border/60 text-xs text-muted-foreground">
                <th scope="col" className="py-2 pr-4 font-medium">Field</th>
                <th scope="col" className="py-2 pr-4 font-medium">Value</th>
                <th scope="col" className="py-2 font-medium">Type</th>
              </tr>
            </thead>
            <tbody>
              {fields.map(field => (
                <tr key={field.name} className="border-b border-border/30">
                  <td className="py-2 pr-4 font-medium">{field.name}</td>
                  <td className="break-words py-2 pr-4">{field.value ?? <span className="text-muted-foreground">Not found</span>}</td>
                  <td className="py-2 text-xs text-muted-foreground">{field.type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    );
  }

  const rows = capabilitySourceRows(response);
  if (!rows.length) return null;

  const titles: Record<string, { heading: string; icon: React.ReactNode; note?: string }> = {
    news: {
      heading: 'Recent reporting',
      icon: <Newspaper className="h-4 w-4 text-primary" aria-hidden="true" />,
      ...(rowsHavePublicationDates(rows)
        ? {}
        : { note: 'The provider did not report publication dates for this batch; entries appear in retrieval order.' }),
    },
    docs: {
      heading: 'Technical sources',
      icon: <BookOpen className="h-4 w-4 text-primary" aria-hidden="true" />,
    },
    stock_market: {
      heading: 'Company & market context',
      icon: <TrendingUp className="h-4 w-4 text-primary" aria-hidden="true" />,
      note: 'Web research and reported context, not live price feeds.',
    },
  };
  const presentation = titles[mode];
  if (!presentation) return null;

  return (
    <section aria-label={presentation.heading} className="mx-4 mt-4 space-y-3 rounded-2xl border border-border/60 bg-card p-5 lg:mx-6">
      <div className="flex items-center gap-2">
        {presentation.icon}
        <h3 className="text-lg font-semibold">{presentation.heading}</h3>
        {buildSourcesCsv(response) && (
          <button type="button" aria-label="Export retrieved sources as CSV"
            onClick={() => downloadCsv(exportFileName('sources', response.mode), buildSourcesCsv(response) as string)}
            className="ml-auto inline-flex min-h-9 items-center rounded-lg border border-border/70 px-3 py-1 text-sm hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
            Export CSV
          </button>
        )}
      </div>
      {presentation.note && <p className="text-xs text-muted-foreground">{presentation.note}</p>}
      <SourceRowList rows={rows} onSelectSource={onSelectSource} />
      <p className="text-xs text-muted-foreground">
        Selecting an entry opens that authorized source in the evidence inspector.
      </p>
    </section>
  );
}

export function WeatherObservationDetails({ observation }: { observation: Record<string, unknown> }) {
  const rows = React.useMemo(() => weatherDetailRows(observation), [observation]);
  if (!rows.length) return null;
  return (
    <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-3">
      {rows.map(row => (
        <div key={row.label}>
          <dt className="text-xs text-muted-foreground">{row.label}</dt>
          <dd className="font-medium tabular-nums">{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}
