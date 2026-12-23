"use client";

import React from "react";
import { ArrowLeft, ArrowRight, Bot, CirclePlay, CopyPlus, Flag, Layers, Maximize2, Minus, Plus, Search, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

export type JobCondition = { source_step: number; field: string; equals: boolean };

export type WorkflowTask = {
  id: string;
  name: string;
  instructions?: string;
  primaryAgent?: string;
  when?: JobCondition | null;
  else_task_id?: string | null;
};

export type LibraryTask = WorkflowTask & {
  description?: string;
  acceptanceCriteria?: string;
  primaryAgentInstructions?: string;
  verificationContract?: { schema?: { required?: string[]; properties?: Record<string, { type?: string }> } };
};

function booleanFields(task?: LibraryTask) {
  const schema = task?.verificationContract?.schema;
  return Array.isArray(schema?.required) ? schema.required.filter(field =>
    typeof field === "string" && field.length > 0 && field.length <= 128 &&
    schema.properties?.[field]?.type === "boolean") : [];
}

// Advisory editor checks only. JobService resolves and authorizes both tasks again.
export function workflowIssues(steps: WorkflowTask[], library: LibraryTask[], qualified: boolean) {
  const byId = new Map(library.map(task => [task.id, task]));
  const unavailable = (id: string) => !byId.has(id) || !!byId.get(id)?.acceptanceCriteria?.trim();
  return steps.map((step, index) => {
    if (unavailable(step.id)) return "Remove this step. Its task is missing or requires human review.";
    const condition = step.when;
    if (!condition) return null;
    if (!qualified) return "Conditional execution is unavailable. Remove the condition or retry later.";
    const source = steps[condition.source_step];
    if (!source || condition.source_step >= index || source.when ||
        !booleanFields(byId.get(source.id)).includes(condition.field)) {
      return "Choose an earlier step with a required boolean output.";
    }
    if (!step.else_task_id || unavailable(step.else_task_id)) return "Choose an available task for the other outcome.";
    return null;
  });
}

type Props = {
  tasks: WorkflowTask[];
  library: LibraryTask[];
  libraryState: "loading" | "unavailable" | "ready";
  onChange: (tasks: WorkflowTask[]) => void;
  onRetry: () => void;
  readOnly?: boolean;
  startLabel?: string;
  conditionsEnabled?: boolean;
};

/** The canvas represents the JobService's ordered task references only. */
export function JobWorkflowCanvas({ tasks, library, libraryState, onChange, onRetry, readOnly = false, startLabel = "Manual start", conditionsEnabled = false }: Props) {
  const [selected, setSelected] = React.useState<number | null>(null);
  const [query, setQuery] = React.useState("");
  const [zoom, setZoom] = React.useState(1);
  const viewport = React.useRef<HTMLDivElement>(null);
  const stage = React.useRef<HTMLDivElement>(null);
  const active = selected === null ? undefined : tasks[selected];
  const matches = library.filter(task =>
    [task.name, task.description, task.primaryAgent].some(value =>
      value?.toLowerCase().includes(query.trim().toLowerCase())));

  const byId = new Map(library.map(task => [task.id, task]));
  const definition = active && byId.get(active.id);
  const alternate = active?.else_task_id ? byId.get(active.else_task_id) : undefined;
  const issues = !readOnly && libraryState === "ready" ? workflowIssues(tasks, library, conditionsEnabled) : [];
  const sources = selected === null ? [] : tasks.flatMap((task, index) =>
    index < selected && !task.when && booleanFields(byId.get(task.id)).length ? [{ task, index, fields: booleanFields(byId.get(task.id)) }] : []);
  const referenced = (index: number) => tasks.some(task => task.when?.source_step === index);
  const reorder = (order: number[]) => {
    const next = order.map(oldIndex => {
      const task = tasks[oldIndex];
      return task.when ? { ...task, when: { ...task.when, source_step: order.indexOf(task.when.source_step) } } : task;
    });
    if (next.some((task, index) => task.when && (task.when.source_step < 0 || task.when.source_step >= index))) return false;
    onChange(next);
    return true;
  };
  const add = (task: LibraryTask) => {
    if (task.acceptanceCriteria?.trim()) return;
    onChange([...tasks, { id: task.id, name: task.name, primaryAgent: task.primaryAgent }]);
    setSelected(tasks.length);
    requestAnimationFrame(() => viewport.current?.scrollTo?.({ left: viewport.current.scrollWidth, behavior: "smooth" }));
  };
  const move = (offset: number) => {
    if (selected === null || selected + offset < 0 || selected + offset >= tasks.length) return;
    const order = tasks.map((_, index) => index);
    [order[selected], order[selected + offset]] = [order[selected + offset], order[selected]];
    if (reorder(order)) setSelected(selected + offset);
  };
  const remove = () => {
    if (selected === null || referenced(selected)) return;
    const order = tasks.map((_, index) => index).filter(index => index !== selected);
    if (reorder(order)) setSelected(order.length ? Math.min(selected, order.length - 1) : null);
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
    for (let index = selected + 2; index < next.length; index++) {
      const condition = next[index].when;
      if (condition && condition.source_step > selected) {
        next[index] = { ...next[index], when: { ...condition, source_step: condition.source_step + 1 } };
      }
    }
    onChange(next);
    setSelected(selected + 1);
  };
  const updateCondition = (when: JobCondition | null) => {
    if (selected !== null) onChange(tasks.map((task, index) => index === selected ? { ...task, when, else_task_id: when ? task.else_task_id : null } : task));
  };
  const connector = <span aria-hidden="true" className="flex w-8 shrink-0 items-center text-muted-foreground"><span className="h-px flex-1 bg-current" /><ArrowRight className="-ml-1 h-3 w-3" /></span>;

  return (
    <section aria-label="Workflow editor" className="overflow-hidden rounded-xl border bg-card shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
        <div>
          <h3 className="font-semibold">Workflow canvas</h3>
          <p className="text-xs text-muted-foreground">{tasks.length ? `${tasks.length} steps · ${tasks.filter(step => step.when).length} conditions` : "Choose the first task to run."}</p>
        </div>
        <div className="flex items-center gap-1" aria-label="Canvas view controls">
          <Button type="button" variant="ghost" size="icon" aria-label="Zoom out" disabled={zoom <= 0.5} onClick={() => setZoom(z => Math.max(0.5, z - 0.1))}><Minus className="h-4 w-4" /></Button>
          <span className="w-12 text-center text-xs tabular-nums">{Math.round(zoom * 100)}%</span>
          <Button type="button" variant="ghost" size="icon" aria-label="Zoom in" disabled={zoom >= 1.5} onClick={() => setZoom(z => Math.min(1.5, z + 0.1))}><Plus className="h-4 w-4" /></Button>
          <Button type="button" variant="outline" size="sm" onClick={fit}><Maximize2 className="mr-1 h-4 w-4" /> Fit</Button>
        </div>
      </div>
      {issues.some(Boolean) && <div aria-label="Steps needing attention" className="space-y-1 border-b bg-muted/40 px-4 py-2">
        {issues.map((issue, index) => issue && <button key={index} type="button"
          className="block text-left text-sm underline underline-offset-4"
          onClick={() => {
            setSelected(index);
            viewport.current?.querySelectorAll<HTMLButtonElement>("button")[index]?.focus();
          }}>Step {index + 1} · {issue}</button>)}
      </div>}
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
                {task.description && <p className="mt-1 line-clamp-2 break-words text-xs text-muted-foreground">{task.description}</p>}
                {!!booleanFields(task).length && <p className="mt-1 break-words text-xs">Boolean outputs · {booleanFields(task).join(", ")}</p>}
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
                {task.when && <span className="mt-2 block break-words border-t pt-2 text-xs">If step {task.when.source_step + 1} · {task.when.field} = {String(task.when.equals)}<span className="mt-1 block text-muted-foreground">Otherwise · {task.else_task_id ? byId.get(task.else_task_id)?.name || "Unavailable task" : "Choose a task"}</span></span>}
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
            {!readOnly && definition && <div className="space-y-2 rounded-lg bg-muted/50 p-3 text-xs">
              <p className="font-medium">Saved task instructions</p>
              <p className="max-h-32 overflow-auto whitespace-pre-wrap break-words">{definition.primaryAgentInstructions || definition.description || definition.instructions || "No instructions shown"}</p>
              {!!booleanFields(definition).length && <p className="break-words">Required boolean outputs · {booleanFields(definition).join(", ")}</p>}
            </div>}
            <div className="space-y-1">
              <Label htmlFor="canvas-instructions">Step instructions</Label>
              <Textarea id="canvas-instructions" readOnly={readOnly} rows={4} maxLength={4000} value={active.instructions || ""} onChange={e =>
                onChange(tasks.map((task, index) => index === selected ? { ...task, instructions: e.target.value } : task))} />
              <p className="text-xs text-muted-foreground">{readOnly ? "Instructions for the primary task." : "Leave blank to use the saved task instructions."}</p>
            </div>
            {!readOnly && active.instructions && <Button type="button" variant="outline" size="sm"
              onClick={() => onChange(tasks.map((step, index) => index === selected ? { ...step, instructions: undefined } : step))}>
              Use task defaults
            </Button>}
            {active.when && <div className="space-y-1 break-words rounded-lg border-l-2 border-primary bg-muted/40 p-3 text-xs">
              <p>When step {active.when.source_step + 1} returns <strong>{active.when.field} = {String(active.when.equals)}</strong>, run {active.name}.</p>
              <p>Otherwise run {alternate?.name || (active.else_task_id ? "the alternate task (details unavailable)" : "a task you choose below")}.</p>
              {alternate?.primaryAgent && <p>Alternate agent · {alternate.primaryAgent}</p>}
              <p>Missing or invalid output stops the job.</p>
              {!readOnly && active.instructions?.trim() && <p className="font-semibold">Your override applies to both tasks.</p>}
              {!readOnly && !conditionsEnabled && <Button type="button" variant="outline" size="sm" onClick={() => updateCondition(null)}>Remove condition</Button>}
            </div>}
            {!readOnly && conditionsEnabled && <div className="space-y-2 rounded-lg border p-2">
              <Label htmlFor="condition-source">Run condition</Label>
              <select id="condition-source" className="w-full rounded-md border bg-background p-2 text-sm"
                disabled={referenced(selected) || (!sources.length && !active.when)} value={active.when ? String(active.when.source_step) : ""}
                onChange={e => {
                  const source = sources.find(item => item.index === Number(e.target.value));
                  updateCondition(e.target.value && source ? { source_step: source.index, field: source.fields[0], equals: true } : null);
                }}>
                <option value="">Always run</option>
                {sources.map(source => <option key={source.index} value={source.index}>Step {source.index + 1}: {source.task.name}</option>)}
              </select>
              {active.when && <>
                <Label htmlFor="condition-field">Boolean output</Label>
                <select id="condition-field" className="w-full rounded-md border bg-background p-2 text-sm" value={active.when.field}
                  onChange={e => updateCondition({ ...active.when!, field: e.target.value })}>
                  {(sources.find(source => source.index === active.when?.source_step)?.fields || []).map(field =>
                    <option key={field} value={field}>{field}</option>)}
                </select>
                <Label htmlFor="condition-value">Equals</Label>
                <select id="condition-value" className="w-full rounded-md border bg-background p-2 text-sm" value={String(active.when.equals)}
                  onChange={e => updateCondition({ ...active.when!, equals: e.target.value === "true" })}>
                  <option value="true">True</option><option value="false">False</option>
                </select>
                <p className="text-xs text-muted-foreground">The step instructions apply to either selected task. Leave blank to use each task’s defaults.</p>
                <Label htmlFor="condition-alternate">Otherwise run</Label>
                <select id="condition-alternate" className="w-full rounded-md border bg-background p-2 text-sm" value={active.else_task_id || ""}
                  onChange={e => onChange(tasks.map((task, index) => index === selected ? { ...task, else_task_id: e.target.value } : task))}>
                  <option value="">Choose a saved task</option>
                  {library.filter(task => !task.acceptanceCriteria?.trim()).map(task =>
                    <option key={task.id} value={task.id}>{task.name}</option>)}
                </select>
              </>}
              <p className="text-xs text-muted-foreground">{referenced(selected)
                ? "A later condition depends on this step. Change that condition before removing or making this step conditional."
                : "Choose an earlier unconditional task with a required boolean output to branch."}</p>
            </div>}
            {!readOnly && !conditionsEnabled && <p className="text-xs text-muted-foreground">
              Conditional steps are unavailable until the task runtime produces verified structured output.
            </p>}
            {!readOnly && <div className="flex flex-wrap gap-1">
              <Button type="button" variant="outline" size="sm" disabled={selected === 0 || active.when?.source_step === selected - 1} onClick={() => move(-1)}><ArrowLeft className="mr-1 h-3 w-3" /> Earlier</Button>
              <Button type="button" variant="outline" size="sm" disabled={selected === tasks.length - 1 || tasks[selected + 1]?.when?.source_step === selected} onClick={() => move(1)}>Later <ArrowRight className="ml-1 h-3 w-3" /></Button>
              <Button type="button" variant="outline" size="sm" onClick={duplicate}><CopyPlus className="mr-1 h-3 w-3" /> Duplicate</Button>
              <Button type="button" variant="ghost" size="sm" disabled={referenced(selected)} onClick={remove}><Trash2 className="mr-1 h-3 w-3" /> Remove</Button>
            </div>}
          </> : <p className="text-sm text-muted-foreground">Select a step to inspect its instructions and position.</p>}
        </aside>
      </div>
    </section>
  );
}
