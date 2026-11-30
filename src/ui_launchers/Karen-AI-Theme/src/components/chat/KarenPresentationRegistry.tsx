"use client";

/**
 * Allowlisted, versioned read-only presentation envelope for AG-UI data parts.
 * Backend authorization, evidence provenance and persistence remain authoritative.
 */
import { z } from "zod";
import { useEffect, useRef, useState } from "react";
import { apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { authService } from "@/lib/auth";
import { AUTH_INVALIDATED_EVENT, AUTH_USER_UPDATED_EVENT } from "@/lib/auth-events";
import { KarenWeatherPresentation, normalizeWeatherObservation } from "./KarenWeatherPresentation";
import { KarenStopwatchPresentation, type StopwatchPresentationData } from "./KarenStopwatchPresentation";

const MAX_PRESENTATION_BYTES = 32_768;

const presentationSchema = z.object({
  schema_version: z.literal(1),
  presentation_id: z.string().min(1).max(160),
  component_type: z.enum(["weather.observation", "weather.comparison", "planner.task_list", "time.observation", "date.observation", "time.stopwatch", "surface.composition", "search.results", "data.table", "chart.bar", "code.artifact", "document.artifact"]),
  data: z.unknown(),
  evidence_ref: z.string().min(1).max(160),
  correlation_id: z.string().max(160).optional(),
  display: z.object({ density: z.enum(["compact", "comfortable"]) }).strict().optional(),
}).strict();

/**
 * Improve clock readability without changing the observed instant or
 * assigning a timezone that the backend has not verified.
 */
export function displayClockObservation(formatted: string): { time: string; date?: string } {
  const match = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})(?::(\d{2}))?$/.exec(formatted.trim());
  if (!match) return { time: formatted };
  const hour = Number(match[4]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (hour > 23 || month < 1 || month > 12 || day < 1 || day > 31 ||
      Number(match[5]) > 59 || (match[6] && Number(match[6]) > 59)) return { time: formatted };
  const displayHour = hour % 12 || 12;
  return { time: `${displayHour}:${match[5]} ${hour < 12 ? "AM" : "PM"}`, date: `${match[1]}-${match[2]}-${match[3]}` };
}

/**
 * Source links are rendered, never fetched or executed by this component.
 * Guard link schemes and local-network destinations independently of the
 * backend's canonical evidence validator.
 */
export function isPublicSourceUrl(value: unknown): value is string {
  if (typeof value !== "string" || !value || value.length > 1200 ||
      /[\s\u0000-\u001f\\]/.test(value)) return false;
  try {
    const parsed = new URL(value);
    const host = parsed.hostname.toLowerCase();
    if (!["http:", "https:"].includes(parsed.protocol) ||
        parsed.username || parsed.password || parsed.port === "0" || parsed.hash ||
        !/^[a-z0-9.-]+$/.test(host)) return false;
    // Mirror the backend's DNS-only rule. Reject numeric hosts and URL
    // parser aliases for loopback/private network IP addresses.
    const labels = host.split(".");
    return labels.length >= 2 && labels.every((label) =>
      label.length > 0 && label.length <= 63 &&
      !label.startsWith("-") && !label.endsWith("-") &&
      /^[a-z0-9-]+$/.test(label)) &&
      /[a-z]/.test(labels[labels.length - 1]) &&
      host !== "localhost" && !/\.(localhost|local|internal)$/.test(host);
  } catch {
    return false;
  }
}

export type KarenPresentationEnvelope = z.infer<typeof presentationSchema>;

export function parseKarenPresentation(value: unknown): KarenPresentationEnvelope | null {
  const result = presentationSchema.safeParse(value);
  if (!result.success) return null;
  // Bound renderer payload size; Zod validates the allowlisted envelope.
  try {
    const serialized = JSON.stringify(value);
    if (!serialized || new TextEncoder().encode(serialized).byteLength > MAX_PRESENTATION_BYTES) return null;
  } catch {
    return null;
  }
  // Validate each data record; the model may select layout, never invent measurements.
  if (result.data.component_type === "surface.composition") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const data = value as Record<string, unknown>;
    const keys = Object.keys(data).sort().join(",");
    if (keys !== "items,layout" && keys !== "evidence_refs,items,layout") return null;
    const manifest = data.evidence_refs;
    if (manifest !== undefined && (!Array.isArray(manifest) || manifest.length < 1 ||
        manifest.length > 6 || manifest.some((ref) => typeof ref !== "string" || !ref.length || ref.length > 160) ||
        new Set(manifest).size !== manifest.length)) return null;
    if (data.layout !== "stack" && data.layout !== "grid") return null;
    if (!Array.isArray(data.items) || data.items.length < 1 || data.items.length > 6) return null;
    for (const item of data.items) {
      if (!item || typeof item !== "object" || Array.isArray(item)) return null;
      const child = item as Record<string, unknown>;
      if (child.component_type === "surface.composition" ||
          (manifest === undefined ? child.evidence_ref !== result.data.evidence_ref : !manifest.includes(child.evidence_ref)) ||
          !parseKarenPresentation(child)) return null;
    }
    if (Array.isArray(manifest) && new Set(data.items.map((item: Record<string, unknown>) => item.evidence_ref)).size !== manifest.length) return null;
  } else if (result.data.component_type === "date.observation") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const date = (value as Record<string, unknown>).formatted;
    const timezone = (value as Record<string, unknown>).timezone;
    if (typeof date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return null;
    const observed = new Date(date + "T00:00:00Z");
    if (Number.isNaN(observed.valueOf()) || observed.toISOString().slice(0, 10) !== date) return null;
    if (timezone !== undefined && (typeof timezone !== "string" || !timezone || timezone.length > 100)) return null;
    if (Object.keys(value).some((key) => !["formatted", "timezone"].includes(key))) return null;
  } else if (result.data.component_type === "time.observation") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const clock = (value as Record<string, unknown>).formatted;
    const timezone = (value as Record<string, unknown>).timezone;
    if (typeof clock !== "string" || !clock.trim() || clock.length > 160) return null;
    if (timezone !== undefined && (typeof timezone !== "string" || timezone.length > 100)) return null;
    if (Object.keys(value).some((key) => !["formatted", "timezone"].includes(key))) return null;
  } else if (result.data.component_type === "time.stopwatch") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const sw = value as Record<string, unknown>;
    if (Object.keys(sw).some((key) => !["id", "name", "running", "paused", "elapsed_ms", "last_updated_at", "pin_requested"].includes(key))) return null;
    if (typeof sw.running !== "boolean" || typeof sw.paused !== "boolean") return null;
    if (typeof sw.elapsed_ms !== "number" || !Number.isFinite(sw.elapsed_ms) || sw.elapsed_ms < 0) return null;
    if (sw.last_updated_at !== undefined && sw.last_updated_at !== null && (typeof sw.last_updated_at !== "string" || sw.last_updated_at.length > 80)) return null;
    if (sw.id !== undefined && (typeof sw.id !== "string" || !sw.id || sw.id.length > 80)) return null;
    if (sw.name !== undefined && (typeof sw.name !== "string" || !sw.name || sw.name.length > 120)) return null;
    if (sw.pin_requested !== undefined && typeof sw.pin_requested !== "boolean") return null;
  } else if (result.data.component_type === "chart.bar") {
    const raw = result.data.data;
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    const data = raw as Record<string, unknown>;
    if (Object.keys(data).some(k => !["title", "x_label", "y_label", "unit", "points"].includes(k)) ||
        !["title", "x_label", "y_label", "points"].every(k => k in data) ||
        !["title", "x_label", "y_label"].every(k => typeof data[k] === "string" &&
          (data[k] as string).trim().length > 0 && (data[k] as string).trim().length <= 160) ||
        (data.unit !== undefined && (typeof data.unit !== "string" || data.unit.length > 32)) ||
        !Array.isArray(data.points) || data.points.length < 1 || data.points.length > 20) return null;
    const labels = new Set<string>();
    for (const rawPoint of data.points) {
      if (!rawPoint || typeof rawPoint !== "object" || Array.isArray(rawPoint)) return null;
      const point = rawPoint as Record<string, unknown>;
      if (Object.keys(point).sort().join(",") !== "label,value" ||
          typeof point.label !== "string" || !point.label.trim() || point.label.trim().length > 80 ||
          labels.has(point.label.trim()) || typeof point.value !== "number" ||
          !Number.isFinite(point.value) || point.value < 0 || point.value > 1_000_000_000) return null;
      labels.add(point.label.trim());
    }
  } else if (result.data.component_type === "document.artifact") {
    const raw = result.data.data;
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    const data = raw as Record<string, unknown>;
    if (Object.keys(data).sort().join(",") !== "artifact_id,filename,mime_type,sha256,size_bytes" ||
        typeof data.artifact_id !== "string" ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(data.artifact_id) ||
        result.data.evidence_ref !== data.artifact_id ||
        result.data.presentation_id !== `generated-text:${data.artifact_id}` ||
        data.filename !== "generated.txt" || data.mime_type !== "text/plain" ||
        typeof data.size_bytes !== "number" || !Number.isInteger(data.size_bytes) ||
        data.size_bytes < 1 || data.size_bytes > 65536 ||
        typeof data.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(data.sha256)) return null;
  } else if (result.data.component_type === "code.artifact") {
    const raw = result.data.data;
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    const data = raw as Record<string, unknown>;
    if (Object.keys(data).sort().join(",") !== "code,filename,language" ||
        typeof data.filename !== "string" || !data.filename || data.filename.length > 160 ||
        Array.from(data.filename).some(ch => ch.charCodeAt(0) < 33 || ch === "/" || ch === "\\") ||
        data.filename === "." || data.filename === ".." ||
        typeof data.language !== "string" ||
        !/^[a-z][a-z0-9_+.-]{0,31}$/.test(data.language) ||
        typeof data.code !== "string" || !data.code ||
        data.code.length > 12_000 || Array.from(data.code).some(ch =>
          ch.charCodeAt(0) < 32 && ch !== "\n" && ch !== "\r" && ch !== "\t")) return null;
  } else if (result.data.component_type === "data.table") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const record = value as Record<string, unknown>;
    if (Object.keys(record).some((key) => !["title", "columns", "rows"].includes(key)) ||
        !Array.isArray(record.columns) || !Array.isArray(record.rows) ||
        record.columns.length < 1 || record.columns.length > 6 ||
        record.rows.length < 1 || record.rows.length > 20 ||
        (record.title !== undefined && (typeof record.title !== "string" ||
          !record.title.trim() || record.title.trim().length > 160))) return null;
    const columns = record.columns as Record<string, unknown>[];
    if (!columns.every((column) => column && typeof column === "object" &&
      !Array.isArray(column) && Object.keys(column).sort().join(",") === "key,label" &&
      typeof column.key === "string" && /^[a-z][a-z0-9_]{0,31}$/.test(column.key) &&
      typeof column.label === "string" && !!column.label.trim() &&
      column.label.trim().length <= 80)) return null;
    const keys = columns.map((column) => column.key as string);
    if (new Set(keys).size !== keys.length) return null;
    const expected = [...keys].sort().join(",");
    for (const row of record.rows) {
      if (!row || typeof row !== "object" || Array.isArray(row) ||
          Object.keys(row).sort().join(",") !== expected) return null;
      for (const key of keys) {
        const cell = (row as Record<string, unknown>)[key];
        if (cell !== null && (typeof cell !== "string" || cell.length > 240 ||
          Array.from(cell).some((character) => character.charCodeAt(0) < 32))) return null;
      }
    }
  } else if (result.data.component_type === "search.results") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const record = value as Record<string, unknown>;
    if (Object.keys(record).length !== 1 || !Array.isArray(record.results) ||
        record.results.length < 1 || record.results.length > 5) return null;
    const seen = new Set<string>();
    for (const rawItem of record.results) {
      if (!rawItem || typeof rawItem !== "object" || Array.isArray(rawItem)) return null;
      const item = rawItem as Record<string, unknown>;
      if (Object.keys(item).some((key) => !["url", "title", "snippet", "published_at"].includes(key)) ||
          !isPublicSourceUrl(item.url) || seen.has(item.url) ||
          typeof item.snippet !== "string" || !item.snippet.trim() ||
          item.snippet.trim().length > 600 ||
          (item.title !== undefined && (typeof item.title !== "string" ||
            !item.title.trim() || item.title.trim().length > 200)) ||
          (item.published_at !== undefined && (typeof item.published_at !== "string" ||
            !item.published_at.trim() || item.published_at.trim().length > 80))) return null;
      seen.add(item.url);
    }
  } else if (result.data.component_type === "planner.task_list") {
    const value = result.data.data;
    if (!value || typeof value !== "object" || Array.isArray(value)) return null;
    const tasks = (value as Record<string, unknown>).tasks;
    if (!Array.isArray(tasks) || tasks.length < 1 || tasks.length > 20 || !tasks.every((item) => item && typeof item === "object" && !Array.isArray(item) && typeof item.id === "string" && item.id.length > 0 && item.id.length <= 160 && typeof item.title === "string" && item.title.trim().length > 0 && item.title.length <= 240 && ["todo", "in_progress", "completed", "cancelled"].includes(item.status))) return null;
  } else if (result.data.component_type === "weather.comparison") {
    const items = result.data.data;
    if (!Array.isArray(items) || items.length < 2 || items.length > 5 || !items.every((item) => normalizeWeatherObservation(item))) return null;
    const uniqueLocations = new Set(items.map((item) => normalizeWeatherObservation(item)?.location.toLocaleLowerCase().trim()));
    if (uniqueLocations.size !== items.length) return null;
  } else if (!normalizeWeatherObservation(result.data.data)) return null;
  return result.data;
}

/** Only restore a versioned presentation from backend-owned structured metadata. */
export function presentationFromStructuredContent(value: unknown): KarenPresentationEnvelope | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  return parseKarenPresentation((value as Record<string, unknown>).presentation);
}

type GeneratedDocumentReference = {
  artifact_id: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  sha256: string;
};

function GeneratedDocumentReceipt({ artifact }: { artifact: GeneratedDocumentReference }) {
  const [preview, setPreview] = useState<{ text: string; scope: ApiPrincipalScope } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const revision = useRef(0);
  useEffect(() => {
    function invalidate() {
      revision.current++;
      setPreview(null);
      setBusy(false);
      setError("");
    }
    window.addEventListener(AUTH_INVALIDATED_EVENT, invalidate);
    window.addEventListener(AUTH_USER_UPDATED_EVENT, invalidate);
    window.addEventListener("storage", invalidate);
    return () => {
      revision.current++;
      window.removeEventListener(AUTH_INVALIDATED_EVENT, invalidate);
      window.removeEventListener(AUTH_USER_UPDATED_EVENT, invalidate);
      window.removeEventListener("storage", invalidate);
    };
  }, []);

  async function access(mode: "preview" | "download") {
    const generation = ++revision.current;
    setPreview(null);
    setError("");
    setBusy(true);
    try {
      const principal = authService.getCurrentUser();
      const scope = principal && captureApiPrincipalScope(principal.tenant_id, principal.user_id);
      if (!scope) throw new Error("Authentication required");
      const raw = await apiClient.get<unknown>(
        "/api/artifacts/" + encodeURIComponent(artifact.artifact_id) + "/text", scope,
      );
      if (generation !== revision.current || !isCurrentApiPrincipalScope(scope)) return;
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("Invalid receipt");
      const data = raw as Record<string, unknown>;
      if (Object.keys(data).sort().join(",") !== "artifact_id,filename,mime_type,sha256,size_bytes,text" ||
          data.artifact_id !== artifact.artifact_id || data.filename !== artifact.filename ||
          data.mime_type !== artifact.mime_type || data.size_bytes !== artifact.size_bytes ||
          data.sha256 !== artifact.sha256 || typeof data.text !== "string" ||
          data.text.length > 65536) throw new Error("Artifact revision mismatch");
      const bytes = new TextEncoder().encode(data.text);
      if (bytes.byteLength !== artifact.size_bytes) throw new Error("Invalid byte count");
      const digest = await crypto.subtle.digest("SHA-256", bytes);
      const hex = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
      if (hex !== artifact.sha256) throw new Error("Invalid digest");
      if (generation !== revision.current || !isCurrentApiPrincipalScope(scope)) return;
      if (mode === "preview") {
        setPreview({ text: data.text, scope });
      } else {
        const url = URL.createObjectURL(new Blob([bytes], { type: "text/plain;charset=utf-8" }));
        const link = document.createElement("a");
        link.href = url;
        link.download = artifact.filename;
        try { link.click(); }
        finally { window.setTimeout(() => URL.revokeObjectURL(url), 0); }
      }
    } catch {
      if (generation === revision.current) {
        setError("File access could not be verified. It may be archived, changed, or unavailable.");
      }
    } finally {
      if (generation === revision.current) setBusy(false);
    }
  }

  return <section aria-label="Generated text file receipt" data-testid="karen-document-artifact"
    className="my-3 min-w-0 rounded-xl border border-border/70 p-4">
    <h3 className="font-semibold">{artifact.filename}</h3>
    <p className="mt-1 text-xs text-muted-foreground">Creation verified · {artifact.size_bytes.toLocaleString("en-US")} bytes · Plain text</p>
    <p className="mt-2 text-xs text-muted-foreground">This receipt records creation. Current file access must be verified separately.</p>
    <div className="mt-3 flex flex-wrap gap-2">
      <button type="button" disabled={busy} onClick={() => void access("preview")} className="rounded-md border px-3 py-1.5 text-sm">Preview</button>
      <button type="button" disabled={busy} onClick={() => void access("download")} className="rounded-md border px-3 py-1.5 text-sm">Download</button>
      {preview && <button type="button" onClick={() => setPreview(null)} className="rounded-md border px-3 py-1.5 text-sm">Close preview</button>}
    </div>
    {busy && <p role="status" className="mt-2 text-xs">Verifying current file access…</p>}
    {error && <p role="alert" className="mt-2 text-xs">{error}</p>}
    {preview && isCurrentApiPrincipalScope(preview.scope) &&
      <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-md border p-3 text-sm">{preview.text}</pre>}
  </section>;
}

export function KarenPresentationRegistry({ data }: { data: unknown }) {
  const envelope = parseKarenPresentation(data);
  if (!envelope) {
    return (
      <p role="status" data-testid="karen-presentation-unsupported"
        className="my-2 rounded-lg border border-border/60 px-3 py-2 text-xs text-muted-foreground">
        Structured presentation unavailable. Check the accompanying answer and source details.
      </p>
    );
  }
  switch (envelope.component_type) {
    case "surface.composition": {
      const composite = envelope.data as { layout: "stack" | "grid"; items: KarenPresentationEnvelope[] };
      return <section aria-label="Generated information surface" data-testid="karen-composed-surface"
        className={composite.layout === "grid" ? "my-3 grid grid-cols-1 gap-3 lg:grid-cols-2" : "my-3 flex flex-col gap-3"}>
        {composite.items.map((item) =>
          <KarenPresentationRegistry key={item.presentation_id} data={item} />)}
      </section>;
    }
    case "date.observation": {
      const observed = envelope.data as { formatted: string; timezone?: string };
      const calendarDate = new Date(observed.formatted + "T00:00:00Z");
      const label = new Intl.DateTimeFormat("en-US", {
        weekday: "long", year: "numeric", month: "long", day: "numeric", timeZone: "UTC",
      }).format(calendarDate);
      return <section aria-label="Verified date observation" data-testid="karen-date-presentation"
        className={envelope.display?.density === "compact" ? "my-2 rounded-lg border border-border/70 p-2" : "my-3 rounded-xl border border-border/70 p-4"}>
        <p className="text-xs font-medium text-muted-foreground">Reported date{observed.timezone ? ` (${observed.timezone})` : ""}</p>
        <p className="mt-1 text-2xl font-semibold tabular-nums">{label}</p>
        <p className="mt-1 text-xs text-muted-foreground">{observed.formatted}</p>
      </section>;
    }
    case "time.observation": {
      const clock = envelope.data as { formatted: string; timezone?: string };
      const display = displayClockObservation(clock.formatted);
      return <section aria-label="Verified time observation" data-testid="karen-time-presentation"
        className={envelope.display?.density === "compact" ? "my-2 rounded-lg border border-border/70 p-2" : "my-3 rounded-xl border border-border/70 p-4"}>
        <p className="text-xs font-medium text-muted-foreground">Reported time{clock.timezone ? ` (${clock.timezone})` : ""}</p>
        <p className="mt-1 text-2xl font-semibold tabular-nums">{display.time}</p>
        {display.date && <p className="mt-1 text-xs text-muted-foreground">{display.date}</p>}
        {clock.timezone && <p className="mt-1 text-xs text-muted-foreground">{clock.timezone}</p>}
      </section>;
    }
    case "time.stopwatch": {
      const stopwatch = envelope.data as StopwatchPresentationData;
      return <KarenStopwatchPresentation key={envelope.presentation_id} data={stopwatch} />;
    }
    case "chart.bar": {
      const chart = envelope.data as {
        title: string; x_label: string; y_label: string; unit?: string;
        points: { label: string; value: number }[];
      };
      const maxValue = Math.max(...chart.points.map(point => point.value), 0);
      return <section aria-label={chart.title} data-testid="karen-bar-chart"
        className="my-3 min-w-0 rounded-xl border border-border/70 p-4">
        <h3 className="font-semibold">{chart.title}</h3>
        <p className="mt-1 text-xs text-muted-foreground">{chart.y_label}{chart.unit ? ` (${chart.unit})` : ""}</p>
        <div role="img" aria-label={`Bar chart: ${chart.title}`} className="mt-3 space-y-2">
          {chart.points.map(point => <div key={point.label} className="grid grid-cols-[minmax(5rem,9rem)_1fr_auto] items-center gap-2 text-xs">
            <span className="truncate" title={point.label}>{point.label}</span>
            <div className="h-4 rounded bg-muted">
              <div className="h-4 rounded bg-primary" style={{ width: `${maxValue ? (point.value / maxValue) * 100 : 0}%` }} />
            </div>
            <span className="tabular-nums">{String(point.value)}{chart.unit ? ` ${chart.unit}` : ""}</span>
          </div>)}
        </div>
        <div className="mt-4 w-full overflow-x-auto">
          <table className="w-full text-left text-xs">
            <caption className="mb-2 text-left text-muted-foreground">Accessible source values: {chart.title}</caption>
            <thead><tr><th scope="col" className="border-b py-2">{chart.x_label}</th>
              <th scope="col" className="border-b py-2">{chart.y_label}{chart.unit ? ` (${chart.unit})` : ""}</th></tr></thead>
            <tbody>{chart.points.map(point => <tr key={point.label}>
              <th scope="row" className="border-b py-2 font-normal">{point.label}</th>
              <td className="border-b py-2 tabular-nums">{String(point.value)}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </section>;
    }
    case "document.artifact": {
      const artifact = envelope.data as GeneratedDocumentReference;
      return <GeneratedDocumentReceipt key={artifact.artifact_id + ":" + artifact.sha256} artifact={artifact} />;
    }
    case "code.artifact": {
      const artifact = envelope.data as { filename: string; language: string; code: string };
      return <section aria-label={`Source artifact ${artifact.filename}`} data-testid="karen-code-artifact"
        className="my-3 min-w-0 rounded-xl border border-border/70">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b p-3 text-xs">
          <span className="break-all font-mono font-medium">{artifact.filename}</span>
          <span className="text-muted-foreground">{artifact.language} · Read-only · Not executed</span>
        </header>
        <pre className="max-h-[40rem] overflow-auto whitespace-pre p-3 text-xs"><code>{artifact.code}</code></pre>
      </section>;
    }
    case "data.table": {
      const table = envelope.data as {
        title?: string;
        columns: { key: string; label: string }[];
        rows: Record<string, string | null>[];
      };
      return <section aria-label={table.title || "Verified data table"}
        data-testid="karen-data-table" className="my-3 min-w-0 rounded-xl border border-border/70 p-3">
        {table.title && <h3 className="mb-3 font-semibold">{table.title}</h3>}
        <div className="w-full overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead><tr>{table.columns.map((column) =>
              <th scope="col" key={column.key} className="border-b border-border/70 px-3 py-2 font-semibold">
                {column.label}
              </th>)}</tr></thead>
            <tbody>{table.rows.map((row, index) =>
              <tr key={index}>{table.columns.map((column) =>
                <td key={column.key} className="border-b border-border/50 px-3 py-2 align-top whitespace-pre-wrap break-words">
                  {row[column.key] === null
                    ? <span className="text-muted-foreground">Not provided</span>
                    : column.key === "source_url" && isPublicSourceUrl(row[column.key])
                      ? <a href={row[column.key] ?? undefined} target="_blank" rel="noopener noreferrer"
                          className="break-all underline underline-offset-2"
                          aria-label="Open verified source in a new tab">{row[column.key]}</a>
                      : row[column.key]}
                </td>)}</tr>)}</tbody>
          </table>
        </div>
      </section>;
    }
    case "search.results": {
      const entries = (envelope.data as { results: {
        url: string; title?: string; snippet: string; published_at?: string;
      }[] }).results;
      return <section aria-label="Verified web search results"
        data-testid="karen-search-results" className="my-3 flex flex-col gap-3">
        {entries.map((entry) => (
          <article key={entry.url} className="min-w-0 rounded-xl border border-border/70 p-4">
            <h3 className="font-semibold">{entry.title || "Source result"}</h3>
            <p className="mt-2 whitespace-pre-wrap break-words text-sm">{entry.snippet}</p>
            {entry.published_at && <p className="mt-2 text-xs text-muted-foreground">
              Published (source-reported): {entry.published_at}
            </p>}
            <a href={entry.url} target="_blank" rel="noopener noreferrer"
              className="mt-2 inline-block break-all text-sm underline underline-offset-2">
              View source: {new URL(entry.url).hostname}
            </a>
          </article>
        ))}
      </section>;
    }
    case "planner.task_list": {
      const tasks = (envelope.data as { tasks: { id: string; title: string; status: string }[] }).tasks;
      return <section aria-label="Planner tasks" data-testid="karen-planner-task-list" className="my-3 rounded-xl border border-border/70 p-4">
        <h3 className="mb-3 font-semibold">Planner tasks</h3>
        <ul className="space-y-2">{tasks.map((task) => <li key={task.id} className="flex items-start justify-between gap-3 text-sm"><span className="min-w-0 break-words">{task.title}</span><span className="shrink-0 text-xs text-muted-foreground">{task.status.replace("_", " ")}</span></li>)}</ul>
      </section>;
    }
    case "weather.observation":
      return <KarenWeatherPresentation data={envelope.data} density={envelope.display?.density} />;
    case "weather.comparison":
      return <section aria-label="Weather comparison" data-testid="karen-weather-comparison" className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {(envelope.data as unknown[]).map((item, index) => <KarenWeatherPresentation key={index} data={item} />)}
      </section>;
  }
}
