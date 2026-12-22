"use client";

import React from "react";
import { ArrowLeft, ArrowRight, Bot, CirclePlay, CopyPlus, Flag, Layers, Maximize2, Minus, Plus, Search, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

export type WorkflowTask = {
  id: string;
  name: string;
  instructions?: string;
  primaryAgent?: string;
};

export type LibraryTask = WorkflowTask & {
  description?: string;
  acceptanceCriteria?: string;
};

type Props = {
  tasks: WorkflowTask[];
  library: LibraryTask[];
  libraryState: "loading" | "unavailable" | "ready";
  onChange: (tasks: WorkflowTask[]) => void;
  onRetry: () => void;
  readOnly?: boolean;
  startLabel?: string;
};

/** The canvas represents the JobService's ordered task references only. */
export function JobWorkflowCanvas({ tasks, library, libraryState, onChange, onRetry, readOnly = false, startLabel = "Manual start" }: Props) {
  const [selected, setSelected] = React.useState<number | null>(null);
  const [query, setQuery] = React.useState("");
  const [zoom, setZoom] = React.useState(1);
  const viewport = React.useRef<HTMLDivElement>(null);
  const stage = React.useRef<HTMLDivElement>(null);
  const active = selected === null ? undefined : tasks[selected];
  const matches = library.filter(task =>
    [task.name, task.description, task.primaryAgent].some(value =>
      value?.toLowerCase().includes(query.trim().toLowerCase())));

  const add = (task: LibraryTask) => {
    if (task.acceptanceCriteria?.trim()) return;
    onChange([...tasks, { id: task.id, name: task.name, instructions: task.instructions, primaryAgent: task.primaryAgent }]);
    setSelected(tasks.length);
    requestAnimationFrame(() => viewport.current?.scrollTo?.({ left: viewport.current.scrollWidth, behavior: "smooth" }));
  };
  const move = (offset: number) => {
    if (selected === null || selected + offset < 0 || selected + offset >= tasks.length) return;
    const next = [...tasks];
    [next[selected], next[selected + offset]] = [next[selected + offset], next[selected]];
    onChange(next);
    setSelected(selected + offset);
  };
  const remove = () => {
    if (selected === null) return;
    const next = tasks.filter((_, index) => index !== selected);
    onChange(next);
    setSelected(next.length ? Math.min(selected, next.length - 1) : null);
  };
  const fit = () => {
    if (!viewport.current || !stage.current) return;
    const width = stage.current.offsetWidth;
    if (width) setZoom(Math.max(0.5, Math.min(1, (viewport.current.clientWidth - 24) / width)));
    viewport.current.scrollLeft = 0;
  };
  const duplicate = () => {
    if (selected === null || !tasks[selected]) return;
    const next = [...tasks];
    next.splice(selected + 1, 0, { ...tasks[selected] });
    onChange(next);
    setSelected(selected + 1);
  };
  const connector = <span aria-hidden="true" className="flex w-8 shrink-0 items-center text-muted-foreground"><span className="h-px flex-1 bg-current" /><ArrowRight className="-ml-1 h-3 w-3" /></span>;

  return (
    <section aria-label="Workflow editor" className="overflow-hidden rounded-xl border bg-card shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
        <div>
          <h3 className="font-semibold">Workflow canvas</h3>
          <p className="text-xs text-muted-foreground">Ordered tasks run through Karen’s governed runtime.</p>
        </div>
        <div className="flex items-center gap-1" aria-label="Canvas view controls">
          <Button type="button" variant="ghost" size="icon" aria-label="Zoom out" disabled={zoom <= 0.5} onClick={() => setZoom(z => Math.max(0.5, z - 0.1))}><Minus className="h-4 w-4" /></Button>
          <span className="w-12 text-center text-xs tabular-nums">{Math.round(zoom * 100)}%</span>
          <Button type="button" variant="ghost" size="icon" aria-label="Zoom in" disabled={zoom >= 1.5} onClick={() => setZoom(z => Math.min(1.5, z + 0.1))}><Plus className="h-4 w-4" /></Button>
          <Button type="button" variant="outline" size="sm" onClick={fit}><Maximize2 className="mr-1 h-4 w-4" /> Fit</Button>
        </div>
      </div>
      <div className={readOnly ? "grid min-w-0 xl:grid-cols-[minmax(0,1fr)_16rem]" : "grid min-w-0 lg:grid-cols-[13rem_minmax(0,1fr)] xl:grid-cols-[13rem_minmax(0,1fr)_16rem]"}>
        {!readOnly && <aside className="min-w-0 space-y-3 border-b p-4 lg:border-b-0 lg:border-r">
          <h4 className="flex items-center gap-2 text-sm font-semibold"><Layers className="h-4 w-4" /> Task library</h4>
          <div className="relative">
            <Search className="absolute left-2.5 top-3 h-4 w-4 text-muted-foreground" />
            <Input aria-label="Search task library" placeholder="Search tasks" className="pl-8" value={query} onChange={e => setQuery(e.target.value)} />
          </div>
          {libraryState === "loading" ? <p role="status" className="text-sm text-muted-foreground">Loading tasks…</p> :
            libraryState === "unavailable" ? <div className="space-y-2"><p role="status" className="text-sm">Task library unavailable.</p><Button type="button" variant="outline" size="sm" onClick={onRetry}>Retry</Button></div> :
            matches.length === 0 ? <p className="text-sm text-muted-foreground">{query ? "No matching tasks." : "Create a task in Task Management first."}</p> :
            <div className="max-h-72 space-y-2 overflow-y-auto">
              {matches.map(task => <div key={task.id} className="rounded-lg border bg-background p-2.5">
                <p className="break-words text-sm font-medium">{task.name}</p>
                {task.primaryAgent && <p className="break-words text-xs text-muted-foreground">{task.primaryAgent}</p>}
                {task.acceptanceCriteria?.trim() ?
                  <p className="mt-1 text-xs text-muted-foreground">Human review required. Run in Task Management.</p> :
                  <Button type="button" variant="outline" size="sm" className="mt-2" aria-label={`Add ${task.name}`} onClick={() => add(task)}><Plus className="mr-1 h-3 w-3" /> Add step</Button>}
              </div>)}
            </div>}
        </aside>}
        <div ref={viewport} className="min-h-64 min-w-0 overflow-auto bg-muted/30 p-4" style={{ backgroundImage: "radial-gradient(hsl(var(--muted-foreground) / 0.22) 1px, transparent 1px)", backgroundSize: "20px 20px" }}>
          <div ref={stage} className="flex min-h-56 w-max items-center py-6" style={{ zoom }}>
            <div className="flex items-center gap-2 rounded-full border bg-background px-3 py-2 text-xs font-medium"><CirclePlay className="h-4 w-4 text-primary" /> {startLabel}</div>
            {tasks.map((task, index) => <React.Fragment key={`${task.id}-${index}`}>
              {connector}
              <button type="button" aria-pressed={selected === index} aria-label={`Step ${index + 1}: ${task.name}`} onClick={() => setSelected(index)}
                className={`w-44 shrink-0 rounded-xl border bg-background p-3 text-left shadow-sm transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary ${selected === index ? "border-primary ring-2 ring-primary/30" : "hover:border-primary/60"}`}>
                <span className="mb-2 flex items-center gap-2 text-xs font-medium text-muted-foreground"><Layers className="h-4 w-4 text-primary" /> Step {index + 1}</span>
                <span className="block break-words text-sm font-semibold">{task.name}</span>
                <span className="mt-2 flex items-center gap-1 break-words text-xs text-muted-foreground"><Bot className="h-3 w-3 shrink-0" /> {task.primaryAgent || "Task default agent"}</span>
              </button>
            </React.Fragment>)}
            {connector}
            <div className="flex items-center gap-2 rounded-full border bg-background px-3 py-2 text-xs font-medium"><Flag className="h-4 w-4 text-muted-foreground" /> End</div>
          </div>
          {!tasks.length && <p className="pb-2 text-center text-sm text-muted-foreground">Add a saved task from the library to begin.</p>}
        </div>
        <aside aria-label="Step inspector" className="min-w-0 space-y-3 border-t p-4 xl:border-l xl:border-t-0">
          <h4 className="text-sm font-semibold">Step inspector</h4>
          {active && selected !== null ? <>
            <p className="break-words text-sm font-medium">Step {selected + 1} · {active.name}</p>
            <p className="text-xs text-muted-foreground">Agent: {active.primaryAgent || "Task default"}</p>
            <div className="space-y-1">
              <Label htmlFor="canvas-instructions">Step instructions</Label>
              <Textarea id="canvas-instructions" readOnly={readOnly} rows={4} maxLength={4000} value={active.instructions || ""} onChange={e =>
                onChange(tasks.map((task, index) => index === selected ? { ...task, instructions: e.target.value } : task))} />
              <p className="text-xs text-muted-foreground">Overrides the task instructions for this step when provided.</p>
            </div>
            {!readOnly && <div className="flex flex-wrap gap-1">
              <Button type="button" variant="outline" size="sm" disabled={selected === 0} onClick={() => move(-1)}><ArrowLeft className="mr-1 h-3 w-3" /> Earlier</Button>
              <Button type="button" variant="outline" size="sm" disabled={selected === tasks.length - 1} onClick={() => move(1)}>Later <ArrowRight className="ml-1 h-3 w-3" /></Button>
              <Button type="button" variant="outline" size="sm" onClick={duplicate}><CopyPlus className="mr-1 h-3 w-3" /> Duplicate</Button>
              <Button type="button" variant="ghost" size="sm" onClick={remove}><Trash2 className="mr-1 h-3 w-3" /> Remove</Button>
            </div>}
          </> : <p className="text-sm text-muted-foreground">Select a step to inspect its instructions and position.</p>}
        </aside>
      </div>
    </section>
  );
}
